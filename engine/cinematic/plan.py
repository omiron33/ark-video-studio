"""Compile the director's cut against one PCM song clock. No GPU or network calls."""
from pathlib import Path
import hashlib
import io
import json
import math
import re
import wave

FPS, SR = 24, 48000
SPF = SR // FPS
TOOLS = ('fasth3-omni', 'fasth3-audiodrive')
CHECKS = ['identity and wardrobe', 'complete action and object ownership',
          'setting and period', 'hands and eyelines', 'silent lips, sung timing or conversational speech',
          'temporal stability', 'lettering clearance']


def require(ok, message):
    if not ok:
        raise ValueError(message)


def safe(value):
    require(isinstance(value, str) and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}', value),
            f'Unsafe identifier: {value!r}')
    return value


def sha(path):
    with open(path, 'rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def data(value):
    return (json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode()


def read(path):
    return json.loads(Path(path).read_text(encoding='utf8'))


def pcm(path):
    with wave.open(str(path)) as audio:
        require(audio.getframerate() == SR and audio.getsampwidth() == 2
                and audio.getnchannels() == 2 and audio.getnframes() > 0,
                f'{path} must be 48 kHz stereo PCM16')
        samples = audio.getnframes()
        audio.setpos(samples - 1)
        require(len(audio.readframes(1)) == 4, f'{path} is truncated')
        return samples


def slice_guide(start, count):
    buf = io.BytesIO()
    with wave.open('inputs/voice.wav') as src, wave.open(buf, 'wb') as dst:
        src.setpos(start)
        dst.setparams(src.getparams())
        chunk = src.readframes(count)
        require(len(chunk) == count * 4, 'Truncated isolated vocal')
        dst.writeframes(chunk)
    return buf.getvalue()


def lyrics(cues, duration):
    words, full, sung = [], [], []
    prev = 0
    for i, cue in enumerate(cues):
        text = cue['text']
        require(text and text == ' '.join(cue['lines']), f'Cue {i}: lines change canonical text')
        require(0 <= cue['in'] < cue['out'] <= duration + 1 / FPS and cue['in'] >= prev,
                f'Cue {i}: invalid display window')
        prev = cue['in']
        full.append(text)
        if cue.get('unsung'):
            require(not cue.get('words'), f'Cue {i}: remove discarded alignment for unsung text')
            continue
        require(text == ' '.join(w['w'] for w in cue['words']), f'Cue {i}: words change text')
        sung.append(text)
        for j, w in enumerate(cue['words']):
            require(0 <= w['start'] < w['end'] <= duration and
                    (not words or w['start'] >= words[-1]['start']), f'Cue {i}: invalid word timing')
            words.append(dict(id=f'w{i}-{j}', text=w['w'], start=w['start'], end=w['end']))
    source = Path('inputs/lyrics.txt').read_text(encoding='utf8')
    canonical = ' '.join(re.sub(r'(?m)^\s*\[[^\]\n]+\]\s*$', '', source).split())
    require(canonical == ' '.join(full), 'Lettering must match all canonical lyrics in order, including unsung lines')
    return words, ('\n'.join(sung) + '\n').encode()


def check_sync(spec):
    if 'sync' in spec:
        require(spec['mode'] == 'sing', 'Only singing can set sync')
        require(spec['sync'] in ('synced', 'unsynced'), 'Use synced or unsynced for sync')


def performance(default, row, cues, singing_sync):
    # Speech is visual acting. Only an explicit singing performance gets AudioDrive.
    spec = row.get('performance', default)
    check_sync(spec)
    mode = spec['mode']
    require(mode in ('silent', 'sing', 'speak'), 'Performance must be silent, sing or speak')
    require(not ('singer' in row or 'speaker' in row), 'Set performance.mode and performance.performer')
    if mode == 'silent':
        require(not spec.get('performer') and not spec.get('text'), 'Silent shots have no performer or dialogue')
        return dict(mode=mode)
    who = spec.get('performer')
    require(who and who in row['cast'], f"{row['id']}: {mode} performer must be in this shot's cast")
    line = ' '.join(cues[i]['text'] for i in row['cues'])
    if mode == 'sing':
        require(not spec.get('text'), 'Singing always follows the timed canonical words')
        return dict(mode=mode, performer=who, sync=spec.get('sync', singing_sync))
    line = spec.get('text', line)
    require(isinstance(line, str) and line.strip(), f"{row['id']}: provide words for the speaker")
    return dict(mode=mode, performer=who, text=line)


def graph(plan, shot, cues):
    g = read('h3.json')
    key = shot['id']
    name = f"ark_{plan['project']}_{key}_"
    g['30']['inputs']['image'] = name + shot['imageHash'][:12] + '.png'
    g['10']['inputs']['noise_seed'] = shot['seed']
    identities = {k: plan['cast'][k]['sha256'] for k in shot['cast']}
    anchor = hashlib.sha256(data(identities)).hexdigest()[:16]
    g['17']['inputs']['filename_prefix'] = f"ark-{plan['project']}/{key}-{shot['seed']}-{anchor}"
    g['crop_240']['inputs']['length'] = shot['frames']
    q = g['8']['inputs']
    people = '. '.join(f"{k}: {plan['cast'][k]['description']}" for k in shot['cast'])
    prompt = ('integrated_multimodal_description: One uninterrupted photorealistic film shot. '
              f"{plan['direction']['look']}. Preserve faces, clothing and setting in <Picture 1>. "
              f"{people}. {shot['prompt']} End state: {shot['outcome']}. "
              'Natural physical movement. No cuts, subtitles or lettering. ')
    if shot['tool'] == 'fasth3-audiodrive':
        line = ' '.join(cues[i]['text'] for i in shot['cues'])
        prompt += (f"Only {shot['singer']} sings the precise melody in <Audio 1>. "
                   'Match lips and jaw to each syllable, sustain vowels and relax on pauses. '
                   'Listeners keep mouths closed.\n\noverall_soundscape: Original singing from <Audio 1>, '
                   'no spoken voice.\n\nsung_lyrics: ' + line)
        g['40'] = dict(class_type='LoadAudio', inputs=dict(audio=name + shot['vocalHash'][:12] + '.wav'))
        q['ref_audios.ref_audio_0'] = ['40', 0]
        g['41'] = dict(class_type='VRGDG_MiniMaxH3AudioDrive',
                       inputs=dict(av_latent=['8', 1], source_audio=['40', 0], audio_vae=['4', 0]))
        g['13']['inputs']['latent_image'] = ['41', 0]
        g['16']['inputs']['audio'] = ['41', 1]
    elif shot['singer']:
        line = ' '.join(cues[i]['text'] for i in shot['cues'])
        prompt += (f"Only {shot['singer']} visibly sings this phrase freely: “{line}” "
                   'Natural breaths and sustained vowels. The other people keep their mouths closed.'
                   '\n\noverall_soundscape: Solo singing.')
    elif shot['performance']['mode'] == 'speak':
        acting = shot['performance']
        prompt += (f"Only {acting['performer']} visibly speaks these words to the listener: “{acting['text']}” "
                   'Natural conversational delivery with unforced pauses and ordinary jaw and lip motion. '
                   'Do not sing, chant, follow a beat or address the lens. The others listen quietly. '
                   'Finish the phrase and settle the lips.\n\noverall_soundscape: Silence.')
    else:
        prompt += 'Mouths closed. Silent action.\n\noverall_soundscape: Silence.'
    q.update(prompt=prompt, width=shot['width'], height=shot['height'], length=shot['native'])
    return g


def pin(ref):
    path = 'inputs/' + safe(ref) + '.png'
    with open(path, 'rb') as f:
        require(f.read(8) == b'\x89PNG\r\n\x1a\n', f'{path} is not PNG')
    return sha(path)


def compile_plan():
    brief = read('brief.json')
    require(brief['kind'] == 'song-film' and brief['mode'] == 'cinematic',
            'Cinematic is for full song films only')
    require(brief['shots'] and brief['title'].strip() and brief['direction']['look'].strip()
            and brief['direction']['inspiration'], 'Provide a directed shot list, look and reference notes')
    slug = safe(brief['project'])
    samples = pcm('inputs/original.wav')
    total = math.ceil(samples / SPF)
    cues = read('inputs/lettering.json')
    words, sung = lyrics(cues, total / FPS)
    files = {'inputs/sung.txt': sung}
    source = dict(audio='inputs/original.wav', sha256=sha('inputs/original.wav'), sampleRange=[0, samples],
                  start=0, end=samples/SR, audioLatency=0, lyrics=sha('inputs/lyrics.txt'),
                  lettering=sha('inputs/lettering.json'), brief=sha('brief.json'))
    if Path('inputs/studio.json').is_file():
        source['studio'] = sha('inputs/studio.json')
    default = brief.get('performance', {'mode': 'silent'})
    require(default['mode'] in ('silent', 'sing', 'speak'), 'Unknown default performance')
    require('text' not in default, 'Specify individual spoken lines on their shots')
    check_sync(default)
    singing_sync = brief.get('singingSync', 'synced')
    require(singing_sync in ('synced', 'unsynced'), 'Use synced or unsynced for singingSync')
    if any(spec['mode'] == 'sing' and spec.get('sync', singing_sync) == 'synced'
           for spec in (x.get('performance', default) for x in brief['shots'])):
        require(pcm('inputs/voice.wav') == samples, 'Isolated vocal must share the full master clock')
        source.update(isolatedSinging='inputs/voice.wav', isolatedSha256=sha('inputs/voice.wav'))
    cast = brief['cast']
    for name, actor in cast.items():
        require(name.strip() and actor['description'].strip(), 'Cast needs visible identity and wardrobe details')
        actor['sha256'] = pin(actor['ref'])
    plan = dict(schema_version=1, project=slug, mode='cinematic', kind='song-film', title=brief['title'],
                audience='general', public_product=bool(brief.get('public_product', False)),
                toolbox_read=['TOOLBOX.md', 'RULES.md'], source=source, cast=cast,
                direction=brief['direction'], performance=default, shots=[], delivery=dict(width=3840, height=2160, fps=FPS, frames=total))
    for option in ('opening', 'captionInFrames', 'captionOutFrames'):
        if option in brief:
            plan[option] = brief[option]
    seen, assigned, start = {'master', 'u4k'}, [], 0
    sections, assets, scenes = [], {}, []
    dependencies = ['shot-plan.json','inputs/lettering.json','inputs/lyrics.txt','brief.json','h3.json']
    for row in brief['shots']:
        key = safe(row['id'])
        require(key.lower() not in seen, f'{key}: duplicate or reserved ID')
        seen.add(key.lower())
        frames = row['frames']
        require(type(frames) is int and 0 < frames <= 175, f'{key}: choose a cut or plan continuation beyond the tested single-take envelope')
        end = start + frames
        require(end <= total, f'{key}: shot exceeds the song')
        ref, indices = safe(row['ref']), row['cues']
        require(all(n in cast for n in row['cast']),
                f'{key}: unbound cast or singer')
        require(row['story'].strip() and row['prompt'].strip() and row['outcome'].strip()
                and row['provenance'].strip(), f'{key}: missing direction, outcome or reference provenance')
        require(type(row['seed']) is int and 0 <= row['seed'] < 2**53, f'{key}: invalid seed')
        require(row['side'] in ('L','R','B','T','D','N'), f'{key}: invalid caption side')
        require(all(type(i) is int and 0 <= i < len(cues) and cues[i]['in'] < end/FPS
                    and cues[i]['out'] > start/FPS for i in indices), f'{key}: cue outside shot')
        assigned.extend(indices)
        acting = performance(default, row, cues, singing_sync)
        guided = acting.get('sync') == 'synced'
        singer = acting.get('performer') if acting['mode'] == 'sing' else None
        shot = {k: row[k] for k in ('id','frames','ref','cast','cues','story','prompt','outcome','provenance','seed','side')}
        if 'framing' in row:
            shot['framing'] = row['framing']
        shot.update(kind='video', performance=acting, tool=TOOLS[guided], status='planned',
                    rules=['PLAN-01','GPU-01','OUTPUT-01','IMAGE-05','VIDEO-04','QA-01'] + (['VIDEO-02'] if guided else []),
                    workflow='FastH3 INT8, 8 steps, SOL tau 1.3, FF chunks 8, tiled VAE' + (' + AudioDrive' if guided else ''),
                    width=1920, height=1088, fps=FPS, startFrame=start, sample=start*SPF,
                    sourceTime=start/FPS, duration_seconds=frames/FPS, latencySamples=0,
                    native=5+17*max(7, math.ceil((frames-5)/17)), singer=singer,
                    reference=ref+'.png', imageHash=pin(ref), attention='sol',
                    qa=dict(required=True, checks=CHECKS, verdict='pending'),
                    post=dict(tool='rtx-vsr', rules=['PLAN-01','IMAGE-05','GPU-01','OUTPUT-01'], size=[3840,2160]))
        if singer:
            require(indices and all(not cues[i].get('unsung') and any(
                    start/FPS < w['end'] and end/FPS > w['start'] for w in cues[i]['words'])
                    for i in indices), f'{key}: singer needs audible words inside the shot')
        if guided:
            guide = f'inputs/{key}-sing.wav'
            count = min(samples - start*SPF, frames*SPF)
            files[guide] = slice_guide(start*SPF, count)
            shot.update(vocalHash=hashlib.sha256(files[guide]).hexdigest(), vocalEndSample=start*SPF+count)
            dependencies.append(guide)
        g = graph(plan, shot, cues)
        path = f'graphs/{key}.json'
        files[path] = data(g)
        shot.update(graph=path, graphHash=hashlib.sha256(files[path]).hexdigest(),
                    models=[next(iter(g[str(i)]['inputs'].values())) for i in range(1,5)])
        plan['shots'].append(shot)
        dependencies += [path, f'clips/{key}.mp4', f'uhd/{key}.mp4']
        assets[ref] = dict(type='image', src='inputs/'+shot['reference'])
        direction = dict(meaning=row['story'], outcome=row['outcome'],
                         inspiration=row.get('inspiration', brief['direction']['inspiration']),
                         lyrics=' '.join(cues[i]['text'] for i in indices))
        sections.append(dict(id=key, seed=row['seed'], start=start/FPS, end=end/FPS, direction=direction,
                             style='verse', assetIds=[ref], wordIds=[w['id'] for w in words if start/FPS <= w['start'] < end/FPS]))
        scenes.append(dict(id=key, title=row['story'], frames=frames, start=start/FPS, end=end/FPS))
        start = end
    require(start == total, f'Plan covers {start} frames. Song requires {total} at {FPS} fps')
    require(assigned == list(range(len(cues))), 'Assign every cue once in order. A caption may span a cut')
    for key, tool, flow in [('u4k','rtx-vsr','Crop 4 px top and bottom, RTX VSR Ultra before lettering'),
                            ('master','ark-engine','Compose at UHD with timed type and only the original full mix')]:
        plan['shots'].append(dict(id=key, tool=tool, workflow=flow, models=[], kind='video', status='planned',
                                  rules=['PLAN-01','OUTPUT-01','IMAGE-05','QA-01', 'GPU-01' if key == 'u4k' else 'VIDEO-04'],
                                  duration_seconds=total/FPS, **plan['delivery'], qa=dict(required=True, verdict='pending')))
    dependencies += ['inputs/'+a['ref']+'.png' for a in cast.values()]
    dependencies += [str(p) for p in sorted(Path('compositor').rglob('*')) if p.suffix in ('.mjs','.py','.ttf','.woff2')]
    static_limit = brief.get('maxStaticSeconds', 1.0)
    require(type(static_limit) in (float,int) and static_limit > 0, 'Provide a positive freeze threshold')
    project = dict(quality=dict(maxStaticSeconds=static_limit), version=1, id=slug, title=plan['title'], width=3840, height=2160, fps=FPS, duration=total/FPS,
                   creation=dict(mode='mixed', workflow='cinematic'), audio=dict(src=source['audio']),
                   intake=dict(originalLyrics='inputs/sung.txt'), words=words, timeline=dict(words=words), beats=[],
                   sections=sections, assets=assets, cinematicSources=[dict(src=p) for p in sorted(set(dependencies))])
    files['project.json'] = data(project)
    files['film.json'] = data(dict(title=plan['title'], kind='song-film', mode='cinematic', scenes=scenes, **plan['delivery']))
    files['shot-plan.json'] = data(plan)
    return plan, files
