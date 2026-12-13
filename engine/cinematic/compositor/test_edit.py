"""CPU-only tests. The optional codec exercise uses disposable color bars and test tones."""
import json
import os
from pathlib import Path
import shutil
import subprocess as sp
import sys
from tempfile import TemporaryDirectory
import unittest
import wave

import edit


class CompositorTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(tmp.name)
        for root in ['inputs', 'out/hd', 'graphs', 'uhd', 'clips', 'vsr/receipts']:
            Path(root).mkdir(parents=True)
        self.cues = [{'text': 'One two', 'lines': ['One', 'two'], 'in': 0, 'out': .25,
                      'words': [{'w': 'One', 'start': 0, 'end': .12}, {'w': 'two', 'start': .13, 'end': .24}],
                      'accent': 1, 'ornament': True},
                     {'text': 'Three', 'lines': ['Three'], 'in': .25, 'out': .5,
                      'unsung': True, 'layout': [.75, .46, .38]}]
        self.plan = dict(project='offline-codec-test', mode='cinematic', kind='song-film', title='Fixture',
                         schema_version=1, audience='general', public_product=False,
                         toolbox_read=['TOOLBOX.md', 'RULES.md'], shots=[])
        for i, k in enumerate(['a', 'b']):
            frame = dict(crop=[3200, 1800, 0, 0], grade={'gamma': 1.05})
            if i:
                frame.update(followY=[0, 5, 200])
            else:
                frame.update(cutAt=3, firstCrop=[3840, 2160, 0, 0])
            self.plan['shots'].append(dict(id=k, kind='video', tool='ark-engine', models=[],
                workflow='CPU-only deterministic test of FFmpeg color bars, silent WAV and timed type',
                rules=['PLAN-01', 'VIDEO-04', 'OUTPUT-01'], width=3840, height=2160, fps=24, frames=6,
                duration_seconds=.25, startFrame=i*6, side='L', cues=[i], framing=frame,
                qa=dict(required=True, checks=['decode', 'audio isolation', 'exact frames'])))
        edit.write(Path('inputs/lettering.json'), self.cues)
        for path in ('project.json', 'film.json'):
            edit.write(Path(path), dict(title=self.plan['title']))
        edit.write(Path('shot-plan.json'), self.plan)

    def invoke(self, *args):
        return sp.run([sys.executable, '-B', str(edit.HERE / 'edit.py'), *args],
                      text=True, capture_output=True, timeout=60)

    def test_layout(self):
        p = self.invoke('--layout')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout), dict(shots=2, frames=12, cues=2, verifiedInputs=False))
        self.assertEqual(edit.timestamp(3599.9999), '01:00:00,000')
        self.cues[0]['lines'] = ['Changed', 'text']
        edit.write(Path('inputs/lettering.json'), self.cues)
        self.assertIn('line breaks changed the text', self.invoke('--layout').stderr)

    def test_invalid_framing(self):
        for o in [dict(crop=[200, 200, 0, 0]), dict(grade='movie=other'), dict(cutAt=6),
                  dict(followY=[0, 4, 200])]:
            with self.assertRaises(ValueError):
                edit.framing(dict(id='a', frames=6, framing=o), 0)

    def test_audio_map(self):
        cmd = edit.command(self.plan, self.plan['shots'], 12, 'fixture.mp4')
        self.assertEqual([cmd[i+1] for i, s in enumerate(cmd) if s == '-map'], ['[film]', '3:a:0'])
        self.assertEqual([cmd[i+1] for i, s in enumerate(cmd) if s == '-i'][-1], 'inputs/original.wav')

    @unittest.skipUnless(os.getenv('ARK_TEST_CODEC') == '1', 'Opt in for a local CPU-only codec exercise')
    def test_codec(self):
        with wave.open(str(edit.AUDIO), 'wb') as f:
            f.setparams((2, 2, 48000, 24000, 'NONE', 'not compressed'))
            f.writeframes(bytes(96000))
        self.plan['source'] = dict(sha256=edit.sha(edit.AUDIO), sampleRange=[0, 24000])
        for shot in self.plan['shots']:
            key = shot['id']
            graph = Path(f'graphs/{key}.json')
            edit.write(graph, dict(fixture=key))
            shot['graphHash'] = edit.sha(graph)
        edit.write(Path('shot-plan.json'), self.plan)
        if os.getenv('ARK_TOOLBOX'):
            sp.run([sys.executable, str(Path(os.environ['ARK_TOOLBOX']) / 'scripts/validate_plan.py'),
                    'shot-plan.json'], check=True)
        # A synthetic, deliberately noisy clip. Any leaked clip audio fails the silence assertion.
        cmd = ['ffmpeg', '-nostdin', '-loglevel', 'error', '-f', 'lavfi', '-i', 'smptebars=s=3840x2160:r=24:d=0.25',
               '-f', 'lavfi', '-i', 'sine=f=440:d=0.25', '-c:v', 'libx264', '-preset', 'ultrafast', 'bars.mp4']
        with sp.Popen(cmd) as proc:
            print(dict(owner='codec test', pid=proc.pid, started=edit.now(), exe=shutil.which(cmd[0]), profile=None))
            try:
                self.assertEqual(proc.wait(timeout=30), 0)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=10)
        self.assertIsNotNone(proc.returncode)
        digest = edit.sha('bars.mp4')
        for shot in self.plan['shots']:
            k = shot['id']
            for d in ('clips', 'uhd'):
                shutil.copyfile('bars.mp4', f'{d}/{k}.mp4')
            # Mocked, test-local HD/VSR receipts never leave this isolated directory.
            edit.write(Path(f'out/{k}-render.json'), dict(id=k, graph=shot['graphHash'], sha256=digest))
            edit.write(Path(f'out/hd/{k}.json'), {'id': k, 'pass': True, 'notes': 'fixture',
                                                 'graphHash': shot['graphHash'], 'sha256': digest})
            result = dict(id=k, input_sha256=digest, output_sha256=digest, frames=6)
            edit.write(Path(f'vsr/receipts/{k}.json'), dict(task=result, worker=dict(result=result),
                       phase='verified', released=edit.now(), cleaned=edit.now()))
        check = self.invoke('--check')
        self.assertEqual(check.returncode, 0, check.stderr)
        self.assertFalse(Path('out/film.mp4').exists())
        self.assertFalse(Path('out/progress.json').exists())
        run = self.invoke()
        self.assertEqual(run.returncode, 0, run.stderr)
        rec = edit.read('out/assembly.json')
        self.assertEqual(rec['sha256'], edit.sha('out/film.mp4'))
        self.assertEqual(rec['frames'], 12)
        self.assertTrue(all(edit.sha(p) == rec['code'][p] for p in ('shot-plan.json', 'project.json', 'film.json')))
        progress = edit.read('out/progress.json')
        self.assertEqual((progress['state'], progress['framesDone'], progress['scenesDone']), ('encoded', 12, 2))
        self.assertTrue(progress['lastFrameAt'])
        self.assertEqual(Path('out/film.srt').read_text(), edit.srt(self.cues))
        for p in edit.read('out/edit-workers.json'):
            self.assertEqual(p['code'], 0)
            self.assertTrue(p['finished'])
        pcm = sp.check_output(['ffmpeg', '-v', 'error', '-i', 'out/film.mp4', '-map', '0:a', '-f', 's16le', '-'])
        self.assertTrue(pcm and not any(pcm))
        Path('clips/a.mp4').write_bytes(b'stale')
        self.assertIn('stale or incomplete', self.invoke('--check').stderr)


if __name__ == '__main__':
    unittest.main()
