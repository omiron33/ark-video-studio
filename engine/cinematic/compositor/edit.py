"""Assemble a standalone cinematic song film from reviewed, pinned UHD shots."""
import argparse
import datetime as dt
from fractions import Fraction
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess as sp
import sys
import tempfile
import wave

HERE = Path(__file__).resolve().parent
LETTER = HERE / 'lettering.mjs'
AUDIO = Path('inputs/original.wav')
OUT = Path('out')
W, H, FPS, RATE = 3840, 2160, 24, 48000


def require(ok, message):
    if not ok:
        raise ValueError(message)


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def sha(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write(path, data):
    partial = path.with_suffix('.tmp')
    partial.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    partial.replace(path)


def integer(n):
    return type(n) is int


def image(box, frames, follow=None):
    require(isinstance(box, list) and len(box) == 4 and all(integer(n) and n % 2 == 0 for n in box),
            'Crop requires even integers [width,height,x,y]')
    w, h, x, y = box
    require(w > 0 and w * H == h * W and x >= 0 and y >= 0 and x + w <= W and y + h <= H,
            'Crop must be 16:9 and inside the UHD source')
    if follow is not None:
        start, end, target = follow
        require(all(map(integer, follow)) and 0 <= start < end < frames and 0 <= target <= H - h and target % 2 == 0,
                'followY must span local shot frames and end in bounds at an even y')
        a = f'clip((n-{start})/{end-start},0,1)'
        y = f"'{y}+2*round({(target-y)/2}*{a}*{a}*(3-2*{a}))'"
    if w == W:
        return ''
    return f'crop={w}:{h}:{x}:{y},scale={W}:{H}:flags=lanczos,'


def framing(shot, index):
    options = shot.get('framing', {})
    require(isinstance(options, dict) and set(options) <= {'crop', 'cutAt', 'firstCrop', 'followY', 'grade', 'flip'},
            f"Unknown framing option for {shot['id']}")
    frames = shot['frames']
    crop = image(options.get('crop', [W, H, 0, 0]), frames, options.get('followY'))
    if 'cutAt' in options or 'firstCrop' in options:
        cut = options['cutAt']
        require(integer(cut) and 0 < cut < frames and 'followY' not in options,
                'cutAt needs two nonempty intervals and static crops')
        first = image(options['firstCrop'], frames)
        crop = (f'split=2[a{index}][b{index}];'
                f'[a{index}]trim=end_frame={cut},setpts=PTS-STARTPTS,{first}setsar=1[c{index}];'
                f'[b{index}]trim=start_frame={cut},setpts=PTS-STARTPTS,{crop}setsar=1[d{index}];'
                f'[c{index}][d{index}]concat=n=2:v=1:a=0,settb=1/{FPS},setpts=N,')
    if options.get('flip') is True:
        crop += 'hflip,'
    grade = options.get('grade', {})
    limits = {'gamma': (.1, 3), 'saturation': (0, 3), 'brightness': (-1, 1), 'contrast': (0, 3)}
    require(isinstance(grade, dict) and set(grade) <= set(limits), 'Use numeric grade parameters only')
    for key, n in grade.items():
        lo, hi = limits[key]
        require(type(n) in (int, float) and lo <= n <= hi, f'{key} outside [{lo}, {hi}]')
    if grade:
        crop += 'eq=' + ':'.join(f'{k}={v}' for k, v in grade.items()) + ','
    return crop + 'setsar=1,format=yuv420p'


def timeline(plan):
    shots, ids, frames = [], set(), 0
    for shot in plan['shots']:
        if 'startFrame' not in shot and shot.get('tool') in ('rtx-vsr', 'ark-engine'):
            continue  # Older plans include separate postprocessing records.
        k = shot['id']
        require(isinstance(k, str) and re.fullmatch(r'[A-Za-z0-9_-]+', k) and k not in ids, 'Invalid or repeated shot ID')
        require(integer(shot['frames']) and shot['frames'] > 0 and integer(shot['startFrame'])
                and shot['startFrame'] == frames and shot.get('fps', FPS) == FPS, f'{k}: noncontiguous 24 fps shot')
        framing(shot, len(shots))
        ids.add(k)
        shots.append(shot)
        frames += shot['frames']
    require(shots, 'Empty timeline')
    cues = json.loads(sp.check_output(['node', str(LETTER), '--layout']))
    return shots, frames, cues


def probe(path, frames, master=False):
    cmd = ['ffprobe', '-v', 'error', '-show_streams', '-of', 'json']
    if master:
        cmd.append('-count_frames')
    p = sp.run([*cmd, str(path)], check=True, capture_output=True)
    require(not p.stderr, f'{path}: decode errors')
    streams = json.loads(p.stdout)['streams']
    video = next(s for s in streams if s['codec_type'] == 'video')
    require((video['width'], video['height']) == (W, H) and Fraction(video['avg_frame_rate']) == FPS
            and int(video['nb_frames']) == frames, f'{path}: expected UHD, 24 fps, {frames} frames')
    if master:
        audio = next(s for s in streams if s['codec_type'] == 'audio')
        require(len(streams) == 2 and video['codec_name'] == 'h264' and int(video['nb_read_frames']) == frames
                and audio['codec_name'] == 'aac' and int(audio['sample_rate']) == RATE and int(audio['nb_read_frames']) > 0
                and abs(float(audio['duration']) - frames / FPS) <= 1 / FPS
                and abs(float(audio['start_time']) - float(video['start_time'])) < 1 / FPS,
                'Encoded stream verification failed')


def inputs(plan, shots, frames):
    with wave.open(str(AUDIO), 'rb') as wav:
        samples = wav.getnframes()
        require(wav.getframerate() == RATE and wav.getnchannels() in (1, 2)
                and math.ceil(samples * FPS / RATE) == frames, 'Expected complete 48 kHz song and matching frame count')
    source = plan['source']
    require(sha(AUDIO) == source['sha256'] and source['sampleRange'] == [0, samples],
            'The recording or source sample range changed')
    for key, name in [('brief', 'brief.json'), ('lyrics', 'inputs/lyrics.txt'),
                      ('lettering', 'inputs/lettering.json'), ('studio', 'inputs/studio.json')]:
        if key in source:
            require(sha(name) == source[key], f'{name} changed. Prepare the plan again.')
    sources = []
    for shot in shots:
        k = shot['id']
        graph = sha(f'graphs/{k}.json')
        clip = sha(f'clips/{k}.mp4')
        path = f'uhd/{k}.mp4'
        uhd = sha(path)
        render = read(f'out/{k}-render.json')
        approval = read(f'out/hd/{k}.json')
        upscale = read(f'vsr/receipts/{k}.json')
        result = upscale['worker']['result']
        require(graph == shot['graphHash'] == render['graph'] == approval['graphHash']
                and render['sha256'] == clip == approval['sha256'] == upscale['task']['input_sha256'] == result['input_sha256']
                and render['id'] == approval['id'] == k == upscale['task']['id'] == result['id']
                and approval['pass'] is True and str(approval.get('notes') or '').strip()
                and result['output_sha256'] == uhd and result['frames'] == shot['frames']
                and upscale['phase'] == 'verified' and upscale['released'] and upscale['cleaned'],
                f'{k}: stale or incomplete render, HD review or upscale receipt')
        probe(path, shot['frames'])
        sources.append(dict(shot=k, sha256=uhd, file=path, frames=shot['frames'], startFrame=shot['startFrame']))
    return sources


def command(plan, shots, frames, target, last_cue=0):
    cmd = ['ffmpeg', '-nostdin', '-hide_banner', '-loglevel', 'error', '-xerror', '-filter_complex_threads', '5',
           '-nostats', '-stats_period', '2', '-progress', 'pipe:1']
    filters = []
    for i, shot in enumerate(shots):
        cmd += ['-threads', '1', '-i', f"uhd/{shot['id']}.mp4"]
        filters.append(f'[{i}:v:0]settb=1/{FPS},setpts=N,{framing(shot, i)}[v{i}]')
    n = len(shots)
    # Reset PTS after concatenation. Generated sound is never mapped.
    filters.append(''.join(f'[v{i}]' for i in range(n)) + f'concat=n={n}:v=1:a=0,settb=1/{FPS},setpts=N[scene]')
    filters.append(f'[{n}:v:0]scale=out_color_matrix=bt709:flags=accurate_rnd,format=yuva420p[words]')
    fade = max(0, min(32, frames // 5, frames - 1 - math.ceil(last_cue * FPS)))
    ending = f',fade=t=out:s={frames-1-fade}:n={fade}' if fade else ''
    filters.append(f'[scene][words]overlay=0:0:format=yuv420:shortest=1{ending},format=yuv420p[film]')
    return cmd + ['-f', 'rawvideo', '-framerate', str(FPS), '-video_size', f'{W}x{H}', '-pix_fmt', 'rgba', '-i', 'pipe:0',
                  '-i', str(AUDIO), '-filter_complex', ';'.join(filters), '-map', '[film]', '-map', f'{n+1}:a:0',
                  '-map_metadata', '-1', '-metadata', 'title=' + plan['title'], '-c:v', 'libx264', '-preset', 'fast',
                  '-crf', '14', '-threads', '9', '-g', '48', '-r', str(FPS), '-pix_fmt', 'yuv420p', '-colorspace', 'bt709',
                  '-color_primaries', 'bt709', '-color_trc', 'iec61966-2-1', '-c:a', 'aac', '-ar', str(RATE),
                  '-b:a', '320k', '-movflags', '+faststart', str(target)]


def encode(cmd, progress):
    workers, records = [], []
    log = OUT / 'edit-workers.json'

    def start(args, **kwargs):
        proc = sp.Popen(args, **kwargs)
        workers.append(proc)
        records.append(dict(pid=proc.pid, owner=str(Path.cwd()), started=now(), exe=shutil.which(args[0]),
                            args=args, profile=None))
        write(log, records)
        return proc

    try:
        overlay = start(['node', str(LETTER), '--stream'], stdout=sp.PIPE)
        with overlay.stdout:
            encoder = start(cmd, stdin=overlay.stdout, stdout=sp.PIPE, text=True)
        with encoder.stdout:
            for line in encoder.stdout:
                if line.startswith("frame="):
                    progress('rendering', int(line.split('=')[1]))
        require(encoder.wait() == 0 and overlay.wait() == 0, 'Master encode or lettering failed')
    finally:
        # Only direct, unreaped children are eligible. Their PIDs cannot yet be reused.
        for child, info in reversed(list(zip(workers, records))):
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=10)
                except sp.TimeoutExpired:
                    if child.poll() is None:
                        child.kill()
                    child.wait()
            info.update(code=child.returncode, finished=now())
        write(log, records)


def timestamp(seconds):
    minutes, ms = divmod(round(seconds * 1000), 60000)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02}:{minutes:02}:{ms//1000:02},{ms%1000:03}'


def srt(cues):
    return '\n'.join(f"{i+1}\n{timestamp(c['in'])} --> {timestamp(c['out'])}\n" + '\n'.join(c['lines']) + '\n'
                     for i, c in enumerate(cues))


def code_hashes():
    hashes = {'compositor/' + p.relative_to(HERE).as_posix(): sha(p)
              for p in [HERE / 'edit.py', LETTER, *(HERE / 'fonts').glob('*.woff2')]}
    return {**hashes, **{p: sha(p) for p in ['shot-plan.json', 'inputs/lettering.json', 'project.json', 'film.json']}}


def assemble(tmp, plan, shots, frames, cues, sources, code, progress):
    started = now()
    movie, subtitle, receipt = tmp / 'film.mp4', tmp / 'film.srt', tmp / 'assembly.json'
    subtitle.write_text(srt(cues), encoding='utf-8')
    encode(command(plan, shots, frames, movie, cues[-1]['out'] if cues else 0), progress)
    progress('verifying', frames)
    probe(movie, frames, master=True)
    require(code == code_hashes() and sources == inputs(plan, shots, frames), 'Inputs changed during assembly')
    source = plan['source']
    data = dict(start=started, end=now(), file='out/film.mp4', sha256=sha(movie), frames=frames,
                fps=FPS, width=W, height=H, sources=sources, code=code,
                audio=dict(src=str(AUDIO), sourceOnly=True, sha256=source['sha256'], sampleRange=source['sampleRange']),
                subtitles=dict(file='out/film.srt', sha256=sha(subtitle)))
    write(receipt, data)
    # Retain previous cuts by content. Publish the receipt last so interruptions fail closed.
    for path in [movie, subtitle, receipt]:
        old = OUT / path.name
        if old.exists():
            digest = sha(old)
            backup = OUT / ('prior-' + digest + path.suffix)
            if not backup.exists():
                shutil.copyfile(old, backup)
            require(sha(backup) == digest, f'Could not preserve {old}')
    for path in [movie, subtitle, receipt]:
        path.replace(OUT / path.name)
    print(json.dumps(dict(file=data['file'], sha256=data['sha256'], frames=frames)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument('--layout', action='store_true', help='validate timing, crop and type without media')
    modes.add_argument('--check', action='store_true', help='also validate sources and receipts without encoding')
    args = parser.parse_args()
    code = {} if args.layout else code_hashes()
    plan = read('shot-plan.json')
    shots, frames, cues = timeline(plan)
    if not args.layout:
        require(plan.get('mode') == 'cinematic' and plan.get('kind') == 'song-film'
                and os.environ.get('ARK_MODE') != 'code-only', 'Expected cinematic song film in mixed mode')
        sources = inputs(plan, shots, frames)
    if args.layout or args.check:
        print(json.dumps(dict(frames=frames, shots=len(shots), cues=len(cues), verifiedInputs=args.check)))
        return
    OUT.mkdir(exist_ok=True)
    lock = OUT / '.assembling'
    lock.mkdir()
    record = dict(scenesTotal=len(shots), framesTotal=frames, framesDone=0, startedAt=now(), lastFrameAt=None)

    def progress(state, count):
        if count > record['framesDone']:
            record['lastFrameAt'] = now()
        done = sum(shot['startFrame'] + shot['frames'] <= count for shot in shots)
        current = []
        if state == 'rendering' and done < len(shots):
            shot = shots[done]
            current.append(dict(id=shot['id'], scene=shot.get('story', '')[:160], machine='FFmpeg',
                                frame=count - shot['startFrame'], of=shot['frames']))
        record.update(state=state, framesDone=count, scenesDone=done, current=current,
                      scenesFailed=['master'] if state == 'failed' else [])
        write(OUT / 'progress.json', record)

    try:
        progress('rendering', 0)
        with tempfile.TemporaryDirectory(dir=OUT) as tmp:
            assemble(Path(tmp), plan, shots, frames, cues, sources, code, progress)
        progress('encoded', frames)
    except BaseException:
        progress('failed', record['framesDone'])
        raise
    finally:
        lock.rmdir()


def interrupt(*_):
    raise KeyboardInterrupt


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, interrupt)
    try:
        main()
    except (ValueError, TypeError, KeyError, OSError, StopIteration, sp.CalledProcessError, wave.Error) as error:
        sys.exit('Compositor: ' + str(error))
