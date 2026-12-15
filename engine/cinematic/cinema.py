"""Portable full-song runtime. Run from the song directory."""
import argparse
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone

import editorial
from plan import compile_plan, data, pcm, read, require, safe, sha, SPF, FPS


def write(path, content):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    temp = p.with_name(f'.{p.name}.{os.getpid()}.tmp')
    try:
        temp.write_bytes(content)
        os.replace(temp, p)
    finally:
        temp.unlink(missing_ok=True)


def run(*args):
    subprocess.run(args, check=True)


def progress(plan):
    if Path('out/film.mp4').exists() or Path('out/.assembling').exists():
        return
    shots = plan['shots'][:-2]
    done = []
    for s in shots:
        key = s['id']
        receipt = Path(f'vsr/receipts/{key}.json')
        if receipt.is_file() and Path(f'uhd/{key}.mp4').is_file() and read(receipt).get('phase') == 'verified':
            done.append(s)
    now = datetime.now(timezone.utc).isoformat()
    path = Path('out/progress.json')
    prior = read(path) if path.exists() else {}
    write(path, data(dict(state='prepared', scenesDone=len(done),
                          scenesTotal=len(shots), framesDone=sum(s['frames'] for s in done),
                          framesTotal=plan['delivery']['frames'], current=[], scenesFailed=[],
                          startedAt=prior.get('startedAt', now), lastFrameAt=prior.get('lastFrameAt'),
                          estimatedFinish=None)))


def compile_or_verify(prepare):
    plan, files = compile_plan()
    changed = [k for k,v in files.items() if not Path(k).is_file() or Path(k).read_bytes() != v]
    if changed and not prepare:
        raise ValueError('Unprepared or changed inputs. Check before prepare: ' + ', '.join(changed))
    if changed:
        if Path('shot-plan.json').exists():
            existing = read('shot-plan.json')
            require(existing.get('mode') == 'cinematic' and existing.get('project') == plan['project'],
                    'Archive the reference plan separately before preparing this motion plan')
        require(not Path('out/film.mp4').exists(), 'Preserve existing master. Use a new edition directory')
        for shot in plan['shots'][:-2]:
            k = shot['id']
            if shot['graph'] in changed or f'inputs/{k}-sing.wav' in changed:
                require(not any(Path(p).exists() for p in [f'out/{k}-job.json', f'clips/{k}.mp4',
                        f'out/{k}-render.json', f'uhd/{k}.mp4']), f'{k}: use a fresh take ID for this change')
        for path in changed:
            write(path, files[path])
    if prepare:
        progress(plan)
        print(f"{len(plan['shots'])-2} shots, {plan['delivery']['frames']} frames at {FPS} fps. No jobs submitted.")
    return plan


def review_hd(plan, key, digest, notes):
    shot = next((s for s in plan['shots'][:-2] if s['id'] == safe(key)), None)
    require(shot and notes.strip(), 'Provide a take and observations')
    receipt = read(f'out/{key}-render.json')
    path = f'clips/{key}.mp4'
    require(receipt['id'] == key and receipt['file'] == path and receipt['graph'] == shot['graphHash'] and
            digest == receipt['sha256'] == sha(path), 'Review must match the exact native take and graph')
    record = dict(id=key, sha256=digest, graphHash=shot['graphHash'], notes=notes, performance=shot['performance'],
                  outcome=shot['outcome'], at=datetime.now(timezone.utc).isoformat())
    record['pass'] = True
    write(f'out/hd/{key}.json', data(record))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest='action', required=True)
    for name in ('clock','direct','prepare','verify','layout','check','render','status'):
        sub.add_parser(name)
    for name in ('generate','upscale'):
        stage = sub.add_parser(name)
        stage.add_argument('ids', nargs='*')
        stage.add_argument('--dry-run', action='store_true')
        stage.add_argument('--release-cache', action='store_true')
    portrait = sub.add_parser('portrait')
    portrait.add_argument('--first')
    portrait.add_argument('--last')
    takes = sub.add_parser('takes')
    takes.add_argument('--library', action='append', default=[])
    search = sub.add_parser('recall')
    search.add_argument('--library', action='append')
    search.add_argument('--image')
    search.add_argument('--query', default='')
    search.add_argument('--limit', type=int, default=5)
    hd = sub.add_parser('accept-hd', help='Record an actual decoded visual review before upscale')
    hd.add_argument('id')
    hd.add_argument('--sha256', required=True)
    hd.add_argument('--notes', required=True)
    a = p.parse_args()
    if a.action == 'clock':
        n = pcm('inputs/original.wav')
        print(json.dumps(dict(samples=n, seconds=n/48000, fps=FPS, frames=(n+SPF-1)//SPF)))
        return
    require(os.environ.get('ARK_MODE') != 'code-only', 'Cinematic requires mixed mode')
    if a.action in ('generate','upscale','render') and Path('inputs/studio.json').exists() and not getattr(a,'dry_run',False):
        run('node','studio.mjs','check')
    if a.action in ('generate','upscale','status'):
        compile_or_verify(False)
        run(sys.executable, '-B','runner/run.py', *sys.argv[1:])
        if a.action == 'generate' and not a.dry_run:
            def refresh():
                with Path('out/cinematic.lock').open('a') as lock:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    editorial.assess(compile_or_verify(False), write)
            editorial.automatic(refresh)
        return
    Path('out').mkdir(exist_ok=True)
    with Path('out/cinematic.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if a.action == 'direct':
            return editorial.direct(write)
        if a.action == 'recall':
            from vision import recall
            print(json.dumps(recall(a.library or ['out/visual-index.json'], a.image, a.query, a.limit), indent=2))
            return
        plan = compile_or_verify(a.action == 'prepare')
        if a.action == 'prepare':
            editorial.automatic(editorial.direct, write)
        if a.action == 'takes':
            return editorial.assess(plan, write, a.library)
        if a.action == 'portrait':
            return editorial.assess(plan, write, vertical=True, first=a.first, last=a.last)
        if a.action == 'accept-hd':
            review_hd(plan, a.id, a.sha256, a.notes)
            editorial.automatic(editorial.assess, plan, write)
        if a.action in ('check', 'render'):
            editorial.automatic(editorial.assess, plan, write)
        if a.action in ('layout','check','render'):
            run(sys.executable, '-B', 'compositor/edit.py', *([] if a.action=='render' else ['--'+a.action]))


if __name__ == '__main__':
    try:
        main()
    except (ImportError, KeyError, IndexError, TypeError, ValueError, OSError, subprocess.CalledProcessError) as e:
        sys.exit(f'Cinematic {type(e).__name__}: {e}')
