"""Advisory edit reports. Never change a selected take, GPU job, review or release."""
from math import ceil
from pathlib import Path
import sys

from plan import FPS, SPF, read, require, data, safe, sha
from direction import review


def direct(write):
    brief = read('brief.json')
    cues, audio = Path('inputs/lettering.json'), Path('inputs/original.wav')
    report = review(brief, read(cues) if cues.exists() else [], audio if audio.exists() else None)
    report['inputs'] = {str(p):sha(p) for p in [Path('brief.json'), cues, audio] if p.exists()}
    write('out/direction.json', data(report))
    print(f"Direction · {len(report['notes'])} advisory notes in out/direction.json")
    for note in report['notes'][:8]:
        print(note['shots'][0], '…', note['shots'][-1], note['advice'])


def candidate(shot, key, option, spec, write, faces):
    from vision import evidence
    path = Path('clips') / (safe(key)+'.mp4')
    receipt = read(f'out/{key}-render.json')
    require(path.is_file() and not path.is_symlink(), f'{key}: native clip missing or linked')
    digest = sha(path)
    require(receipt['id'] == key and receipt['file'] == str(path)
            and receipt['sha256'] == digest and receipt['graph'] == sha(f'graphs/{key}.json'),
            f'{key}: mismatched receipt, graph or clip')
    if key == shot['id']:
        require(receipt['graph'] == shot['graphHash'], f'{key}: stale selection')
    else:
        require(option['sha256'] == digest, f'{key}: unpinned alternate')
        graph = read(f'graphs/{key}.json')
        guide = graph.get('40', {}).get('inputs', {}).get('audio')
        expected = shot.get('vocalHash')
        require((not guide and not expected) or (guide and expected and guide.endswith('_'+expected[:12]+'.wav')),
                f'{key}: alternate has a different vocal guide')
        require(graph['crop_240']['inputs']['length'] == shot['frames'], f'{key}: alternate duration mismatch')
    if 'sha256' in option:
        require(option['sha256'] == digest, f'{key}: stale rating')
    approval = Path(f'out/hd/{key}.json')
    record = read(approval) if approval.exists() else {}
    reviewed = (record.get('pass') is True and record.get('id') == key and record.get('sha256') == digest
                and record.get('graphHash') == receipt['graph'] and bool(record.get('notes', '').strip()))
    require(not option.get('reject'), f'{key}: rejected by director')
    if record.get('sha256') == digest and record.get('pass') is False:
        raise ValueError(f'{key}: failed native review')
    rating = option.get('rating', 5)
    require(type(rating) in (int, float) and 0 <= rating <= 10 and
            ('rating' not in option or 'sha256' in option), 'Pin ratings 0–10 to the exact SHA-256')
    clip = evidence(path, digest, shot['frames'], write, faces)
    cut = spec.get('cut', 'normal')
    require(cut in ('match','normal','contrast'), 'Use match, normal or contrast for cut')
    # Only penalize near-static motion. Faster action is not inherently better acting.
    still = clip['motion'] < .35 and not spec.get('reason')
    score = 6*rating + 12*reviewed - 8*still
    return dict(id=key, sha256=digest, reviewed=reviewed, score=score, rating=rating,
                lowMotion=still, cut=cut, **clip)


