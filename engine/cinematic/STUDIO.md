# Media Studio handoff for cinematic song films

Run these commands **inside the new standalone film directory**. Use this route for a full song with an approved recording. Stories, Shorts and social clips have separate workflows.

The adapter requires current Node, FFmpeg and FFprobe. It uses the local Studio API on loopback port 4319, reading the bearer token from the Studio data directory. Use `STUDIO_PORT` or `STUDIO_DATA_DIR` if the local installation differs. Never put a token on the command line. Keep `inputs/`, `out/` and all media, private plans and receipts outside the public repository.

## Pin the approved take before preparing scenes

Resolve the exact canonical work ID and its approved take from Studio. Check that the saved lyrics reflect the recording. For a delivered song with a retained Studio WAV master, use the verified delivery manifest.

```sh
node studio.mjs pin --work "$WORK_ID" --take "$TAKE_ID" --receipt "$DELIVERY_MANIFEST"
node studio.mjs check
```

The manifest's `objects[]` row must match the work, approved take and Studio website delivery evidence. Its `sourceSha256` verifies the private master in Studio's `suno-wav-masters` directory. The delivery SHA verifies the compressed rendition separately.

For a local master carrying an approved Studio hash, use `--wav "$MASTER"` instead of the manifest. A URL-only take can also use `--wav "$MASTER" --receipt "$INTAKE_RECEIPT"` with an existing verified intake record containing `{work,take,sha256}`. Preserve that evidence. Never invent a receipt to pass a check. A source in a different audio format is decoded to 48 kHz stereo signed 16-bit PCM without changing its original file.

Pinning writes `inputs/original.wav`, `inputs/lyrics.txt` (Studio text including section headings, normalized line endings) and `inputs/studio.json`. The pin captures both master and project WAV hashes. Existing conflicting files are preserved. On resume, run `check` instead of re-pinning. Resolve changed takes, lyrics or files before proceeding. Keep earlier reviewed edits intact.

## Optional local Studio writes

```sh
node studio.mjs link      # when this is the authorized external progress project
node studio.mjs register  # only after encoded review, for private Studio review
```

`link` uses the current work version and verifies Studio's `externalVideoProjectPath` after saving. It refuses to replace another project. Studio reads `film.json`, `out/progress.json` and the presence of `out/film.mp4`. Progress has no approval effect.

`register` verifies the current take, plan binding to the exact pin, and `out/review.json` with `passed: true`, `sha256`, `sourceSha256` and `planSha256` matching the encoded film, project WAV and shot plan. It also requires verified technical, machine audio and independent visual checks, and matches the exact gauntlet report hash. It checks for existing artifacts by work and exact video SHA. For new bytes it makes a stable copy in `out/editions/<sha256>/film.mp4`, registers a **pending** video, re-reads the manifest, and records `studio-registration.json` in that edition's folder. Keep this folder at its original path while Studio references it.

A lost response triggers a manifest lookup. A later `register` can reconcile a matching artifact. If the first attempt remains unresolved, the durable attempt record blocks another submission. Check Studio's work, artifact records and events before any manual recovery. The adapter never approves, selects, schedules or publishes a film.
