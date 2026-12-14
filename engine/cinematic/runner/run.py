"""Execute a prepared cinematic song-film plan serially from the film root."""
import argparse
import fcntl
import hashlib
import os
from pathlib import Path
import re
import secrets
import signal
import sys
import time
from urllib.parse import urlparse

import backend as gpu
from backend import log, now, read, require, save, sha

ID = r"[a-zA-Z0-9][a-zA-Z0-9_-]*"
TERMINAL = {"done", "failed", "cancelled", "stopped", "completed"}
H3 = {"fasth3-omni", "fasth3-audiodrive"}


def check_config(upscale):
    dash, comfy = map(urlparse, (gpu.DASH, gpu.COMFY))
    require(dash.hostname and dash.hostname == comfy.hostname and all(
        u.scheme in ("http", "https") and not (u.username or u.password or u.params or u.query or u.fragment)
        for u in (dash, comfy)), "Set ARK_GPU_API and ARK_COMFY_URL for the same host")
    if upscale:
        user, _, host = (gpu.HOST or "").partition("@")
        require(re.fullmatch(ID, user) and re.fullmatch(r"[a-zA-Z0-9.-]+", host)
                and host == dash.hostname, "Set ARK_GPU_SSH=user@host for that same host")
        require(not gpu.PYTHON or re.fullmatch(r"[a-zA-Z]:/[a-zA-Z0-9_./-]+/python.exe", gpu.PYTHON),
                "Check ARK_GPU_PYTHON. Use an absolute Windows path without spaces")


def select(plan, ids):
    require(plan.get("mode") == "cinematic" and plan.get("kind") == "song-film",
            "Only cinematic song films are supported")
    require(re.fullmatch(ID, plan["project"]), "Expected a project slug")
    gpu.OWNER = plan["project"]
    shots = [s for s in plan["shots"] if s.get("tool") in H3]
    keys = [s["id"] for s in shots]
    require(shots and all(re.fullmatch(ID, k) for k in keys) and len({k.lower() for k in keys}) == len(keys),
            "Invalid or duplicate FastH3 shot id")
    require(set(ids) <= set(keys) and len(set(ids)) == len(ids), "Unknown or duplicate selected shot")
    return [s for s in shots if not ids or s["id"] in ids]


def validate(shot):
    key = shot["id"]
    path = Path("graphs", key + ".json")
    require(shot["graph"] == str(path) and sha(path) == shot["graphHash"], f"{key}: changed graph")
    graph = read(path)
    sung = bool(shot.get("singer")) and shot.get("performance", {}).get("sync", "synced") == "synced"
    require(sung == (shot["tool"] == "fasth3-audiodrive") == ("40" in graph) == ("41" in graph),
            f"{key}: check singer, guide and H3 variant")
    if sung:
        require(graph["41"]["class_type"] == "VRGDG_MiniMaxH3AudioDrive"
                and graph["41"]["inputs"]["source_audio"] == ["40", 0]
                and graph["13"]["inputs"]["latent_image"] == ["41", 0], "Disconnected AudioDrive guide")
    q = graph["8"]["inputs"]
    require((shot["width"], shot["height"], shot["fps"]) == (1920, 1088, 24)
            and (q["width"], q["height"], q["length"]) == (1920, 1088, shot["native"])
            and graph["16"]["inputs"]["fps"] == 24 and graph["10"]["inputs"]["noise_seed"] == shot["seed"]
            and graph["crop_240"]["inputs"]["length"] == shot["frames"]
            and 0 < shot["frames"] <= shot["native"] and shot["native"] % 17 == 5,
            f"{key}: inconsistent shape, seed or duration")
    prefix = graph["17"]["inputs"]["filename_prefix"]
    require(re.fullmatch(f"{ID}/{ID}", prefix), "Use a single project folder and a unique output stem")
    inputs = [("30", "image", shot["reference"], shot["imageHash"])]
    if sung:
        inputs.append(("40", "audio", key + "-sing.wav", shot["vocalHash"]))
    assets = []
    for node, role, filename, digest in inputs:
        path = Path("inputs") / filename
        remote = graph[node]["inputs"][role]
        require(path.resolve().is_relative_to(Path("inputs").resolve()) and path.is_file() and sha(path) == digest,
                f"{key}: {role} missing or changed")
        require(re.fullmatch(r"[a-zA-Z0-9_-]+\.(png|wav)", remote), "Unexpected staged asset name")
        assets.append((path, remote, digest, "image/png" if role == "image" else "audio/wav"))
    return graph, assets


