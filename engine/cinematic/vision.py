"""CPU-only, project-local visual descriptors. No network, model weights or face recognition."""
from pathlib import Path
import re

import cv2
import numpy as np

from plan import FPS, require, sha, read, data

cv2.setNumThreads(1)
VERSION = 2


def descriptor(image):
    # Keep color layout, edge structure and palette separate so a shared color grade
    # alone cannot turn two different compositions into a near-duplicate.
    small = cv2.resize(image, (96, 54), interpolation=cv2.INTER_AREA)
    layout = cv2.resize(small, (12, 7), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    edges = cv2.resize(cv2.Canny(gray, 40, 110), (12, 7), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1, 2], None, [8, 3, 4], [0, 180, 0, 256, 0, 256])
    return [v.flatten().tolist() for v in (layout, edges, hist.astype(int))]


def distance(a, b):
    color, edges, palette = (np.abs(np.subtract(x, y)).mean() for x, y in zip(a, b))
    return float(.55 * min(1, color / 85) + .2 * min(1, edges / 40) + .25 * palette / 108)


def similarity(a, b):
    return round(1 - sum(distance(x, y) for x, y in zip(a, b))/len(a), 4)


def decode(path, frames, faces=None):
    cap = cv2.VideoCapture(str(path), cv2.CAP_FFMPEG)
    try:
        require(cap.isOpened() and abs(cap.get(cv2.CAP_PROP_FPS) - FPS) < .001,
                f'{path}: expected a readable 24 fps clip')
        picks = [round((frames-1)*i/4) for i in range(5)]
        signatures, track, motion = {}, [], []
        previous = None
        for i in range(frames):
            ok, image = cap.read()
            require(ok, f'{path}: missing frame {i}')
            native_padding = image.shape[:2] == (1088, 1920)
            if native_padding:
                image = image[4:-4]
            h, w = image.shape[:2]
            if i in picks:
                signatures[i] = descriptor(image)
            small = cv2.resize(image, (96, 54), interpolation=cv2.INTER_AREA)
            if previous is not None:
                motion.append(float(cv2.absdiff(previous, small).mean()))
            previous = small
            if faces is not None and (i % 4 == 0 or i == frames-1):
                mono = cv2.cvtColor(cv2.resize(image, (480, 270)), cv2.COLOR_BGR2GRAY)
                boxes = faces.detectMultiScale(cv2.equalizeHist(mono), 1.12, 5, minSize=(24,24))
                track.append([i, [[float(x/480), float((x+width)/480), float((y+height)/270)]
                                  for x,y,width,height in boxes]])
        require(not cap.read()[0], f'{path}: excess frames for this edit')
        return dict(samples=[signatures[i] for i in picks], width=w, height=h, nativePadding=native_padding,
                    motion=round(sum(motion)/max(len(motion), 1), 3), track=track)
    finally:
        cap.release()


def evidence(path, digest, frames, write, faces=None):
    cache = Path(f'.review-cache/editorial-v{VERSION}/{digest}-{frames}-{int(faces is not None)}.json')
    if cache.exists():
        return read(cache)
    result = decode(path, frames, faces)
    require(sha(path) == digest, f'{path}: changed during analysis')
    write(cache, data(result))
    return result


def recall(libraries, image, query, limit):
    require(image or query, 'Choose --image or --query')
    require(1 <= limit <= 100, 'Use a limit between 1 and 100')
    target = None
    if image:
        pixels = cv2.imread(str(Path(image).resolve()))
        require(pixels is not None, 'Cannot read query image')
        target = descriptor(pixels)
    words = set(re.findall(r'\w+', query.casefold()))
    hits = {}
    for path in libraries:
        library = read(path)
        require(library['version'] == VERSION, 'Rebuild the visual index with this engine')
        for item in library['items']:
            tokens = set(re.findall(r'\w+', item['text'].casefold()))
            text = len(words & tokens)/max(1, len(words))
            if words and not text:
                continue
            visual = max(1-distance(target, d) for d in item['samples']) if target else 0
            score = (.8*visual+.2*text if words and target else visual+text)
            hit = {k:v for k,v in item.items() if k != 'samples'}
            hit.update(score=round(score, 4), library=str(path))
            if hit['sha256'] not in hits or hits[hit['sha256']]['score'] < hit['score']:
                hits[hit['sha256']] = hit
    return sorted(hits.values(), key=lambda x:-x['score'])[:limit]


