"""Serial render lease, subprocess accounting, media checks and isolated RTX VSR controller."""
from base64 import b64encode
from datetime import datetime
from fractions import Fraction
import hashlib
import json
import math
import ntpath
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess as sp
import time

import requests

HERE = Path(__file__).resolve().parent
ROOT = Path.cwd()
REC = ROOT / "vsr" / "receipts"
UHD = ROOT / "uhd"
OWNER = None
HOST = os.getenv("ARK_GPU_SSH")
DASH = os.getenv("ARK_GPU_API", "").rstrip("/")
COMFY = os.getenv("ARK_COMFY_URL", "").rstrip("/")
PYTHON = os.getenv("ARK_GPU_PYTHON", "").replace("\\", "/")
SSH_OPTS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-o", "ServerAliveInterval=6",
            "-o", "ServerAliveCountMax=3"]
WORKER = HERE / "worker.py"
SESSION = requests.Session()
SESSION.trust_env = False


def require(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def now():
    return datetime.now().astimezone().isoformat()


def log(*words):
    print(now(), *words, flush=True)


def sha(f):
    with f.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


def read(f):
    return json.loads(f.read_text())


def save(f, d):
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, indent=2) + "\n")
    tmp.replace(f)


def event(**fields):
    with (ROOT / "out" / "processes.jsonl").open("a") as fp:
        print(json.dumps(dict(at=now(), owner=OWNER, **fields)), file=fp)


def launch(cmd, limit=120, sdk_log=None):
    """Run exactly one child. Its unreaped process handle proves ownership."""
    log_file = sdk_log.open("ab") if sdk_log else None
    p = None
    try:
        p = sp.Popen(cmd, stdin=sp.PIPE if log_file else sp.DEVNULL,
                     stdout=log_file or sp.PIPE, stderr=sp.STDOUT if log_file else None)
        event(action="start", pid=p.pid, exe=shutil.which(cmd[0]), cmd=cmd, profile=None, parent=os.getpid())
        if not log_file:
            data, _ = p.communicate(timeout=limit)
            if p.returncode:
                raise sp.CalledProcessError(p.returncode, cmd, output=data)
            return data
        deadline = time.monotonic() + limit
        seen, last = 0, 0
        while p.poll() is None:
            require(time.monotonic() < deadline, "Bounded SDK worker deadline exceeded")
            try:
                p.stdin.write(b".")
                p.stdin.flush()
            except BrokenPipeError:
                return p.wait(timeout=10)
            if time.monotonic() - last >= 8:
                lines = sdk_log.read_text(errors="replace").splitlines()
                if len(lines) > seen:
                    log("VSR", lines[-1][:200])
                    seen = len(lines)
                last = time.monotonic()
            try:
                p.wait(timeout=2)
            except sp.TimeoutExpired:
                pass
        return p.returncode
    finally:
        if p:
            if p.stdin and not p.stdin.closed:
                try:
                    p.stdin.close()
                except BrokenPipeError:
                    pass
            if p.poll() is None:
                try:
                    p.wait(timeout=26 if log_file else 1)
                except sp.TimeoutExpired:
                    # Popen still has an unreaped direct child, so its PID cannot
                    # have been reused. Never signal a remote or borrowed process.
                    if p.poll() is None:
                        p.terminate()
                    try:
                        p.wait(timeout=10)
                    except sp.TimeoutExpired:
                        if p.poll() is None:
                            p.kill()
                        p.wait()
            event(action="exit", pid=p.pid, exit=p.returncode, parent=os.getpid())
        if log_file:
            log_file.close()


