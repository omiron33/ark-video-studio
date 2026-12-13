"""Foreground Windows worker. One shot, one lease, one isolated NVIDIA SDK lifetime."""
import faulthandler
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
import traceback
import urllib.request

faulthandler.enable()
HERE = Path(__file__).resolve().parent
TASK = json.loads((HERE / "task.json").read_text(encoding="utf8"))
DASH, OWNER, COMFY = TASK["dashboard"], TASK["owner"], TASK["comfy"]
LIVE_EFFECT = None
last_seen = time.monotonic()
cancel = threading.Event()


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def save(name, row):
    target = HERE / name
    temp = target.with_suffix(".tmp")
    temp.write_text(json.dumps(row, indent=2), encoding="utf8")
    temp.replace(target)


def load(name):
    return json.loads((HERE / name).read_text(encoding="utf8"))


def api(url, body=None):
    payload = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=6) as r:
        return json.loads(r.read() or "{}")


def heartbeat():
    global last_seen
    try:
        while sys.stdin.buffer.read(1) == b".":
            last_seen = time.monotonic()
    finally:
        cancel.set()


def guard(rid):
    # This guard stays responsive during a long native SDK call.
    while not cancel.wait(3):
        try:
            require(time.monotonic() - last_seen <= 25, "Controller heartbeat lost")
            control(rid)
        except Exception as exc:
            print(f"SDK guard stopping this worker. {exc}", file=sys.stderr, flush=True)
            cancel.set()
    if cancel.wait(0):
        time.sleep(20)
        os._exit(143)  # only this SDK process, if a native call has become stuck


def control(rid):
    require(not cancel.is_set(), "Controller disconnected")
    for suffix in ("/control", "/renders/" + rid):
        status = api(DASH + suffix)
        state = status.get("control_effective", status.get("control", status.get("state")))
        if suffix == "/control":
            require(state == "run", "GPU paused, stopped, or unreachable")
        else:
            require(status.get("status") == "running" and state in ("run", None), "Lost lease")
            require(status.get("id", rid) == rid and status.get("project", OWNER) == OWNER, "Lease owner changed")


def observation(rid):
    control(rid)
    state = api(DASH + "/state")
    require(state.get("collector_age", 999) < 15, "GPU telemetry stale")
    require(not any(x.get("status") == "running" and x.get("id") != rid
                    for x in state.get("renders_active", [])), "Other active owner")
    q = api(COMFY + "/queue")
    require(not q["queue_running"] and not q["queue_pending"], "Comfy queue changed")
    return state["gpu"]


