# Cinematic lettering and assembly

Use `python3 cinema.py layout`, `python3 cinema.py check`, and `python3 cinema.py render` from the prepared song directory. The parent runtime checks the plan and Studio selection. These commands use Python 3.11+, Node with `@napi-rs/canvas` 1.0.9, and FFmpeg/ffprobe with libx264 and AAC. Instrument Serif Latin regular and italic ship with their [SIL Open Font License](fonts/OFL-instrumentserif.txt).

* **Layout** checks timing, line breaks, measured text size, margins and crop geometry without UHD files. It cannot see the scene. Inspect the encoded lyrics against faces, hands, moving objects and backgrounds.
* **Check** also validates the song and shot hashes, native reviews, upscale receipts, clip dimensions, frame counts and frame rate. Neither check encodes media or updates progress.
* **Render** uses each verified UHD take in plan order. The type stream uses the same 24 fps clock as the cut. FFmpeg maps only the full original recording to AAC. It never mixes generated or guide audio. Frame counts from FFmpeg feed `out/progress.json`. After decode and input revalidation, the compositor writes `out/film.mp4`, `out/film.srt` and finally `out/assembly.json`. A successful encode still needs encoded-film review.

## Direction controls

In `inputs/lettering.json`, use one object per cue in timeline order. Times are seconds from song start. The words and line breaks must preserve the canonical text. Assign each zero-based cue index to exactly one shot, even for text held across a cut.

```json
{
  "text": "One two",
  "lines": ["One", "two"],
  "words": [{"w": "One", "start": 5.12, "end": 5.61}, {"w": "two", "start": 5.67, "end": 6.22}],
  "in": 5.0, "out": 6.7,
  "accent": 1, "layout": [0.74, 0.45, 0.36], "ornament": true
}
```

* `layout` sets normalized center X, center Y and maximum width. Otherwise the shot's `side` selects left, right, top, bottom or center (`L`, `R`, `T`, `B`, `D`). Keep `N` for unlettered shots. Check each placement manually. Rebreak lines or widen the box if they become too small.
* `accent` is the zero-based italic emphasis line. Omit it for plain type. `cool: true` switches the accent from gold to pale blue. `ornament: true` grows a restrained sprig. Use these where the words warrant them. Mark a verified unsung canonical intertitle `unsung: true` and omit its words.
* Display windows cannot overlap. For a cut, `brief.json` may override individual edges using `captionInFrames` or `captionOutFrames`, each mapping cue indexes to absolute frame numbers. Leave enough room to read the whole phrase and its final syllable. Display edges tolerate up to 100 ms of word-boundary uncertainty.
* The title appears in available opening silence. Use `opening: false` to omit it. An optional `opening` object takes `in`, `out`, `layout` and a real `subtitle` such as the chapter reference. It must finish before the first cue.
* A shot's optional `framing` accepts `crop: [width,height,x,y]` in even UHD pixels at 16:9, `flip: true` for deliberate horizontal reversal, and numeric `grade` keys `gamma`, `brightness`, `saturation`, `contrast`. For a vertical adjustment use `followY: [firstFrame,lastFrame,targetY]`. For an internal cut use `firstCrop` with `cutAt` instead. These frame numbers are local to the shot. Recheck eyelines and object ownership after reframing.

The implementation lives in `edit.py` and `lettering.mjs`. Run `python3 -B engine/cinematic/compositor/test_edit.py` from the Ark checkout for offline tests. Set `ARK_TEST_CODEC=1` for the optional disposable CPU-only codec test. It exercises two color-bar clips with a test tone and verifies that the decoded master contains only the silent fixture WAV. Set `ARK_TOOLBOX` to the render toolbox directory for plan validation in that test. The temporary receipts are synthetic and exercise no GPU service.