def probe(f, output=False):
    data = json.loads(launch(["ffprobe", "-v", "error", "-count_frames", "-show_streams",
                              "-of", "json", str(f)]))
    streams = data["streams"]
    videos = [s for s in streams if s["codec_type"] == "video"]
    require(len(videos) == 1, "Expected one picture track")
    v = videos[0]
    w, h = v["width"], v["height"]
    n = int(v["nb_read_frames"])
    require(n > 0 and Fraction(v["avg_frame_rate"]) == 24 and
            abs(float(v["duration"]) - n / 24) < 0.001, "Check duration or 24 fps")
    if output:
        require(len(streams) == 1 and (w, h, v["codec_name"]) == (3840, 2160, "h264"),
                "Expected one silent 3840x2160 H.264 stream")
        require(v.get("color_space") == "bt709", "Check output color metadata")
        pts = json.loads(launch(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_frames",
                                 "-show_entries", "frame=best_effort_timestamp_time", "-of", "json",
                                 str(f)]))["frames"]
        require(len(pts) == n and all(abs(float(x["best_effort_timestamp_time"]) - i / 24) < .00001
                                      for i, x in enumerate(pts)), "Decoded timestamps are off grid")
    return dict(width=w, height=h, frames=n, fps=24, codec=v["codec_name"],
                matrix=v.get("color_space"), transfer=v.get("color_transfer"))


