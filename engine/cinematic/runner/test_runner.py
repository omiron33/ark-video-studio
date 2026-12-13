"""Offline checks. All transport, SSH, subprocess and GPU behavior here is simulated."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import backend as gpu
import run


class TestRunner(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(contextlib.chdir(root))
        for folder in ["clips", "uhd", "inputs", "graphs", "out/hd", "vsr/receipts"]:
            Path(folder).mkdir(parents=True)
        self.calls = []
        self.hold = False
        self.foreign = False
        self.fail_download = False
        self.fail_prompt = False
        self.native = root / "clips/take-1.mp4"
        self.target = root / "uhd/take-1.mp4"
        self.vsr = root / "vsr/receipts/take-1.json"
        image = Path("inputs/ref.png")
        image.write_bytes(b"reference")
        graph = gpu.read(gpu.HERE.parent / "h3.json")
        graph["30"]["inputs"]["image"] = "project_asset.png"
        graph["17"]["inputs"]["filename_prefix"] = "project/take-1"
        graph_file = Path("graphs/take-1.json")
        gpu.save(graph_file, graph)
        self.graph = graph
        self.shot = dict(id="take-1", graph=str(graph_file), graphHash=gpu.sha(graph_file),
                         imageHash=gpu.sha(image), reference="ref.png", tool="fasth3-omni",
                         native=124, frames=124, width=1920, height=1088, seed=0, fps=24)
        self.plan = dict(mode="cinematic", kind="song-film", project="film", shots=[self.shot])
        gpu.save(Path("shot-plan.json"), self.plan)
        stack.enter_context(patch.multiple(gpu, ROOT=root, REC=root / "vsr/receipts", UHD=root / "uhd",
                            OWNER="film", HOST="user@studio", DASH="http://studio/api", COMFY="http://studio",
                            ssh=self.ssh, scp=self.scp, powershell=lambda *a: None, api=self.api,
                            probe=self.probe, launch=lambda *a, **kw: self.fail("No child processes")))
        stack.enter_context(patch.object(gpu.SESSION, "request", side_effect=AssertionError("No real network")))
        stack.enter_context(patch.object(gpu.SESSION, "get", side_effect=self.get))
        stack.enter_context(patch.object(run, "comfy", side_effect=self.comfy))

    def probe(self, f, output=False):
        return dict(width=1920, height=1088, frames=124, fps=24, codec="h264", matrix="bt709", transfer="bt709")

    def scp(self, src, dest):
        if isinstance(dest, Path):
            if self.fail_download:
                raise OSError("offline transfer")
            dest.write_bytes(b"upscaled")

    def ssh(self, cmd, **opts):
        self.calls.append(cmd)
        if " run " in cmd:
            return 0
        rec = gpu.read(self.vsr)
        token = rec["token"]
        result = dict(id=self.shot["id"], token=token, rid="lease", frames=124,
                      input_sha256=gpu.sha(self.native), output_sha256=run.hashlib.sha256(b"upscaled").hexdigest())
        return json.dumps(dict(exited=True, cleaned=cmd.endswith("clean"), result=result,
                          identity=dict(rid="lease", token=token, owner=gpu.OWNER)))

    def get(self, url, **params):
        self.calls.append(url)
        resp = gpu.requests.Response()
        resp.status_code = 200
        if url.endswith("/queue"):
            resp._content = b'{"queue_running":[],"queue_pending":[]}'
        elif params["params"]["type"] == "input":
            resp._content = b"reference"
        else:
            resp._content = b"native"
        return resp

    def api(self, path, body=None):
        self.calls.append(path)
        if path.endswith("control"):
            return dict(control_effective="pause" if self.hold else "run")
        if path.endswith("/start"):
            return dict(id="lease")
        if path.endswith("/claim"):
            return dict(granted=True)
        return dict(status="running", project="other" if self.foreign else "film")

    def comfy(self, path, data=None):
        self.calls.append(path)
        if path == "/prompt":
            if self.fail_prompt:
                raise TimeoutError("unknown prompt")
            return dict(prompt_id="take")
        if path == "/queue":
            return dict(queue_running=[], queue_pending=[])
        if path == "/history/take":
            return dict(take=dict(prompt=[0, "take", self.graph], status=dict(status_str="success"),
                        outputs={"17": dict(images=[dict(filename="take-1_00001_.mp4", subfolder="project",
                                                           type="output")])}))
        self.fail("Unexpected call " + path)

    def test_dry_run_is_offline_and_requires_correct_reference(self):
        with patch.object(run.sys, "argv", ["run.py", "generate", "--dry-run", "take-1"]):
            run.main()
            Path("inputs/ref.png").write_bytes(b"changed")
            with self.assertRaisesRegex(RuntimeError, "image missing"):
                run.main()
        self.assertFalse(self.calls)
        self.assertFalse(list(Path("out").glob("*.json")))

    def test_only_song_films_and_known_ids(self):
        for other in ("short", "story"):
            with self.assertRaisesRegex(RuntimeError, "song films"):
                run.select(dict(self.plan, kind=other), [])
        with self.assertRaisesRegex(RuntimeError, "Unknown"):
            run.select(self.plan, ["missing"])

    def test_no_duplicate_and_hash_bound_review(self):
        run.generate(self.shot, False)
        run.generate(self.shot, False)
        self.assertEqual(self.calls.count("/prompt"), 1)
        self.assertEqual(self.calls.count("/renders/lease/end"), 1)
        self.assertEqual(run.status(self.shot), "needs-hd-review")
        review = dict(id="take-1", graphHash=self.shot["graphHash"], sha256=gpu.sha(self.native),
                      notes="Test record", **{"pass": True})
        gpu.save(Path("out/hd/take-1.json"), review)
        self.assertEqual(run.status(self.shot), "hd-reviewed")
        self.native.write_bytes(b"substituted")
        with self.assertRaisesRegex(RuntimeError, "changed native"):
            run.status(self.shot)

    def test_lost_post_response_is_never_retried(self):
        self.fail_prompt = True
        with self.assertRaises(TimeoutError):
            run.generate(self.shot, False)
        with self.assertRaisesRegex(RuntimeError, "Uncertain"):
            run.generate(self.shot, False)
        self.assertEqual(self.calls.count("/renders/start"), 1)
        self.assertEqual(self.calls.count("/prompt"), 1)
        self.assertNotIn("/renders/lease/end", self.calls)

    def test_pause_prevents_reservation(self):
        self.hold = True
        with self.assertRaises(InterruptedError):
            run.generate(self.shot, False)
        self.assertEqual(self.calls, ["/control"])

    def test_stop_only_interrupts_this_prompt(self):
        self.hold = True
        job = dict(shot="take-1", prompt_id="take", rid="lease")
        for ours in (False, True):
            q = dict(queue_running=[[0, "take" if ours else "someone", self.graph]], queue_pending=[])
            with patch.object(run, "queue", return_value=dict(queue_running=[], queue_pending=[])):
                with patch.object(run, "comfy", return_value=q) as rpc, self.assertRaises(InterruptedError):
                    run.reconcile(self.shot, self.graph, dict(job), Path("job.json"))
                if ours:
                    rpc.assert_called_with("/interrupt", {"prompt_id": "take"})
                else:
                    rpc.assert_called_once_with("/queue")

    def test_foreign_reservation_blocks_submission_and_release(self):
        self.foreign = True
        with self.assertRaisesRegex(RuntimeError, "owner"):
            run.generate(self.shot, False)
        self.assertNotIn("/prompt", self.calls)
        self.assertNotIn("/renders/lease/end", self.calls)

    def test_verified_vsr_resumes_only_the_transfer(self):
        self.native.write_bytes(b"native")
        task = gpu.task_for(self.native, False)
        self.assertEqual(task["crop_xywh"], [0, 4, 1920, 1080])
        self.fail_download = True
        with self.assertRaises(OSError):
            gpu.do_task(task)
        self.assertFalse(self.target.exists())
        self.fail_download = False
        gpu.do_task(task)
        gpu.do_task(task)
        self.assertEqual(self.target.read_bytes(), b"upscaled")
        self.assertEqual(self.calls.count("/renders/start"), 1)
        self.assertEqual(self.calls.count("/renders/lease/end"), 1)
        self.assertTrue(gpu.read(self.vsr)["cleaned"])
        self.native.write_bytes(b"retake")
        with self.assertRaisesRegex(RuntimeError, "Source changed"):
            gpu.do_task(gpu.task_for(self.native, False))


if __name__ == "__main__":
    unittest.main()