def comfy(path, data=None, **kwargs):
    response = gpu.SESSION.request("GET" if data is None else "POST", gpu.COMFY + path,
                                   json=data, timeout=(10, 160), allow_redirects=False, **kwargs)
    require(not response.is_redirect, "Unexpected Comfy redirect")
    response.raise_for_status()
    return response.json() if response.content else {}


def stage(assets):
    for path, dest, digest, mime in assets:
        gpu.control()
        params = dict(type="input", filename=dest)
        view = gpu.COMFY + "/view"
        r = gpu.SESSION.get(view, params=params, timeout=30, allow_redirects=False)
        if r.status_code == 404:
            gpu.control()
            with path.open("rb") as fp:
                upload = gpu.SESSION.post(gpu.COMFY + "/upload/image", files={"image": (dest, fp, mime)},
                                          data={"type": "input", "overwrite": "false"}, timeout=60,
                                          allow_redirects=False)
            upload.raise_for_status()
            require(upload.json()["name"] == dest, f"Staging collision: {dest}")
            r = gpu.SESSION.get(view, params=params, timeout=30, allow_redirects=False)
        r.raise_for_status()
        require(hashlib.sha256(r.content).hexdigest() == digest, f"Check remote {dest}")


def queue():
    q = comfy("/queue")
    return {k: [x[1] for x in q[k]] for k in ("queue_running", "queue_pending")}


def occupied():
    return any(queue().values())


def ready(rid):
    gpu.control()
    rec = gpu.lease(rid)
    require(rec["status"] == "running" and rec.get("control_effective", rec.get("control", "run")) == "run",
            "Lease cancelled or lost")
    require(not occupied(), "Comfy queue changed")
    gpu.control()


def release(job, state, success):
    if job.get("released"):
        return
    rid = job["rid"]
    result = "done" if success else "failed"
    if gpu.lease(rid)["status"] not in TERMINAL:
        gpu.api(f"/renders/{rid}/end", dict(status=result, note=f"Ark cinematic {job['shot']} {result}"))
    job.update(released=now(), result=result)
    save(state, job)


def hd_hash(shot, approval=False):
    k = shot["id"]
    target = Path("clips", k + ".mp4")
    rec = read(Path("out", k + "-render.json"))
    require(not target.is_symlink() and rec["id"] == k and rec["file"] == str(target)
            and rec["graph"] == shot["graphHash"] and sha(target) == rec["sha256"],
            f"{k}: changed native output or graph")
    if approval:
        review = read(Path("out/hd", k + ".json"))
        require(review["id"] == k and review["graphHash"] == rec["graph"] and review["sha256"] == rec["sha256"]
                and review.get("pass") is True and str(review.get("notes") or "").strip(),
                f"{k}: review the exact native clip before upscaling")
    return rec["sha256"]


