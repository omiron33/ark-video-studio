// 1920 × 1080 design units, drawn at double resolution. All motion is evaluated at song time.
import { readFileSync } from 'node:fs'
import { once } from 'node:events'
import { fileURLToPath } from 'node:url'
import { createCanvas, GlobalFonts } from '@napi-rs/canvas'

const slots = {
  L: [.235, .455, .355], R: [.765, .455, .355],
  T: [.50, .218, .74], B: [.50, .762, .74], D: [.50, .55, .72],
}
const ease = v => (v = Math.min(1, Math.max(0, v)), v * v * (3 - 2 * v))
function requireThat(ok, message) {
  if (!ok) throw new Error(message)
}
function box(layout, label) {
  requireThat(Array.isArray(layout) && layout.length === 3 && layout.every(Number.isFinite),
    label + ' requires [centerX, centerY, maxWidth]')
  const [x, y, w] = layout
  requireThat(w > 0 && x - w / 2 >= .025 && x + w / 2 <= .975 && y > 0 && y < 1,
    label + ' extends beyond safe margins')
  return [x * 1920, y * 1080, w * 1920]
}

function compose(ctx, cue, owner, index) {
  const label = 'Cue ' + index
  const { words = [], lines, text, accent = -1, unsung = false } = cue
  requireThat(Array.isArray(lines) && lines.length && lines.every(s => typeof s === 'string' && s.trim()) &&
    lines.join(' ') === text, label + ' line breaks changed the text')
  requireThat(Number.isInteger(accent) && accent >= -1 && accent < lines.length, label + ' accent is out of range')
  requireThat(typeof unsung === 'boolean', label + ' unsung must be boolean')
  if (!unsung) {
    requireThat(words.map(v => v.w).join(' ') === text, label + ' word alignment changed the text')
    let previous = cue.in - .1
    for (const word of words) {
      requireThat(typeof word.w === 'string' && /^\S+$/u.test(word.w) && Number.isFinite(word.start) &&
        Number.isFinite(word.end) && word.start >= 0 && word.start >= previous - 1e-6 &&
        word.end > word.start && word.end <= cue.out + .100001, label + ' has clipped or out-of-order words')
      previous = word.end
    }
  }
  const [x, y, width] = box(cue.layout ?? slots[owner.side ?? cue.place], label)
  const wide = width > 930
  let cursor = 0
  const rows = lines.map((line, i) => {
    const emphasis = i === accent
    const family = emphasis ? 'Song1' : 'Song0'
    let px = emphasis ? (lines.length === 1 ? 138 : wide ? 103 : 115) : wide ? 79 : 81
    const tokens = line.split(' ')
    requireThat(tokens.every(s => /^\S+$/u.test(s)), label + ' has irregular spacing')
    // Fit the actual words and gaps, including italic overhang, before checking margins.
    function measure() {
      ctx.font = px + 'px ' + family
      const metrics = tokens.map(s => ctx.measureText(s))
      const gap = Math.max(.167 * px, ctx.measureText(' ').width)
      const left = Math.max(0, metrics[0].actualBoundingBoxLeft)
      const last = metrics.at(-1)
      const right = Math.max(0, last.actualBoundingBoxRight - last.width)
      const span = metrics.reduce((a, b) => a + b.width, 0) + gap * (tokens.length - 1) + left + right
      return { metrics, span, gap, left }
    }
    px *= Math.min(1, (width - 3) / measure().span)
    requireThat(px >= 32, label + ' is too small to read. Rebreak the line or widen the box.')
    const { metrics, span, gap, left } = measure()
    requireThat(span <= width + 2, label + ' ink exceeds the box')
    let at = -span / 2 + left
    const glyphs = tokens.map((value, j) => {
      const word = { value, at, index: cursor++ }
      at += metrics[j].width + gap
      return word
    })
    const ascent = Math.max(...metrics.map(m => m.actualBoundingBoxAscent))
    const descent = Math.max(...metrics.map(m => m.actualBoundingBoxDescent))
    return { emphasis, glyphs, font: ctx.font, ascent, descent, height: Math.max(.985 * px, ascent + descent + 7) }
  })
  const height = rows.reduce((h, row) => h + row.height, 0)
  let top = -height / 2
  for (const row of rows) {
    row.baseline = top + (row.height + row.ascent - row.descent) / 2
    top += row.height
  }
  requireThat(y - height / 2 >= 28 && y + height / 2 + (cue.ornament ? 50 : 10) <= 1052,
    label + ' needs more vertical space')
  return { ...cue, x, y, width, height, rows, wide }
}

