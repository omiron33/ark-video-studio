"""Read-only editorial notes. A warning is never a reason to change the song clock."""
import math
import re
import wave
from array import array
from statistics import median

from plan import FPS, SPF, safe, require

# Trust explicit direction first. Do not count unrecognized descriptions as static shots.
VOCAB = {
    'scale': [('detail', 'macro|insert|extreme close|detail'), ('wide', 'wide|establishing|full length'),
              ('medium', 'medium|waist up|two shot'), ('close', 'close(?: up|up)?|portrait|chest up|tight')],
    'camera': [('push', 'push(?:es)? in|dolly in|dollies in'), ('pull', 'pull(?:s)? back|dolly out'),
               ('pan', 'pan|pans|panning'), ('track', 'tracks?|tracking'), ('static', 'locked|static|fixed camera')],
    'light': [('day', 'sunlight|sunlit|daylight'), ('night', 'moonlight|moonlit|night'),
              ('flame', 'torchlight|firelight|lamplit|candlelight'), ('twilight', 'dusk|sunset|twilight')]
}


def infer(prompt, field):
    line = prompt.casefold().replace('-', ' ')
    return next((k for k, pattern in VOCAB[field] if re.search(r'\b(?:'+pattern+r')\b', line)), None)


def music_levels(path, shots):
    # RMS of each exact shot window. Relative energy only, never beat or sync evidence.
    result = []
    with wave.open(str(path), 'rb') as song:
        require((song.getframerate(), song.getnchannels(), song.getsampwidth()) == (48000, 2, 2),
                'Expected the original stereo PCM16 master')
        for shot in shots:
            samples = array('h', song.readframes(shot['frames'] * SPF))
            level = sum(n*n for n in samples) / max(1, len(samples))
            result.append(round(10 * math.log10(max(1, level) / 32768**2), 1) if samples else None)
    return result


def review(brief, cues=(), audio=None):
    shots = brief['shots']
    require(shots, 'Direct at least one shot')
    rows, notes, seen = [], [], set()
    start = 0
    for shot in shots:
        key, frames = safe(shot['id']), shot['frames']
        require(type(frames) is int and frames > 0 and key.lower() not in seen, 'Check shot IDs and frame lengths')
        seen.add(key.lower())
        spec = shot.get('editorial', {})
        prompt = shot.get('prompt', '')
        row = dict(id=key, startFrame=start, frames=frames, seconds=round(frames/FPS, 3),
                   hero=bool(spec.get('hero')), intent=spec.get('intent') or shot.get('story'),
                   outcome=shot.get('outcome'), exception=spec.get('reason'), inferred=[])
        for field in VOCAB:
            row[field] = spec.get(field) or infer(prompt, field)
            if row[field] and not spec.get(field):
                row['inferred'].append(field)
        rows.append(row)
        start += frames

    def flag(code, group, advice):
        notes.append(dict(code=code, shots=[r['id'] for r in group], startFrame=group[0]['startFrame'],
                          endFrame=group[-1]['startFrame']+group[-1]['frames'], advice=advice,
                          reasons=[r['exception'] for r in group if r['exception']]))

    if audio:
        for row, db in zip(rows, music_levels(audio, shots)):
            row['mixDbFS'] = db
    words = [w for c in cues for w in c.get('words', [])]
    for i, row in enumerate(rows):
        if not row['intent'] or not row['outcome'] or row['intent'] == row['outcome']:
            flag('story', [row], 'Identify what changes and what the audience can see at the end.')
        if i and any(w['start'] + .08 < row['startFrame']/FPS < w['end'] - .08 for w in words):
            flag('inside-word', [row], 'Check the cut against the sustained syllable. Keep sung timing intact.')
        if row['hero'] and row['scale'] and any(r['scale'] == row['scale'] for r in rows[max(0,i-1):i]+rows[i+1:i+2]):
            flag('peak', [row], 'Check how the reveal stands out from the adjacent framing.')
        if i:
            prev = shots[i-1].get('editorial', {}).get('exit', {})
            enter = shots[i].get('editorial', {}).get('enter', {})
            for prop in sorted(prev.keys() & enter.keys()):
                if prev[prop] != enter[prop]:
                    flag('continuity', rows[i-1:i+1], f'Check {prop} across cut: {prev[prop]} → {enter[prop]}.')
    levels = [r['mixDbFS'] for r in rows if r.get('mixDbFS') is not None]
    if levels and max(levels)-min(levels) >= 9:
        for r in rows:
            if r['hero'] and r.get('mixDbFS') is not None and r['mixDbFS'] < median(levels)-6:
                flag('quiet-peak', [r], 'The visual peak sits in a quiet passage. Check whether the contrast is intentional.')
    if len(rows) >= 5 and not any(r['hero'] for r in rows):
        flag('peak', rows, 'Identify the emotional peak and its visual payoff.')
    for field, minimum, advice in [
        ('scale', 3, 'Check repeated shot size against the dramatic progression.'),
        ('camera', 4, 'Check whether the repeated camera direction is motivated.'),
        ('light', 6, 'Check whether sustained lighting serves the location and mood.'),
        ('outcome', 2, 'Check whether these actions advance the story.'),
        ('frames', 5, 'Compare this uniform rhythm with the vocal phrases and musical dynamics.')]:
        group = []
        low = high = 0
        for row in rows + [{}]:
            value = row.get(field)
            if field == 'frames' and value:
                low = min(low, value) if group else value
                high = max(high, value) if group else value
                changed = high > 1.20 * low
            else:
                changed = group and value != group[0][field]
            if group and changed:
                if len(group) >= minimum:
                    flag('pace' if field == 'frames' else field, group, advice)
                group = []
                if field == 'frames':
                    low = high = value
            if value:
                group.append(row)
    return dict(advisory=True, fps=FPS, frames=start, medianFrames=median(r['frames'] for r in rows),
                shots=rows, notes=notes)