def deliver(shot, graph, history):
    k = shot["id"]
    target = Path("clips", k + ".mp4")
    videos = [x for group in history["outputs"]["17"].values() if isinstance(group, list)
              for x in group if isinstance(x, dict) and x.get("filename", "").endswith(".mp4")]
    folder, stem = graph["17"]["inputs"]["filename_prefix"].split("/")
    require(len(videos) == 1 and videos[0]["subfolder"] == folder and videos[0]["type"] == "output"
            and re.fullmatch(re.escape(stem) + r"_\d+_?\.mp4", videos[0]["filename"]), "Unexpected H3 video")
    vid = videos[0]
    response = gpu.SESSION.get(gpu.COMFY + "/view", params={k: vid[k] for k in ("type", "subfolder", "filename")},
                               timeout=100, allow_redirects=False)
    response.raise_for_status()
    temp = target.with_suffix(".partial.mp4")
    require(not target.is_symlink() and not temp.is_symlink(), "Unexpected linked clip")
    temp.write_bytes(response.content)
    facts = gpu.probe(temp)
    require(all(facts[f] == shot[f] for f in ("width", "height", "fps", "frames")), "Native decode mismatch")
    digest = sha(temp)
    if target.exists():
        require(sha(target) == digest, f"Preserve existing clip {k} before changing take")
        temp.unlink()
    else:
        temp.replace(target)
    save(Path("out", k + "-render.json"), dict(id=k, file=str(target), finished=now(), sha256=digest,
         remote=vid, stream=facts, graph=shot["graphHash"], prompt_id=history["prompt"][1]))
    log("Native clip verified", k, digest[:16])


def reconcile(shot, graph, job, state):
    pid, rid = job.get("prompt_id"), job.get("rid")
    require(pid and rid and re.fullmatch(ID, pid) and re.fullmatch(ID, rid),
            f"Uncertain reservation or submission. Reconcile {state} before retrying.")
    start = time.monotonic()
    progress = 0
    try:
        while True:
            gpu.control()
            h = comfy("/history/" + pid).get(pid)
            if h:
                require(h["prompt"][1] == pid and h["prompt"][2] == graph, "Unexpected prompt history")
                save(Path("out", shot["id"] + "-history.json"), h)
                require(all(pid not in ids for ids in queue().values()), "Prompt still active")
                ok = h["status"]["status_str"] == "success"
                release(job, state, ok)
                require(ok, f"Inspect failed prompt {pid} before continuing")
                return deliver(shot, graph, h)
            require(any(pid in ids for ids in queue().values()), f"Reconcile missing prompt {pid} before continuing")
            if time.monotonic() - progress > 25:
                progress = time.monotonic()
                lease = gpu.lease(rid)
                if lease["status"] != "running" or lease.get("control_effective", lease.get("control", "run")) != "run":
                    raise InterruptedError("Lease lost. Check prompt.")
                beat = gpu.api(f"/renders/{rid}/progress", dict(prompt_id=pid, note="FastH3 " + shot["id"]))
                if beat.get("status") in TERMINAL:
                    raise InterruptedError("Reservation stopped")
            if time.monotonic() - start > 5400:
                raise InterruptedError("Take deadline exceeded")
            time.sleep(3)
    except InterruptedError:
        # Never issue a global interrupt. Only touch the exact recorded prompt under this lease.
        gpu.lease(rid)
        q = comfy("/queue")
        for category in ("queue_running", "queue_pending"):
            for row in q[category]:
                if row[1] != pid:
                    continue
                require(len(row) >= 3 and row[2] == graph, "Prompt identity changed. Check live queue.")
                if category == "queue_running":
                    require(len(q[category]) == 1, "Multiple running prompts. Preserve the shared queue.")
                    comfy("/interrupt", {"prompt_id": pid})
                else:
                    comfy("/queue", {"delete": [pid]})
        for _ in range(10):
            if all(pid not in ids for ids in queue().values()):
                release(job, state, False)
                break
            time.sleep(2)
        raise