def crop(w, h):
    units = min(w // 16, h // 9)
    units -= units % 2
    cw, ch = 16 * units, 9 * units
    require(cw > 0 and w % 2 == h % 2 == 0 and cw <= 1920 and max(w-cw, h-ch) < 64,
            f"Check native landscape geometry {w}x{h}")
    return [(w-cw)//2, (h-ch)//2, cw, ch]


def task_for(f, release_cache):
    require(f.parent == ROOT / "clips" and f.is_file() and not f.is_symlink()
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*\.mp4", f.name), "Invalid native shot path")
    details = probe(f)
    return dict(id=f.stem, owner=OWNER, dashboard=DASH, comfy=COMFY, host=HOST,
                input_sha256=sha(f), worker_sha256=sha(WORKER), release_cache=release_cache,
                crop_xywh=crop(details["width"], details["height"]), **details)


def api(path, body=None):
    url = DASH + path
    if body is None:
        r = SESSION.get(url, timeout=15, allow_redirects=False)
    else:
        r = SESSION.post(url, json=body, timeout=45, allow_redirects=False)
    require(not r.is_redirect, "Unexpected dashboard redirect")
    r.raise_for_status()
    return r.json() if r.content else {}


def control():
    d = api("/control")
    if d.get("control_effective", d.get("state", d.get("control"))) != "run":
        raise InterruptedError("GPU control paused, stopped or unavailable. Wait before resuming.")


def lease(rid):
    record = api("/renders/" + rid)
    require(record.get("id", rid) == rid and record.get("project", OWNER) == OWNER,
            "Unexpected reservation owner")
    return record


def ssh(cmd, **kw):
    return launch(["ssh", "-T", *SSH_OPTS, HOST, cmd], **kw)


def powershell(script):
    encoded = b64encode(("$ErrorActionPreference='Stop';" + script).encode("utf-16-le")).decode()
    return ssh("powershell.exe -NoProfile -NonInteractive -EncodedCommand " + encoded)


def scp(src, dst):
    launch(["scp", "-q", *SSH_OPTS, str(src), str(dst)], limit=240)


class Attempt:
    """A receipt survives local cancellation, uncertain transport and re-download."""
    def __init__(self, statefile, info):
        self.path = statefile
        self.data = info
        self.token = info["token"]
        require(re.fullmatch(r"ark-vsr-[a-f0-9]{24}", self.token), "Invalid remote task id")
        self.remote = f"C:/Users/{HOST.split('@')[0]}/{self.token}"
        self.folder = REC / self.token
        self.folder.mkdir(exist_ok=True)
        self.task = info["task"]
        self.key = self.task["id"]
        self.target = UHD / (self.key + ".mp4")

    def update(self, **kwargs):
        self.data.update(updated=now(), **kwargs)
        save(self.path, self.data)

    def command(self, action):
        exe = PYTHON or self.remote.rsplit("/", 1)[0] + "/../../Comfy/venv/Scripts/python.exe"
        return f"{ntpath.normpath(exe)} -B -u {self.remote}/worker.py {action}"

    def stage(self):
        control()
        self.update(phase="staging")
        powershell(f"New-Item -ItemType Directory -Path '{self.remote}' | Out-Null")
        self.update(directory=True)
        save(self.folder / "task.json", self.task)
        for src, name in [(WORKER, "worker.py"), (self.folder / "task.json", "task.json"),
                          (ROOT / "clips" / (self.key + ".mp4"), "input.mp4")]:
            scp(src, HOST + ":" + self.remote + "/" + name)
        self.update(phase="staged")

    def unstaged_cleanup(self):
        require(not self.data.get("dispatched"), "Cannot directly remove a launched job")
        # A failed stage can have only these files inside a fresh, private directory.
        powershell(f"$d='{self.remote}'; if (Test-Path -LiteralPath $d) {{"
                   "if (Test-Path -LiteralPath ($d+'/identity.json')) {throw 'Unexpected worker'};"
                   "foreach ($n in 'worker.py','input.mp4','task.json') {"
                   "$p=$d+'/'+$n;if(Test-Path -LiteralPath $p){Remove-Item -LiteralPath $p}};"
                   "[System.IO.Directory]::Delete($d,$false)}")
        self.update(cleaned=now())

    def claim(self):
        control()
        self.update(phase="submitting")
        rec = api("/renders/start", dict(agent="Ark cinematic", origin_machine="controller",
                  tool="NVIDIA RTX VSR ULTRA", project=OWNER, queue=True,
                  expected_minutes=max(1, math.ceil((self.task["frames"] * .17 + 25) / 60)),
                  description=f"{OWNER}, UHD {self.key}, {self.token}"))
        rid = rec["id"]
        require(re.fullmatch(r"[0-9a-zA-Z-]+", rid), "Unknown reservation id")
        self.update(phase="queued", rid=rid)
        while True:
            control()
            state = api(f"/renders/{rid}/claim", {})
            if state.get("granted"):
                break
            require(state.get("status") not in ("failed", "cancelled", "stopped"), "Reservation stopped")
            log("Queued", rid, state.get("position"))
            time.sleep(20)
        self.update(phase="claimed")
        control()
        require(lease(rid)["status"] == "running", "Reservation lost")
        q = SESSION.get(COMFY + "/queue", timeout=8, allow_redirects=False)
        q.raise_for_status()
        q = q.json()
        require(not q["queue_running"] and not q["queue_pending"], "Comfy queue changed")
        control()
        return rid

    def inspect(self):
        for i in range(18):
            report = json.loads(ssh(self.command("inspect")))
            if report["exited"]:
                ident = report["identity"]
                require(ident["rid"] == self.data["rid"] and ident["owner"] == OWNER and
                        ident["token"] == self.token, "Unverified worker identity")
                result = report.get("result")
                if result:
                    require(result["id"] == self.key and result["input_sha256"] == self.task["input_sha256"] and
                            result["frames"] == self.task["frames"] and result["rid"] == ident["rid"]
                            and result["token"] == self.token, "Worker receipt mismatch")
                self.update(worker=report, phase="exited")
                return
            if i == 0:
                log("Waiting for exit verification", self.token)
            time.sleep(3)
        raise RuntimeError(f"Unresolved worker state for {self.token}. Do not duplicate this job.")

    def release(self):
        rid = self.data.get("rid")
        if not rid or self.data.get("released"):
            return
        if self.data.get("dispatched") and not self.data.get("worker", {}).get("exited"):
            self.inspect()
        ok = bool(self.data.get("worker", {}).get("result"))
        status = lease(rid)["status"]
        if status not in ("done", "failed", "cancelled", "stopped", "completed"):
            api(f"/renders/{rid}/end", dict(status="done" if ok else "failed",
                note=f"{OWNER} VSR {self.key}. " + ("SDK worker exited, download follows." if ok else "No output.")))
        self.update(released=now())

    def deliver(self):
        rec = self.data["worker"]["result"]
        require(rec, "No render result")
        if self.target.exists():
            require(sha(self.target) == rec["output_sha256"], "Unrecognized existing UHD output")
        else:
            temp = self.target.with_suffix("." + self.token + ".partial.mp4")
            require(not temp.is_symlink(), "Unexpected output link")
            scp(HOST + ":" + self.remote + "/output.mp4", temp)
            require(sha(temp) == rec["output_sha256"], "Download checksum differs, retry delivery")
            facts = probe(temp, output=True)
            require(facts["frames"] == self.task["frames"], "Output and source frame counts differ")
            self.update(checked=facts)
            temp.replace(self.target)
        self.update(phase="verified", output=str(self.target.relative_to(ROOT)), verified=now())
        log("Verified", self.target.name, rec["frames"], rec["output_sha256"][:16])

    def clean(self):
        if self.data.get("cleaned"):
            return
        if self.data.get("dispatched"):
            require(self.data.get("worker", {}).get("exited"), "No worker exit proof")
            report = json.loads(ssh(self.command("clean")))
            require(report["cleaned"] and report["exited"], "Remote cleanup not verified")
            self.update(cleaned=now())
        elif self.data.get("directory"):
            self.unstaged_cleanup()

    def run(self):
        try:
            self.stage()
            rid = self.claim()
            log("Claimed", self.key, rid, self.token)
            control()
            self.update(phase="running", dispatched=now())
            code = ssh(self.command("run " + rid), limit=720, sdk_log=self.folder / "worker.log")
            self.update(ssh_exit=code)
        finally:
            self.reconcile()

    def reconcile(self):
        self.release()
        if self.data.get("worker", {}).get("result"):
            self.deliver()
            self.clean()
            return
        self.clean()
        if self.data["phase"] == "staging" and not self.data.get("directory"):
            raise RuntimeError("Uncertain staging. Inspect workspace " + self.token)
        if self.data["phase"] == "submitting":
            raise RuntimeError("Uncertain dashboard reservation. Check token " + self.token)
        self.update(phase="failed")
        raise RuntimeError("No result. Inspect " + str(self.folder / "worker.log"))


def do_task(task):
    key = task["id"]
    state = REC / (key + ".json")
    target = UHD / (key + ".mp4")
    require(not target.is_symlink(), "UHD shots may be hard links, not individual symlinks")
    if state.exists():
        old = read(state)
        require(old.get("owner") == OWNER and old["task"]["id"] == key and
                all(old["task"][k] == task[k] for k in ("host", "dashboard", "comfy", "owner", "worker_sha256")) and
                re.fullmatch(r"[0-9a-zA-Z-]+", old.get("rid", "-")) and
                re.fullmatch(r"ark-vsr-[a-f0-9]{24}", old["token"]), "Unrelated VSR receipt")
        if old["phase"] not in ("verified", "failed") or (old["phase"] == "verified" and not old.get("cleaned")):
            Attempt(state, old).reconcile()
            old = read(state)
        if old["phase"] == "verified":
            require(target.is_file() and sha(target) == old["worker"]["result"]["output_sha256"],
                    "Missing or changed prior output. Check " + str(target))
            if old["task"]["input_sha256"] == task["input_sha256"]:
                log("Already verified", key)
                return
            raise RuntimeError("Source changed. Preserve previous shot and use a fresh take ID.")
        raise RuntimeError("Check failed VSR receipt before retrying: " + str(state))
    require(not target.exists(), "Untracked existing output. Preserve it before continuing.")
    control()
    attempt = Attempt(state, dict(token="ark-vsr-" + secrets.token_hex(12), owner=OWNER, task=task, created=now()))
    attempt.update(phase="prepared")
    attempt.run()