function wash(ctx, x, y, width, height, alpha) {
  ctx.save()
  ctx.translate(x, y)
  ctx.scale(width, height)
  const shade = ctx.createRadialGradient(0, 0, 0, 0, 0, 1)
  for (const [stop, intensity] of [[0, 1], [.42, .87], [.74, .49], [1, 0]]) {
    shade.addColorStop(stop, 'rgba(12,8,6,' + alpha * intensity + ')')
  }
  ctx.fillStyle = shade
  ctx.fillRect(-1, -1, 2, 2)
  ctx.restore()
}
function sprig(ctx, height, age, sign) {
  ctx.save()
  ctx.translate(8 * sign, height / 2 + 33)
  ctx.scale(.875 * sign, .875)
  ctx.lineWidth = 1.55
  ctx.strokeStyle = 'rgba(255,219,158,.92)'
  ctx.fillStyle = '#f8cf8e'
  const n = 116 * ease(age * 1.5)
  ctx.beginPath()
  ctx.moveTo(0, 1)
  ctx.quadraticCurveTo(n / 2, 7, n, 1 - .056 * n)
  ctx.stroke()
  for (let i = 0; i < 5; i++) {
    const u = ease((age - .108 * i) * 2.3)
    if (u <= 0) continue
    ctx.save()
    ctx.translate(54 + 13 * i, 2 - .364 * i * i)
    ctx.scale(u, u)
    ctx.rotate(i === 4 ? -.21 : i % 2 ? .59 : -.7)
    ctx.beginPath()
    ctx.moveTo(0, 0)
    ctx.bezierCurveTo(6, -5, 15, -4, 23, -1)
    ctx.bezierCurveTo(13, 2, 7, 4, 0, 0)
    ctx.fill()
    ctx.restore()
  }
  ctx.restore()
}
function drawCue(ctx, cue, t) {
  const a = t - cue.in, b = cue.out - t
  const k = ease(a / .174) * ease(b / .116)
  if (!k) return
  ctx.save()
  ctx.globalAlpha = k
  wash(ctx, cue.x, cue.y, cue.width, cue.height / 2 + 303, cue.wide ? .84 : .765)
  ctx.translate(cue.x, cue.y)
  if (cue.ornament) for (const sign of [-1, 1]) sprig(ctx, cue.height, (a + .1) / 1.23, sign)
  for (const row of cue.rows) {
    ctx.font = row.font
    for (const m of row.glyphs) {
      const word = cue.unsung ? null : cue.words[m.index]
      const live = word ? ease((t - word.start + .137) / .183) * ease((word.end + .386 - t) / .407) : 0
      const rise = ease((a - .017 * Math.min(m.index, 5)) / .35)
      const top = row.baseline + 9 * (1 - rise) - 1.65 * live
      ctx.globalAlpha = k * (.78 + .22 * rise) * (word && word.start > t ? .935 : 1)
      ctx.fillStyle = row.emphasis ? (cue.cool ? '#daebf1' : '#ffd598') : '#fff5e2'
      ctx.lineWidth = 1.24
      ctx.strokeStyle = 'rgba(33,15,6,.58)'
      ctx.strokeText(m.value, m.at, top)
      ctx.fillText(m.value, m.at, top)
      if (live > .01) {
        ctx.globalAlpha = k * live * (row.emphasis ? .91 : .81)
        ctx.fillStyle = row.emphasis ? '#fff9da' : '#ffd389'
        ctx.fillText(m.value, m.at, top)
      }
    }
  }
  ctx.restore()
}
function opening(ctx, plan, before) {
  if (plan.opening === false || (!plan.opening && before < 1)) return () => {}
  const { in: start = 0, out: end = Math.min(5.47, before), subtitle = '', layout = [.28, .45, .45] } = plan.opening ?? {}
  const [x, y, w] = box(layout, 'Opening title')
  requireThat(typeof plan.title === 'string' && plan.title.trim() && typeof subtitle === 'string' &&
    Number.isFinite(start) && Number.isFinite(end) && start >= 0 && start < end && end <= before,
    'Opening must use the song title and finish before the first cue')
  ctx.font = '232px Song1'
  const size = Math.min(232, 232 * (w - 16) / ctx.measureText(plan.title).width)
  ctx.font = '39px Song0'
  const small = Math.min(39, 39 * w / Math.max(1, ctx.measureText(subtitle).width))
  requireThat(size >= 45 && small >= 25 && y - size * .85 >= 28 && y + (subtitle ? 152 : 96) < 1052,
    'Adjust opening title layout or disable the opening')
  return t => {
    if (t <= start || t >= end) return
    const a = t - start, fade = Math.min(.79, (end - start) / 3)
    ctx.save()
    ctx.translate(x, y)
    ctx.textAlign = 'center'
    ctx.fillStyle = '#fff2d6'
    ctx.shadowColor = 'rgba(6,3,0,.8)'
    ctx.shadowBlur = 12
    ctx.globalAlpha = ease(a / fade) * ease((end - t) / fade)
    ctx.font = size + 'px Song1'
    ctx.fillText(plan.title, 0, 28 + 11 * (1 - ease(a / 2)), w)
    if (subtitle) {
      ctx.shadowBlur = 4
      ctx.font = small + 'px Song0'
      ctx.fillStyle = '#efce94'
      ctx.globalAlpha *= ease((a - fade * .5) / fade)
      ctx.fillText(subtitle, 0, 127, w)
    }
    ctx.restore()
  }
}