def generate(shot, release_cache):
    k = shot["id"]
    graph, assets = validate(shot)
    state = Path("out", k + "-job.json")
    if Path("out", k + "-render.json").exists():
        return log("Already verified", k, hd_hash(shot)[:16])
    job = dict(shot=k, owner=gpu.OWNER, graph=shot["graphHash"], dashboard=gpu.DASH, comfy=gpu.COMFY)
    if state.exists():
        old = read(state)
        require(all(old[name] == value for name, value in job.items()), "Changed graph, owner or backend")
        return reconcile(shot, graph, old, state)
    require(not Path("clips", k + ".mp4").exists(), "Preserve existing native output before continuing")
    gpu.control()
    token = "ark-" + secrets.token_hex(12)
    job.update(token=token, start=now(), phase="reserving")
    save(state, job)
    rid = gpu.api("/renders/start", dict(agent="Ark cinematic", origin_machine="controller",
                  tool="ComfyUI / " + shot["tool"], project=gpu.OWNER, queue=True,
                  expected_minutes=round(6 * (shot["native"] / 124) ** 1.65),
                  description=f"{gpu.OWNER} {k} {token}"))["id"]
    require(re.fullmatch(ID, rid), "Invalid reservation id")
    job.update(rid=rid, phase="queued")
    save(state, job)
    try:
        while True:
            gpu.control()
            grant = gpu.api(f"/renders/{rid}/claim", {})
            if grant.get("granted"):
                break
            require(grant.get("status") not in TERMINAL, "Reservation cancelled")
            time.sleep(15)
        ready(rid)
        stage(assets)
        ready(rid)
        if release_cache and comfy("/system_stats")["system"]["ram_free"] < 18_000_000_000:
            state_gpu = gpu.api("/state")
            require(state_gpu["collector_age"] < 15 and state_gpu["gpu"]["util"] < 30 and
                    all(row["id"] == rid or row["status"] != "running" for row in state_gpu["renders_active"]),
                    "GPU busy. Preserve existing model cache.")
            ready(rid)
            comfy("/free", dict(unload_models=True, free_memory=True))
            time.sleep(9)
        ready(rid)
        job.update(phase="submitting")
        save(state, job)
    except BaseException:
        release(job, state, False)
        raise
    # A lost POST response leaves the intent receipt in place. Never submit it twice.
    pid = comfy("/prompt", dict(prompt=graph, client_id=token))["prompt_id"]
    job.update(prompt_id=pid, phase="submitted", submitted=now())
    save(state, job)
    return reconcile(shot, graph, job, state)


def status(shot):
    k = shot["id"]
    job = Path("out", k + "-job.json")
    rec = Path("out", k + "-render.json")
    review = Path("out/hd", k + ".json")
    vsr = gpu.REC / (k + ".json")
    if rec.exists():
        digest = hd_hash(shot, approval=review.exists())
        if vsr.exists():
            row = read(vsr)
            require(row["task"]["input_sha256"] == digest, "VSR input changed")
            if row["phase"] == "verified" and row.get("released") and row.get("cleaned"):
                require(review.exists() and sha(gpu.UHD / (k + ".mp4")) == row["worker"]["result"]["output_sha256"],
                        "Check HD review and UHD output")
                return "uhd-verified"
            return "vsr-" + row["phase"]
        return "hd-reviewed" if review.exists() else "needs-hd-review"
    if job.exists():
        row = read(job)
        require(row["graph"] == shot["graphHash"], "Prior prompt uses another graph")
        return "reconcile-" + row.get("phase", "job")
    require(not Path("clips", k + ".mp4").exists(), "Untracked existing clip")
    return "prepared"


def stage_progress(plan, upscale, state, shot=None):
    """Report only completed frames and the current reservation, never inferred progress."""
    if Path("out/film.mp4").exists() or Path("out/.assembling").exists():
        return
    path = Path("out/progress.json")
    prior = read(path) if path.exists() else {}
    shots = [s for s in plan["shots"] if s.get("tool") in H3]
    def completed(s):
        key = s["id"]
        receipt = Path(f"vsr/receipts/{key}.json" if upscale else f"out/{key}-render.json")
        clip = Path("uhd" if upscale else "clips", key+".mp4")
        if not receipt.is_file() or not clip.is_file():
            return False
        info = read(receipt)
        return (info.get("phase") == "verified" and info.get("cleaned") and info.get("released")
                if upscale else info.get("graph") == s["graphHash"])
    done = [s for s in shots if completed(s)]
    count = sum(s["frames"] for s in done)
    stage = "upscale" if upscale else "generate"
    current = []
    if state == "rendering" and shot:
        current.append(dict(id=shot["id"], scene=shot.get("story","")[:160],
                            machine="RTX VSR" if upscale else "FastH3", frame=0, of=shot["frames"]))
    updated = count and (prior.get("framesDone") != count or prior.get("stage") != stage)
    save(path, dict(state=state, stage=stage, scenesTotal=len(shots), scenesDone=len(done),
                    framesTotal=sum(s["frames"] for s in shots), framesDone=count, current=current,
                    scenesFailed=[shot["id"]] if state == "interrupted" and shot else [],
                    startedAt=prior.get("startedAt", now()), lastFrameAt=now() if updated else prior.get("lastFrameAt")))


