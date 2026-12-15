# Cinematic song films

Ark's cinematic mode turns an authored song edit into reference-conditioned FastH3 takes, then composites the selected motion and timed words into a 24 fps, 3840 × 2160 master. Generation uses 1920 × 1088, cropped to 1920 × 1080 and upscaled with RTX VSR Ultra before lettering. The original song is the sole soundtrack. The generative performances come from H3. They are neither captured actors nor 3D rigs.

Use the **ark-cinematic-video** skill for generative full-song films in Media Studio. Keep code-only work, Shorts, story videos, reels and publishing on their own routes. The mode is explicit. It never launches generation from a style prompt alone.

## Create a standalone film

Use Node 22+, Python 3.11+ with requests, FFmpeg, FFprobe and the configured GPU controller. Run from the engine checkout. Pick an unused directory.

```sh
CLI="$PWD/engine/cli.mjs"
node "$CLI" create --mode cinematic --id "$SLUG" --title "$TITLE" --out "$FILM"
cd "$FILM"
npm install
node studio.mjs pin --work "$WORK" --take "$TAKE" --receipt "$DELIVERY_MANIFEST"
node "$CLI" cinematic clock
```

The `cinematic init` alias accepts the same ID, title and destination. The created film includes its own generation, upscale, lettering and editing code. See the copied STUDIO.md for source selection, alternatives to a delivery manifest, and recovery. A standalone non-Studio project can supply its own verified `inputs/original.wav` (48 kHz stereo PCM16) and `inputs/lyrics.txt`. Archive the private project with its inputs and receipts outside Git.

Read the render toolbox and rules before planning production. Follow the toolbox template and validator for any reference generation. Archive the reference plan before preparing the motion plan. Use permitted, reviewed PNGs in inputs/. Keep an identity anchor per actor, then prepare the actual shot reference with the right faces, wardrobe, blocking, period and props. **Only the shot reference conditions the image.** Compare it visually to the anchors.

## Direct from music and story

`clock` reads the recorded sample count. Each frame starts exactly 2,000 samples after the last. Choose as many takes as the song needs. Find entrances, pauses, changes of speaker, emotional turns and physical actions. Round absolute cut times to frames and subtract adjacent boundaries. Sum exactly to the reported frame count. The last picture frame may outlast audio by less than one frame. Never stretch the song. This preset supports up to 175 output frames per generation. For longer action, choreograph a motivated cut or plan reviewed continuation chunks separately.

Edit `brief.json`. Set `direction.look` and `direction.inspiration` from visual research, including a documented no-match where appropriate. `public_product` selects the applicable toolbox rules. Choose a film-wide performance, with a complete replacement object on any shot that differs. The skill chooses the treatment from the story when none is specified. Direct visible singers on appropriate lines by default. Use silent action for narration, listeners and cutaways. New briefs set `"singingSync":"synced"`. This setting controls every named singing performance unless its own `sync` overrides it. Omitted settings preserve synced singing in older briefs. To direct free singing without AudioDrive across the film, set `"singingSync":"unsynced"`. To opt out on one take only, set `"performance":{"mode":"sing","performer":"Lead","sync":"unsynced"}` there. A shot may likewise opt back in with `"sync":"synced"`. Unsynced singing prompts visible melodic acting using the timed lyric, with no vocal guide or promise of matching syllables. It still uses the unaltered song and timed captions. Missing stems never trigger a fallback.

| Performance object | Acting and conditioning |
| --- | --- |
| `{"mode":"silent"}` | Keep mouths still. Omni uses the shot image and physical direction. |
| `{"mode":"sing","performer":"Lead"}` | AudioDrive follows the isolated sung phrase at the original sample offset. Synced singing requires aligned words and `inputs/voice.wav` with the same format, length and time origin as the mix. |
| `{"mode":"speak","performer":"Witness"}` | Converse at a natural pace, using the shot's cue text. An optional `text` supplies other acting words. Omni receives no audio guide. Inspect the actual result for conversational movement. This cannot guarantee exact phonemes. |

A performer must be in the shot's cast. A global singer or speaker works for a whole performance. Override with silent for cutaways or a different named performer for a reply. A speaker's acting text never changes the lyrics, captions or audio. Never prompt another person to mouth the line.

Example fields inside the generated brief, illustrating a single beat of a longer edit:

```json
{
  "direction": {
    "look": "Earth tones and daylight through the courtyard awning",
    "inspiration": ["No matching library entry for this courtyard exchange"]
  },
  "performance": {"mode":"silent"},
  "cast": {
    "Witness": {"ref":"witness-anchor","description":"Grey curls, blue mantle, narrow gold trim"}
  },
  "shots": [{
    "id":"reply-a", "frames":108, "seed":9307, "ref":"reply-angle",
    "provenance":"Approved cast and location plate, production reference receipt reply-angle",
    "cast":["Witness"], "side":"R", "cues":[0],
    "story":"The witness acknowledges the offer.",
    "prompt":"Profile on the left. He turns to the petitioner and nods once.",
    "outcome":"His gaze settles on the petitioner and his head comes to rest.",
    "performance":{"mode":"speak","performer":"Witness"}
  }]
}
```

Use bare file stems for references, such as `inputs/reply-angle.png`. Each shot needs a unique ID, an explicit integer seed, a cast array (empty for scenery), and cue indexes (empty when none). Use an actual end state that can be rejected on review. For a transfer, identify who has the object at the end.

Write `inputs/lettering.json` as an ordered array. See compositor/README.md for word timing, type, per-cue placement, framing and grade. Preserve every canonical word except standalone bracketed section labels. Assign a cue to the shot where it starts, even if text crosses a cut. Mark a verified unsung intertitle with `unsung:true` and no word timings. For a singer, include the actual phrase and leave unrelated vocals outside that shot. Check cue windows against the performance.

## Produce in stages

The CLI reads private GPU settings from `~/.config/ark/cinematic.json`, overridden by environment variables. See runner/README.md for the names and host assumptions. Direct standalone execution with `python3 cinema.py` uses environment variables. The toolbox must be configured before a live submission.

```sh
node "$CLI" cinematic prepare
python3 "${ARK_TOOLBOX:-/Volumes/DATA/render-toolbox}/scripts/validate_plan.py" shot-plan.json
node "$CLI" cinematic layout
node "$CLI" cinematic generate --dry-run
node "$CLI" cinematic generate "$ID"
# Watch the actual native take with its source excerpt. Record specific evidence.
node "$CLI" cinematic accept-hd "$ID" --sha256 "$REVIEWED_SHA256" --notes "$OBSERVATIONS"
node "$CLI" cinematic upscale "$ID"
node "$CLI" cinematic status
```

The compiler writes the shot plan, pinned graphs, singer guides, timed Ark project and Studio film manifest. Live generation validates the toolbox, rechecks Studio selection, and uses the existing queue, controls and leases. Omit take IDs to run a whole stage. Start with the most demanding beats. Inspect the decoded motion, including beginnings and endings, identities, costume, eyelines, anatomy, period details, actual contact, handoffs, role-specific mouth movement and caption clearance. Preserve rejected clips. Reconcile any uncertain submission before assigning a fresh take ID and seed. Edit the brief and prepare again. Existing jobs with changed graphs are protected. Keep previous masters in separate editions.

## Finish and hand off

Run `node "$CLI" cinematic check` after reviewing the UHD shots. Run `node "$CLI" cinematic render` to assemble and run encoded checks, or use the standalone `npm run render` and then `node "$CLI" cinematic review`. Use review to resume a finished encode without recomputing the film. The output folder holds film.mp4, film.srt, assembly.json and the evidence. The generic web-motion render command is disabled for this project type.

The gauntlet scans every decoded frame for freezes. Set a positive `maxStaticSeconds` in the brief to tune the one-second default when the story calls for stillness. Studio Critic is advisory. Inspect its output and the real film in motion, including the full audio, syllables, lyrics in context, cut continuity and UHD artifacts. An unavailable critic means missing evidence. The measured audio review uses the canonical sung text, decoded comparison, local ASR and forced alignment. Resolve failed checks before handoff. Have an independent reviewer inspect the exact encode against the Ark rubric. Record the reviewer's real scores in a JSON object with lyricLegibility, semanticMotion, photorealism, composition and continuity, each from 0 to 10. Omit sync for a visual-only review. Record observations and any failures faithfully.

```sh
node "$CLI" approve-review --report out/gauntlet/review.json --reviewer "$REVIEWER" --scores "$SCORES_JSON" --notes "$OBSERVATIONS"
```

Run `node "$CLI" cinematic seal` to bind the independent visual verdict and machine audio pass to the reviewed edition. This creates no publication approval.

For an authorized Studio project, `node studio.mjs link` attaches progress. After sealing, `node studio.mjs register` registers the exact pending edition and verifies the receipt. Neither command publishes. Keep Photos, private review delivery and public release verification separate.

## Editorial review for new cinematic projects

Use the following commands from a newly initialized film. The equivalent standalone commands start with `python3 -B cinema.py`. Reports live under private `out/`. Nothing here changes the directed cut, approves a take, submits a job or publishes. Existing standalone projects keep their own runtime.