for (const [i, style] of ['normal', 'italic'].entries()) {
  const path = fileURLToPath(new URL('./fonts/instrument-serif-' + style + '-latin.woff2', import.meta.url))
  requireThat(GlobalFonts.registerFromPath(path, 'Song' + i), 'Could not load Instrument Serif ' + style)
}
const plan = JSON.parse(readFileSync('shot-plan.json', 'utf8'))
const cues = JSON.parse(readFileSync('inputs/lettering.json', 'utf8'))
const shots = plan.shots.filter(s => s.startFrame !== undefined)
const frames = shots.reduce((n, shot) => n + shot.frames, 0)
const owners = shots.flatMap(shot => shot.cues.map(index => ({ shot, index })))
requireThat(Array.isArray(cues) && owners.length === cues.length && owners.every(({ index }, i) => i === index),
  'Each cue must be assigned once in song order')
const overrides = plan.shots.find(s => s.tool === 'ark-engine' && s.startFrame === undefined) ?? plan
const canvas = createCanvas(3840, 2160)
const ctx = canvas.getContext('2d')
let prior = 0
const rows = cues.map((cue, i) => {
  const first = (plan.captionInFrames ?? overrides.captionInFrames)?.[i]
  const last = (plan.captionOutFrames ?? overrides.captionOutFrames)?.[i]
  if (first !== undefined) cue.in = first / 24
  if (last !== undefined) cue.out = last / 24
  requireThat(Number.isFinite(cue.in) && Number.isFinite(cue.out) && cue.in >= prior &&
    cue.out <= frames / 24 && cue.out - cue.in >= .125, 'Cue ' + i + ' has invalid or overlapping times')
  prior = cue.out
  return compose(ctx, cue, owners[i].shot, i)
})
const drawTitle = opening(ctx, plan, cues[0]?.in ?? frames / 24)
if (process.argv[2] === '--layout') {
  process.stdout.write(JSON.stringify(cues.map(cue => ({ in: cue.in, out: cue.out, lines: cue.lines }))))
} else if (process.argv[2] === '--stream') {
  for (let frame = 0; frame < frames; frame++) {
    const t = frame / 24
    ctx.resetTransform()
    ctx.clearRect(0, 0, 3840, 2160)
    ctx.scale(2, 2)
    drawTitle(t)
    for (const cue of rows) if (cue.in <= t && t < cue.out) drawCue(ctx, cue, t)
    const rgba = Buffer.from(ctx.getImageData(0, 0, 3840, 2160).data.buffer)
    if (!process.stdout.write(rgba)) await once(process.stdout, 'drain')
  }
} else {
  throw new Error('Specify --layout or --stream')
}