def process(args):
    plan = Path("shot-plan.json")
    data, digest = read(plan), sha(plan)
    shots = select(data, args.ids)
    upscale = args.action == "upscale"
    live = args.action != "status" and not args.dry_run
    if upscale:
        require(any(s["tool"] == "rtx-vsr" and (s["width"], s["height"]) == (3840, 2160)
                    for s in data["shots"]), "Missing RTX VSR pass")
    for s in shots:
        validate(s)
        phase = status(s)
        if upscale:
            require(phase not in {"prepared", "needs-hd-review"}, f"{s['id']}: missing reviewed native clip")
            hd_hash(s, approval=True)
        if not live:
            print(s["id"], phase)
    if live:
        gpu.event(action="launcher", pid=os.getpid(), args=sys.argv, exe=sys.executable, profile=None)
        require(os.getenv("ARK_MODE") != "code-only", "Generative execution disabled in code-only mode")
        check_config(upscale)
        require(os.getenv("ARK_TOOLBOX"), "Set ARK_TOOLBOX to the local render toolbox")
        validator = Path(os.environ["ARK_TOOLBOX"]) / "scripts" / "validate_plan.py"
        log(gpu.launch([sys.executable, str(validator), str(plan)]).decode().strip())
        for d in ("clips", "uhd", "vsr/receipts", "out/hd"):
            Path(d).mkdir(parents=True, exist_ok=True)
        try:
            for shot in shots:
                stage_progress(data, upscale, "rendering", shot)
                require(sha(plan) == digest, "Plan changed during run")
                if upscale:
                    validate(shot)
                    expected = hd_hash(shot, approval=True)
                    task = gpu.task_for(gpu.ROOT / "clips" / (shot["id"] + ".mp4"), args.release_cache)
                    require(task["input_sha256"] == expected and all(task[k] == shot[k]
                            for k in ("width", "height", "frames", "fps")), "Native clip changed")
                    gpu.do_task(task)
                else:
                    generate(shot, args.release_cache)
        except BaseException:
            stage_progress(data, upscale, "interrupted", shot)
            raise
        stage_progress(data, upscale, "upscale-checked" if upscale else "native-review")
    elif args.dry_run:
        print("Local inputs checked. No network calls, policy validation, GPU jobs or receipts.")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("action", choices=("generate", "upscale", "status"))
    ap.add_argument("ids", nargs="*", help="Take IDs in this plan. Default to all shots in edit order.")
    ap.add_argument("--dry-run", action="store_true", help="Check local inputs and receipts without network access")
    ap.add_argument("--release-cache", action="store_true", help="Allow idle model cache release under a lease")
    args = ap.parse_intermixed_args()
    if args.action == "status" or args.dry_run:
        return process(args)
    Path("out").mkdir(exist_ok=True)
    with Path("out/cinematic.lock").open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            process(args)
        finally:
            gpu.event(action="launcher_finished", pid=os.getpid())


def stop(sig, _):
    raise InterruptedError(f"Owner stop ({sig})")


if __name__ == "__main__":
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    try:
        main()
    except (RuntimeError, OSError, ValueError, KeyError) as error:
        sys.exit(f"Cinematic runner stopped. {error}")
    finally:
        gpu.SESSION.close()