def await_quiet(rid, release_cache):
    quiet = 0
    for _ in range(32):
        g = observation(rid)
        quiet = quiet + 1 if g["util"] < 30 else 0
        if quiet >= 2 and g["mem_used"] < 4000:
            return
        # Windows async allocator can retain a large idle H3 pool even after
        # /free. Keep the lease, queue and utilization checks. Allow VSR when
        # that specific pool is idle and at least 2 GiB is actually available.
        if quiet >= 3 and g["util"] < 10 and g.get("mem_total",0)-g["mem_used"] >= 2650:
            dev = api(COMFY + "/system_stats")["devices"][0]
            if dev["vram_free"] >= 2048*1024**2 and dev["torch_vram_total"] <= 384*1024**2:
                sample = observation(rid)
                if sample["util"] < 10 and sample["mem_total"]-sample["mem_used"] >= 2650:
                    print("Quiet leased GPU, free MiB", dev["vram_free"]//1024**2, flush=True)
                    return
        if quiet >= 2 and release_cache:
            # Optional /free only for idle model cache after our H3 batch.
            # No process, queue or control mutation, never interrupt or restart.
            gpu = observation(rid)
            require(gpu["util"] < 30, "Unexpected use before cache release")
            control(rid)
            api(COMFY + "/free", {"unload_models": True, "free_memory": True})
            release_cache = False
            quiet = 0
            save("cache.json", {"before": gpu["mem_used"], "at": time.time(), "rid": rid})
            print("Requested release of idle model cache", flush=True)
        print(f"Waiting for quiet GPU: {g['mem_used']} MiB used, {g['util']}% utilization", flush=True)
        time.sleep(4)
    raise RuntimeError("No two consecutive quiet GPU observations. No VSR was started.")


def run(rid):
    global LIVE_EFFECT
    import psutil
    proc = psutil.Process()
    plan = load("task.json")
    require(not (HERE / "identity.json").exists(), "Refusing to rerun an existing job")
    save("identity.json", dict(owner=OWNER, token=HERE.name, pid=proc.pid, created=proc.create_time(),
                              executable=proc.exe(), cmdline=proc.cmdline(), rid=rid, profile=None))
    threading.Thread(target=heartbeat, daemon=True).start()
    threading.Thread(target=guard, args=(rid,), daemon=True).start()
    require(sha(HERE / "worker.py") == plan["worker_sha256"], "Worker changed in transit")
    source_file = HERE / "input.mp4"
    require(sha(source_file) == plan["input_sha256"], "Input changed in transit")
    toolbox = Path.home() / "render-toolbox"
    tools, rules = [(toolbox / f).read_text(encoding="utf-8-sig") for f in ("TOOLBOX.md", "RULES.md")]
    require("| rtx-vsr |" in tools and "GPU-01" in rules and "IMAGE-05" in rules, "Check host toolbox mirror")
    await_quiet(rid, plan["release_cache"])
    control(rid)
    import av
    from av.video.reformatter import Colorspace
    import torch
    from nvvfx import VideoSuperRes
    from nvvfx.effects import QualityLevel
    print(f"PyTorch {torch.__version__}, PyAV {av.__version__}. Ready for RTX VSR ULTRA", flush=True)
    control(rid)
    start = time.monotonic()
    n = 0
    tmp = HERE / "output.partial.mp4"
    finished = HERE / "output.mp4"
    with av.open(str(source_file)) as src:
        video = src.streams.video[0]
        require((video.width, video.height, video.average_rate) == (plan["width"], plan["height"], 24),
                "Input geometry or frame rate mismatch")
        x, y, w, h = plan["crop_xywh"]
        require(w * 9 == h * 16 and x * 2 + w == video.width and y * 2 + h == video.height,
                "Crop must be centered 16:9")
        sr = LIVE_EFFECT = VideoSuperRes(QualityLevel.ULTRA)
        sr.output_width, sr.output_height = 3840, 2160
        sr.load()
        control(rid)
        with av.open(str(tmp), "w") as dst:
            stream = dst.add_stream("h264_nvenc", rate=video.average_rate)
            stream.width, stream.height, stream.pix_fmt = 3840, 2160, "yuv420p"
            stream.bit_rate = 90_000_000
            stream.options = {"preset": "p6", "tune": "hq", "rc": "cbr", "maxrate": "90000000",
                              "bufsize": "180000000", "g": "48"}
            codec = stream.codec_context
            codec.colorspace = 1  # AVC BT.709 matrix and primaries
            codec.color_primaries = 1
            codec.color_trc = 13 if plan["transfer"] == "iec61966-2-1" else 1
            codec.color_range = 1
            last_check = last_note = 0
            for frame in src.decode(video):
                require(not cancel.is_set(), "Cancelled")
                now = time.monotonic()
                if now - last_check > 2:
                    observation(rid)
                    last_check = now
                if now - last_note > 12:
                    api(DASH + "/renders/" + rid + "/progress",
                        {"note": f"RTX VSR UHD {plan['id']} {n}/{plan['frames']} frames"})
                    last_note = now
                pixels = frame.to_ndarray(format="rgb24", src_colorspace=Colorspace.ITU709)[y:y+h, x:x+w]
                img = torch.from_numpy(pixels.copy()).to("cuda", dtype=torch.float32)
                img = img.permute(2, 0, 1).div_(255).contiguous()
                # NVIDIA VFX owns the output capsule and uses a separate CUDA stream.
                torch.cuda.synchronize()
                result = sr.run(img)
                torch.cuda.synchronize()
                copied = torch.from_dlpack(result.image).clone()
                torch.cuda.synchronize()
                require(tuple(copied.shape) == (3, 2160, 3840), f"Unexpected SDK shape {copied.shape}")
                require(torch.isfinite(copied).all().item(), "Invalid SDK output pixels")
                rgb = copied.clamp_(0, 1).mul_(255).round_().to(torch.uint8).permute(1, 2, 0).cpu().numpy()
                out = av.VideoFrame.from_ndarray(rgb, format="rgb24")
                out = out.reformat(format="yuv420p", dst_colorspace=Colorspace.ITU709)
                out.pts = n
                out.time_base = 1 / video.average_rate
                for packet in stream.encode(out):
                    dst.mux(packet)
                n += 1
                if n == 1 or n % 24 == 0:
                    print("frames", n, "of", plan["frames"], flush=True)
                del img, result, copied, pixels, rgb, out
            for packet in stream.encode():
                dst.mux(packet)
        torch.cuda.synchronize()
    require(n == plan["frames"] and n > 0, "Frame count mismatch")
    control(rid)
    tmp.replace(finished)
    save("result.json", dict(id=plan["id"], token=HERE.name, rid=rid, input_sha256=plan["input_sha256"],
                             output_sha256=sha(finished), frames=n, width=3840, height=2160, fps=24,
                             seconds=time.monotonic() - start, peak_bytes_torch=torch.cuda.max_memory_allocated(),
                             cache_requested=(HERE / "cache.json").exists(), tool="rtx-vsr", quality="ULTRA"))
    print("Finished", n, "frames. Encoder closed and CUDA synchronized.", flush=True)


def inspect_job(clean=False):
    """Read only this workspace. Never signal any process or scan shared media."""
    import psutil
    ident = load("identity.json") if (HERE / "identity.json").is_file() else None
    result = load("result.json") if (HERE / "result.json").is_file() else None
    exited = False
    if ident:
        require(ident["owner"] == OWNER and ident["token"] == HERE.name, "Unknown worker identity")
        try:
            proc = psutil.Process(ident["pid"])
            exited = abs(proc.create_time() - ident["created"]) > 0.001
            if not exited:
                require(proc.exe() == ident["executable"] and proc.cmdline() == ident["cmdline"],
                        "Unexpected worker identity")
        except psutil.NoSuchProcess:
            exited = True
    if clean:
        require(exited, "Cannot clean up an active or unverified worker")
        # Only staged files that we created. Do not recurse, remove partial files
        # belonging to anyone else, or follow symlinks.
        for name in ("input.mp4", "output.mp4", "output.partial.mp4", "identity.json", "result.json",
                     "cache.json", "task.json", "worker.py"):
            f = HERE / name
            require(not f.is_symlink(), "Unexpected link")
            f.unlink(missing_ok=True)
        HERE.rmdir()
        require(not HERE.exists(), "Remote workspace remains")
    print(json.dumps(dict(identity=ident, result=result, exited=exited, cleaned=clean)), flush=True)


if __name__ == "__main__":
    try:
        require(HERE.parent == Path.home() and re.fullmatch(r"ark-vsr-[0-9a-f]{24}", HERE.name),
                "Not an isolated Ark workspace")
        if sys.argv[1] == "run":
            run(sys.argv[2])
        elif sys.argv[1] in ("inspect", "clean"):
            inspect_job(sys.argv[1] == "clean")
        else:
            raise ValueError("Unknown action")
        rc = 0
    except BaseException:
        traceback.print_exc()
        rc = 1
    # Never call the SDK's hanging destructor. The process is isolated and all
    # successful CUDA work, encoding and durable writes have completed above.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(rc)