### Before spending GPU time

Run `node "$CLI" cinematic direct` on a draft brief before preparing the references. It needs only a nonempty shot list with IDs and positive frame lengths. It uses the original mix and aligned cues when present. `prepare` refreshes `out/direction.json`. Read the flagged shot IDs, frame windows, exception reasons and suggested checks. Check cuts against the actual song. Window RMS describes relative loudness and cannot identify beats, emotional intent or vocal sync.

The optional per-shot `editorial` object makes the director's choices explicit. For example, a shot can describe a handoff and deliberate stillness.

```json
{
  "editorial": {
    "intent": "The guest accepts the invitation",
    "scale": "detail", "camera": "static", "light": "flame",
    "hero": true, "cut": "match",
    "enter": {"cup": "host"}, "exit": {"cup": "guest"},
    "reason": "The held note lasts until the guest takes the cup"
  }
}
```

Unspecified scale, camera and light can be inferred from simple English prompt cues. Unknowns remain unknown. Check runs of similar duration, scale, lighting, camera direction or repeated outcomes, missing intent, hero contrast, sustained syllables and abrupt changes in shared state keys. Use the same state names and values across cuts. A reason records a motivated choice and exempts a hold from the low-motion penalty. Repetition can be intentional.

### Compare real footage

Use Python with NumPy and OpenCV including FFmpeg and the bundled face cascade (for example `pip install numpy opencv-python-headless` in the project environment). No model downloads or cloud service. The standard-library direction check works independently. Automatic analysis reports unavailability on stderr without failing a completed GPU job. Disregard older evidence after an error. Run the explicit command to diagnose it.

- `node "$CLI" cinematic takes` reads the prepared cut. Successful live generation, HD acceptance, check and render refresh this analysis. Read `out/takes.json` before upscaling. Inspect excluded, missing or failed takes and watch the cuts. The report records mean frame changes, visual near-duplicates, boundary differences and each candidate's score. A gap breaks the sequence. Preserve every original ID, graph and receipt.
- To compare alternate takes, put a private map in `inputs/takes.json`. Outer keys are current shot IDs. Inner keys name existing native takes in this film. Pin every alternative and rating to its full clip SHA-256. For example, `{"reply":{"reply":{"sha256":"…","rating":8},"reply-b":{"sha256":"…","rating":9},"reply-c":{"sha256":"…","reject":true}}}`. Only nominate alternatives that perform the same beat, role and words. Ratings range from 0 to 10 and default to 5. Set `reject` to exclude a failed performance. A mismatched receipt, graph, guide or duration also excludes a take.
- The editor chooses a suggested path across each available run. It weighs ratings, existing HD review, near-still footage and both sides of each cut. The incoming shot's `cut` may favor `match`, `contrast` or the default `normal`. The sequence score is the best total achievable with that candidate included. Scores compare alternatives within a run. To use an alternative, direct the new selection in a new edition and follow the usual preparation and review process.
- `out/visual-index.json` retains only selected clips with a matching positive HD review. Use `cinematic recall --image inputs/angle.png --query guest --limit 3` with either or both arguments. By default this searches the current index. Repeat `--library /path/to/out/visual-index.json` on `recall` or `takes` to search or compare explicitly chosen private snapshots across films. Regenerate source indexes after edits. Images are compared against five sampled frames using color layout, edges and palette. Text matches story, outcome and cast words. These signals cannot establish actor identity, physical continuity, correct acting or creative approval. No project directories are scanned.

### Vertical excerpts

For a clean 9:16 alternative edit, run `node "$CLI" cinematic portrait --first first-id --last last-id` with inclusive shot IDs. Omit the range for the full film. The tracker samples frontal faces every four frames, smooths motion within each shot, flags clipping and falls back to center with a warning. For off-axis faces, props and group shots, set `editorial.focus` to increasing pairs of local frame and normalized horizontal center, for example `[[0,0.3],[35,0.65]]`. Author this before preparation. Review the track and all warnings.

`out/portrait.json` gives offsets, source hashes, caption windows and an FFmpeg argument array in `export.argv` for the project root. `out/portrait.ffgraph` assembles clean native takes at 1080 × 1920 with the exact original mix excerpt. `out/portrait.srt` carries the excerpt's retimed lyrics separately. Use a recent FFmpeg supporting `-/filter_complex`. The command prepares these files only. Check the hashes and reviewed status before using the array in an authorized render. It targets `out/portrait.mp4` without overwrite. Landscape grades, reframes and burned-in type are not inherited. Review caption layout, shot continuity and the resulting encode separately. Keep Media Studio's existing clip and publication process.