def transition(a, b):
    delta = distance(a['samples'][-1], b['samples'][0])
    # Favor continuity in a matched cut. On a normal cut only flag extreme jumps
    # and near-repetition. A motivated contrast may override this preference.
    mode = b['cut']
    penalty = {'match': delta * 20, 'contrast': (1-delta) * 10,
               'normal': max(0, .16-delta, delta-.70) * 40}[mode]
    if a['sha256'] == b['sha256']:
        penalty += 40
    return round(penalty, 3)


def choose(groups):
    """Maximize total evidence score over a contiguous run, including both cut edges."""
    # Forward and reverse costs give the best complete edit through each alternative.
    def costs(rows, reverse=False):
        result = []
        for i, row in enumerate(rows):
            if not i:
                result.append([item['score'] for item in row])
                continue
            scores = []
            for item in row:
                prior = zip(rows[i-1], result[-1])
                best = max(value - (transition(item, p) if reverse else transition(p, item))
                           for p, value in prior)
                scores.append(item['score'] + best)
            result.append(scores)
        return result
    left = costs(groups)
    right = costs(groups[::-1], True)[::-1]
    chosen, following = [], None
    for row, forward, backward in reversed(list(zip(groups, left, right))):
        for item, l, r in zip(row, forward, backward):
            item['sequenceScore'] = round(l+r-item['score'], 3)
        index = max(range(len(row)), key=lambda j: forward[j] - (transition(row[j], following) if following else 0))
        following = row[index]
        chosen.append(following)
    return chosen[::-1]


def portrait(track, focus, frames, width, height):
    """Emit even-pixel 9:16 clean-source crop expressions, restarting at each cut."""
    require(width*9 == height*16, 'Expected a clean 16:9 source')
    crop = 2*round(height*9/32)
    radius = crop/(2*width)
    points, warnings = [], set()
    if focus is not None:
        require(isinstance(focus, list) and focus, 'Provide [local frame, normalized x] focus pairs')
        for frame, x in focus:
            require(type(frame) is int and 0 <= frame < frames and 0 <= x <= 1 and
                    (not points or frame > points[-1][0]), 'Invalid focus keyframe')
            points.append((frame, x))
    else:
        for frame, boxes in track:
            if not boxes:
                continue
            lo, hi = min(b[0] for b in boxes), max(b[1] for b in boxes)
            if hi-lo > 2*radius:
                warnings.add('Subjects cannot fit together. Set focus or use a wider layout.')
            points.append((frame, (lo+hi)/2))
        if not points:
            warnings.add('No face detected. Check centered crop or set focus for objects.')
            points = [(0,.5)]
        else:
            if len(points) < .6*len(track):
                warnings.add('Sparse face detections. Verify the track.')
            points = [(f, float(np.median([x for t,x in points if abs(t-f)<=8]))) for f,_ in points]
    xs = np.interp(np.arange(frames), *zip(*points))
    if focus is None:
        for i in range(1,frames):
            xs[i] = np.clip(xs[i], xs[i-1]-.012, xs[i-1]+.012)
    xs = np.clip(xs, radius, 1-radius)
    for frame, boxes in track:
        for lo,hi,bottom in boxes:
            if lo < xs[frame]-radius or hi > xs[frame]+radius:
                warnings.add('Check clipped face at crop edge.')
            if bottom > .72:
                warnings.add('Check lower caption area for face overlap.')
    offsets = [2*round((x-radius)*width/2) for x in xs]
    # Piecewise linear expression, compact even for continuously moving subjects.
    knots = [0]+[i for i in range(1,frames-1) if offsets[i]-offsets[i-1] != offsets[i+1]-offsets[i]]+[frames-1]
    expr = str(offsets[0])
    for i,j in zip(knots, knots[1:]):
        delta = offsets[j]-offsets[i]
        if delta:
            expr += f'+({delta})*clip((n-{i})/{j-i},0,1)'
    vf = f"crop={crop}:{height}:'2*round(({expr})/2)':0,scale=1080:1920,setsar=1"
    return dict(filter=vf, source='focus' if focus else 'face' if any(b for _,b in track) else 'center',
                warnings=sorted(warnings), offsets=offsets, cropWidth=crop)
