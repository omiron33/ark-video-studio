# Cinematic GPU runner

Use the standalone film's `cinema.py` from its root. It verifies the frozen inputs and, for a Studio film, the selected take before dispatch. These commands only support prepared full song films.

## Controller and host

- The controller uses macOS or Linux, Python 3.11+, `requests`, FFprobe and OpenSSH. Keep SSH trust and noninteractive authentication in the existing operator account.
- Set `ARK_GPU_API` to the render dashboard base including `/api`, `ARK_COMFY_URL` to the existing ComfyUI base URL on that host and `ARK_TOOLBOX` to the local render-toolbox directory. The live runner invokes its `scripts/validate_plan.py` before any reservation. Read `TOOLBOX.md` and `RULES.md` before authoring the plan.
- Set `ARK_GPU_SSH=user@host` for VSR. The hostname must match both URLs. Use the Windows account with a standard system-drive user profile, its toolbox mirror in the home directory, and the existing Comfy Python environment. `ARK_GPU_PYTHON` optionally names the absolute Windows Python executable without spaces. The default uses the system drive's Comfy venv. The worker uses the existing PyAV, psutil, CUDA PyTorch, NVIDIA VFX SDK with `nvvfx`, and NVENC.
- Keep machine addresses, credentials, source media and private receipts outside public repositories. Use the existing GPU dashboard and Comfy instance. No host install, restart or global interrupt is performed.

## Execution

```sh
python3 -B cinema.py generate take-1 --dry-run
python3 -B cinema.py generate take-1
python3 -B cinema.py status
# Inspect the decoded take in motion against its source excerpt before accepting.
python3 -B cinema.py accept-hd take-1 --sha256 "$REVIEWED_SHA256" --notes "$REVIEW_NOTES"
python3 -B cinema.py upscale take-1 --dry-run
python3 -B cinema.py upscale take-1
```

Omit IDs for all takes in edit order. The dry run checks local graphs, hashes and receipts only. It does not test the GPU, validate the live toolbox or grant creative approval. Each live take has its own queued reservation and must have an empty native queue before starting. Optional `--release-cache` allows releasing idle model caches under a grant when memory is tight.

FastH3 renders to `clips/`. Only signed-off native takes can proceed to RTX VSR. VSR crops four rows from each edge vertically, upscales to 3840 × 2160 at 24 fps and discards generated audio. The compositor consumes the verified silent `uhd/` video and the original song.

## Recovery

The runner locks the film during live work. Inspect `out/<id>-job.json`, `out/<id>-render.json`, `vsr/receipts/<id>.json` and `out/processes.jsonl` for ownership and exact hashes. Repeating a command verifies cached output, follows the recorded prompt or resumes a verified transfer. An uncertain reservation or submission without an ID stops execution. Match its token with the dashboard and Comfy records before doing anything else. Never erase a receipt to force a retry. Preserve rejected media and use a fresh ID for a retake once the earlier job has been reconciled.

A foreground SDK worker runs in a unique remote directory. It checks the lease, control state and controller heartbeat. Cleanup requires proof of exit for that exact worker. If proof is missing, keep the receipt, investigate the recorded token and leave all unrelated jobs alone.

Run offline transport and receipt tests with `python3 -B -m unittest discover -s runner`.