def assess(plan, write, libraries=(), vertical=False, first=None, last=None):
    import vision as v
    brief = read('brief.json')
    options = read('inputs/takes.json') if Path('inputs/takes.json').exists() else {}
    slots = plan['shots'][:-2]
    ids = {s['id'] for s in slots}
    require(options.keys() <= ids, 'Unknown slot in inputs/takes.json')
    faces = None
    if vertical:
        order = [s['id'] for s in slots]
        window = order[order.index(first) if first else 0:order.index(last)+1 if last else len(order)]
        require(window, 'Choose first and last shot in timeline order')
        faces = v.cv2.CascadeClassifier(v.cv2.data.haarcascades+'haarcascade_frontalface_default.xml')
        require(not faces.empty(), 'OpenCV face detector unavailable')
    used = set()
    groups, excluded, index, notes, selected = [], [], [], [], {}
    for s, row in zip(slots, brief['shots'], strict=True):
        k = s['id']
        spec = row.get('editorial', {})
        group = []
        choices = {k:{}, **options.get(k, {})}
        for key, option in choices.items():
            require(key.lower() not in used and (key == k or key.lower() not in {i.lower() for i in ids}),
                    'Assign each take to a single slot')
            used.add(key.lower())
            try:
                item = candidate(s, key, option, spec, write, faces if vertical and key == k and key in window else None)
            except (OSError, KeyError, ValueError, v.cv2.error) as err:
                excluded.append(dict(shot=k, take=key, reason=str(err)))
                continue
            group.append(item)
            if key == k:
                selected[k] = item
                if item['reviewed']:
                    index.append(dict(project=plan['project'], shot=k, sha256=item['sha256'],
                                      samples=item['samples'], text=' '.join([s['story'], s['outcome'], *s['cast']])))
        groups.append(group)
    # A missing shot breaks adjacency. Never compare across the gap as a cut.
    suggestions, run = [], []
    for group in groups + [[]]:
        if group:
            run.append(group)
        elif run:
            suggestions.extend(v.choose(run))
            run = []
    picks = {item['id']:item for item in suggestions}
    recommendations = []
    for s, group in zip(slots, groups):
        best = next((a for a in group if a['id'] in picks), None)
        recommendations.append(dict(shot=s['id'], suggested=best['id'] if best else None,
            candidates=[{k:value for k,value in a.items() if k not in ('samples','track')}
                        for a in sorted(group, key=lambda a:-a['sequenceScore'])]))
    for i, s in enumerate(slots):
        k = s['id']
        if k not in selected:
            continue
        x = selected[k]
        if x['lowMotion']:
            notes.append(dict(code='low-motion', shots=[k], meanChange=x['motion']))
        for j in range(i):
            prev = slots[j]['id']
            if prev not in selected:
                continue
            y = selected[prev]
            sim = v.similarity(y['samples'], x['samples'])
            if sim >= .88:
                notes.append(dict(code='similar', shots=[prev,k], similarity=sim))
            if j == i-1:
                delta = v.distance(y['samples'][-1], x['samples'][0])
                if v.transition(y,x) >= 4:
                    notes.append(dict(code='cut', shots=[prev,k], distance=round(delta,3), intent=x['cut']))
    for library in libraries:
        other = read(library)
        require(other['version'] == v.VERSION, 'Incompatible library')
        for item in other['items']:
            for k, x in selected.items():
                sim = v.similarity(item['samples'], x['samples'])
                if sim >= .88 and (item['project'], item['shot']) != (plan['project'], k):
                    notes.append(dict(code='library-match', shots=[k], match=item['shot'],
                                      project=item['project'], sha256=item['sha256'], similarity=sim))
    binding = dict(planSha256=sha('shot-plan.json'), advisory=True)
    write('out/visual-index.json', data(dict(version=v.VERSION, items=index, **binding)))
    write('out/takes.json', data(dict(**binding, recommendations=recommendations, excluded=excluded, notes=notes)))
    print(f"Takes · {len(selected)}/{len(slots)} selected clips decoded, {len(excluded)} excluded or missing, "
          f"{len(notes)} notes in out/takes.json. No approvals or edits made.")
    if vertical:
        require(set(window) <= selected.keys(), 'Missing or excluded selected clips. See out/takes.json')
        crops = []
        for s, row in zip(slots, brief['shots']):
            if s['id'] not in window:
                continue
            x = selected[s['id']]
            crop = v.portrait(x['track'], row.get('editorial', {}).get('focus'), s['frames'], x['width'], x['height'])
            if x['nativePadding']:
                crop['filter'] = 'crop=1920:1080:0:4,' + crop['filter']
            if s.get('framing'):
                crop['warnings'].append('Check landscape framing changes separately. This uses clean native footage.')
            crops.append(dict(shot=s['id'], startFrame=s['startFrame'], frames=s['frames'], sha256=x['sha256'], reviewed=x['reviewed'], **crop))
        cues = read('inputs/lettering.json')
        captions = [dict(text=c['text'], startFrame=plan.get('captionInFrames',{}).get(str(i),ceil(c['in']*FPS)),
                         endFrame=plan.get('captionOutFrames',{}).get(str(i),ceil(c['out']*FPS)),
                         layout=[.5,.78,.8]) for i,c in enumerate(cues)]
        export = vertical_package(plan, crops, captions, write)
        write('out/portrait.json', data(dict(**binding, fps=FPS, shots=crops, captions=captions, export=export)))
        print('Vertical · FFmpeg arguments in out/portrait.json, cropped timeline in out/portrait.ffgraph and lyrics in out/portrait.srt')


def automatic(action, *args):
    # A missing optional decoder or malformed annotation cannot turn a successful
    # generation into a failed job that might be submitted twice.
    try:
        action(*args)
    except Exception as err:
        print(f'Editorial {action.__name__} unavailable: {err}. Ignore older reports.', file=sys.stderr)


def vertical_package(plan, crops, captions, write):
    """Build a bounded FFmpeg edit with clip-local subtitle times, without running it."""
    rows = crops
    offset = rows[0]['startFrame']
    end = rows[-1]['startFrame'] + rows[-1]['frames']
    args = ['ffmpeg','-nostdin','-n','-filter_complex_threads','2']
    filters = []
    for i, row in enumerate(rows):
        args += ['-threads','1','-i',f"clips/{row['shot']}.mp4"]
        filters.append(f"[{i}:v:0]settb=1/24,setpts=N,{row['filter']},format=yuv420p[v{i}]")
    filters.append(''.join(f'[v{i}]' for i in range(len(rows))) +
                   f'concat=n={len(rows)}:v=1:a=0,settb=1/24,setpts=N[vertical]')
    filters.append(f'[{len(rows)}:a:0]atrim=start_sample={offset*SPF}:end_sample={end*SPF},asetpts=PTS-STARTPTS[mix]')
    args += ['-i','inputs/original.wav','-/filter_complex','out/portrait.ffgraph','-map','[vertical]',
             '-map','[mix]','-r','24','-c:v','libx264','-crf','16','-threads','4','-c:a','aac',
             '-b:a','256k','-movflags','+faststart','out/portrait.mp4']

    def timestamp(frame):
        ms = round((frame-offset)*1000/FPS)
        return f'{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02},{ms%1000:03}'

    subtitles = []
    for cue in captions:
        a,b = max(offset,cue['startFrame']), min(end,cue['endFrame'])
        if a < b:
            subtitles.append(f"{len(subtitles)+1}\n{timestamp(a)} --> {timestamp(b)}\n{cue['text']}\n\n")
    write('out/portrait.ffgraph', (';\n'.join(filters)+'\n').encode())
    write('out/portrait.srt', ''.join(subtitles).encode())
    return dict(argv=args, firstFrame=offset, endFrame=end, originalSha256=plan['source']['sha256'],
                graphSha256=sha('out/portrait.ffgraph'), captionsSha256=sha('out/portrait.srt'),
                allReviewed=all(r['reviewed'] for r in rows))
