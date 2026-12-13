// Private full-song handoff. No selection, approval, scheduling or publishing calls.
import { execFileSync } from 'node:child_process';
import { createHash, randomUUID } from 'node:crypto';
import { constants, createReadStream } from 'node:fs';
import { copyFile, lstat, mkdir, readFile, realpath, rm, writeFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseArgs } from 'node:util';

const ensure = (ok, message) => { if (!ok) throw new Error(message); };
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
const readJSON = async file => JSON.parse(await readFile(file, 'utf8'));
const save = (file, data) => writeFile(file, JSON.stringify(data, null, 2) + '\n', { flag: 'wx', mode: 0o600 });
const validId = id => typeof id === 'string' && /^[a-z0-9][a-z0-9:._-]{0,255}$/i.test(id);
const workPath = id => '/works/' + encodeURIComponent(id);

async function sha(file) {
  const before = await lstat(file, { bigint: true });
  ensure(before.isFile() && before.size > 0n, 'Expected a non-empty regular file.');
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(file)) hash.update(chunk);
  const after = await lstat(file, { bigint: true });
  ensure(['dev', 'ino', 'size', 'mtimeNs', 'ctimeNs'].every(k => before[k] === after[k]),
    'File changed during hashing.');
  return hash.digest('hex');
}

const dataDir = () => process.env.STUDIO_DATA_DIR || join(homedir(), 'Library', 'Application Support', 'Music Studio');

async function studio(path, method = 'GET', data) {
  const port = process.env.STUDIO_PORT || '4319';
  ensure(/^\d{1,5}$/.test(port) && +port > 0 && +port <= 65535, 'Invalid Studio port.');
  const token = (await readFile(join(dataDir(), 'api-token'), 'utf8')).trim();
  ensure(token && !/\s/.test(token), 'Missing or invalid local Studio token.');
  const res = await fetch('http://127.0.0.1:' + port + '/api/v1' + path, {
    method, redirect: 'error', signal: AbortSignal.timeout(120000),
    headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
    body: data && JSON.stringify(data),
  });
  ensure(res.ok, 'Studio ' + method + ' failed (HTTP ' + res.status + ').');
  return res.json();
}

// Only pin approved songs. Never use the compressed website delivery hash as a master hash.
async function selection(api, work, take) {
  ensure(validId(work) && validId(take), 'Supply exact --work and --take IDs.');
  const w = await api(workPath(work));
  const approved = w.takes?.filter(t => t.approved === true);
  const t = approved?.[0];
  ensure(w.id === work && !w.mergedInto && ['chapter', 'thematic'].includes(w.kind) &&
    w.audioStatus === 'approved' && w.approvedTakeId === take && approved?.length === 1 &&
    t.id === take && (!t.audioUrl || t.audioUrl === w.audioUrl), 'Studio work or approved take mismatch.');
  ensure(typeof w.lyrics === 'string' && w.lyrics.trim(), 'Studio lyrics missing.');
  const lyrics = w.lyrics.replace(/\r\n?/g, '\n');
  const hashes = [t.sha256, w.audioReview?.sourceSha256].filter(Boolean);
  if (t.artifactId) {
    const a = (await api(workPath(work) + '/artifacts')).find(a => a.id === t.artifactId);
    ensure(a?.workId === work && a.role === 'audio' && a.reviewStatus === 'approved' &&
      a.sha256 && a.approvedSha256 === a.sha256, 'Selected audio artifact no longer approved.');
    hashes.push(a.sha256);
  }
  ensure(new Set(hashes).size <= 1, 'Studio source hashes conflict.');
  const selectionSha256 = digest(JSON.stringify([work, take, w.title, w.kind, w.audioUrl, t.url,
    t.audioUrl, t.artifactId, hashes[0], lyrics]));
  return { w, lyrics, selectionSha256, expected: hashes[0] };
}

function deliveryMatches(w, hash) {
  const delivery = w.publications?.website?.evidence?.audioDelivery;
  return delivery?.approvedTakeId === w.approvedTakeId && delivery.sha256 === hash;
}

// Studio may retain a WAV alongside a compressed website rendition. Bind both
// through the existing delivery manifest and verify the actual private master.
async function sourceEvidence(root, values, w, expected) {
  const { work, take } = values;
  if (!values.receipt) {
    ensure(expected, 'URL-only take requires --receipt from the private master export.');
    return { expected };
  }
  const receipt = await readJSON(resolve(root, values.receipt));
  if (Array.isArray(receipt.objects)) {
    const matches = receipt.objects.filter(r => r.workId === work && r.approvedTakeId === take);
    const r = matches[0];
    ensure(matches.length === 1 && r.verifiedAt && /^[a-f0-9]{64}$/.test(r.sourceSha256) &&
      /^[a-f0-9]{64}$/.test(r.sha256) && deliveryMatches(w, r.sha256), 'Wrong or stale delivery manifest.');
    const name = [work.replaceAll(':', '-'), take, r.sourceSha256.slice(0, 16)].join('-') + '.wav';
    return { expected: r.sourceSha256, deliverySha256: r.sha256, master: join(dataDir(), 'suno-wav-masters', name) };
  }
  ensure(receipt.work === work && receipt.take === take, 'Wrong private master receipt.');
  return { expected: receipt.sha256 };
}

async function freezeAudio(master, wav, masterSha256) {
  const [track] = JSON.parse(execFileSync('ffprobe', ['-v', 'error', '-protocol_whitelist', 'file',
    '-select_streams', 'a:0', '-show_entries', 'stream=codec_name,sample_rate,channels', '-of', 'json', master])).streams;
  ensure(track, 'Source audio missing.');
  const same = /\.wav$/i.test(master) && track.codec_name === 'pcm_s16le' &&
    track.sample_rate === '48000' && track.channels === 2;
  const temp = wav + '.' + randomUUID() + '.wav';
  try {
    if (!same) {
      ensure(master !== wav, 'Use --wav with a separate original master for conversion.');
      execFileSync('ffmpeg', ['-v', 'error', '-nostdin', '-n', '-protocol_whitelist', 'file', '-i', master,
        '-map', '0:a:0', '-map_metadata', '-1', '-c:a', 'pcm_s16le', '-ar', '48000', '-ac', '2', temp]);
    }
    const source = same ? master : temp;
    if (source !== wav) {
      await copyFile(source, wav, constants.COPYFILE_EXCL).catch(e => { if (e.code !== 'EEXIST') throw e; });
    }
    const sourceSha256 = await sha(wav);
    ensure(sourceSha256 === (same ? masterSha256 : await sha(temp)) && await sha(master) === masterSha256,
      'Existing project WAV differs from the approved source or source changed during conversion.');
    return sourceSha256;
  } finally { await rm(temp, { force: true }); }
}

async function register(api, root, pin, verify) {
  const out = join(root, 'out');
  const film = join(out, 'film.mp4');
  const review = await readJSON(join(out, 'review.json'));
  const sha256 = await sha(film);
  const planBytes = await readFile(join(root, 'shot-plan.json'));
  const plan = JSON.parse(planBytes);
  ensure(plan.mode === 'cinematic' && plan.kind === 'song-film' && plan.source?.sha256 === pin.sourceSha256 &&
    plan.source.lyrics === pin.lyricsSha256 && plan.source.studio === await sha(join(root, 'inputs', 'studio.json')),
    'Shot plan does not bind this Studio pin.');
  ensure(review.passed === true && review.sha256 === sha256 && review.sourceSha256 === pin.sourceSha256 &&
    review.planSha256 === digest(planBytes) && review.quality?.machineAudioVerified === true &&
    review.quality?.independentVisualReviewed === true && review.quality?.technicalVerified === true &&
    review.reportSha256 === await sha(join(out, 'gauntlet', 'review.json')), 'Missing or stale encoded-film review.');
  // Studio retains an absolute path. A later render must leave these bytes intact.
  const dir = join(out, 'editions', sha256);
  await mkdir(dir, { recursive: true });
  const filePath = join(dir, 'film.mp4');
  const attempt = join(dir, 'registration-attempt.json');
  const receipt = join(dir, 'studio-registration.json');
  const url = workPath(pin.work) + '/artifacts';
  const lookup = async () => {
    const found = (await api(url)).filter(a => a.workId === pin.work && a.role === 'video' && a.sha256 === sha256);
    ensure(found.length <= 1, 'Multiple Studio matches. Reconcile their manifests.');
    return found[0];
  };
  let artifact = await lookup();
  if (!artifact) {
    await copyFile(film, filePath, constants.COPYFILE_EXCL | constants.COPYFILE_FICLONE)
      .catch(e => { if (e.code !== 'EEXIST') throw e; });
    ensure(await sha(filePath) === sha256, 'Edition copy differs from reviewed bytes.');
    await verify();
    // Durable single-flight record survives a lost response or process exit.
    await save(attempt, { work: pin.work, take: pin.take, sha256, at: new Date().toISOString() })
      .catch(e => {
        if (e.code === 'EEXIST') throw new Error('Registration unresolved. Inspect Studio before retrying.');
        throw e;
      });
    let posted;
    try { posted = await api(url, 'POST', { role: 'video', profile: 'ark-cinematic', filePath, sha256 }); }
    catch { /* Reconcile from Studio. Never retry a POST here. */ }
    artifact = await lookup();
    ensure(artifact && (!posted || posted.id === artifact.id), 'Registration uncertain. Reconcile in Studio.');
  }
  ensure(artifact.id && artifact.filePath && artifact.mimeType === 'video/mp4' &&
    ['approved', 'pending', 'changes_requested'].includes(artifact.reviewStatus) &&
    await sha(artifact.filePath) === sha256, 'Existing Studio manifest needs reconciliation.');
  await verify();
  const result = { work: pin.work, take: pin.take, sha256, artifactId: artifact.id, reviewStatus: artifact.reviewStatus };
  await save(receipt, result).catch(async e => {
    if (e.code !== 'EEXIST') throw e;
    ensure((await readJSON(receipt)).artifactId === artifact.id, 'Studio receipt ID changed.');
  });
  return result;
}

export async function runStudio(args, cwd = process.cwd(), api = studio) {
  const [action, ...flags] = args;
  ensure(['pin', 'check', 'link', 'register'].includes(action), 'Use studio.mjs pin|check|link|register.');
  const { values } = parseArgs({ args: flags, options: action === 'pin' ? {
    work: { type: 'string' }, take: { type: 'string' }, wav: { type: 'string' }, receipt: { type: 'string' },
  } : {} });
  const root = await realpath(cwd);
  const film = await readJSON(join(root, 'film.json'));
  ensure(film.kind === 'song-film' && film.mode === 'cinematic', 'Only cinematic song films can use this route.');
  const inputs = join(root, 'inputs');
  const pinFile = join(inputs, 'studio.json');
  const wav = join(inputs, 'original.wav');
  const text = join(inputs, 'lyrics.txt');
  if (action === 'pin') {
    const { work, take } = values;
    const { lyrics, expected, selectionSha256, w } = await selection(api, work, take);
    const proof = await sourceEvidence(root, values, w, expected);
    const master = values.wav ? resolve(root, values.wav) : (proof.master || wav);
    const masterSha256 = await sha(master);
    ensure(proof.expected === masterSha256 && (!expected || expected === masterSha256),
      'Master differs from approved Studio SHA-256.');
    await mkdir(inputs, { recursive: true });
    const sourceSha256 = await freezeAudio(master, wav, masterSha256);
    await writeFile(text, lyrics, { flag: 'wx', mode: 0o600 }).catch(e => { if (e.code !== 'EEXIST') throw e; });
    ensure(await sha(text) === digest(lyrics), 'Existing project lyrics differ from Studio.');
    await save(pinFile, { work, take, masterSha256, sourceSha256, lyricsSha256: digest(lyrics), selectionSha256,
      deliverySha256: proof.deliverySha256 });
  }

  const pin = await readJSON(pinFile);
  const verify = async () => {
    const { w, lyrics, expected, selectionSha256 } = await selection(api, pin.work, pin.take);
    ensure(selectionSha256 === pin.selectionSha256 && (!expected || expected === pin.masterSha256) &&
      (!pin.deliverySha256 || deliveryMatches(w, pin.deliverySha256)) &&
      await sha(wav) === pin.sourceSha256 && digest(lyrics) === pin.lyricsSha256 &&
      await sha(text) === pin.lyricsSha256, 'Pinned take, WAV or lyrics changed. Reconcile before continuing.');
    return w;
  };
  const work = await verify();
  if (action === 'register') return register(api, root, pin, verify);
  if (action === 'link' && work.externalVideoProjectPath !== root) {
    ensure(!work.externalVideoProjectPath && Number.isSafeInteger(work.version), 'Existing Studio link or unknown version.');
    await api(workPath(pin.work), 'PATCH', { version: work.version, externalVideoProjectPath: root });
    ensure((await verify()).externalVideoProjectPath === root, 'Studio project link was not verified.');
  }
  return { ...pin, linked: action === 'link' || work.externalVideoProjectPath === root };
}

if (process.argv[1] && fileURLToPath(import.meta.url) === resolve(process.argv[1])) {
  runStudio(process.argv.slice(2)).then(result => console.log(JSON.stringify(result, null, 2)))
    .catch(e => { console.error(e.message); process.exitCode = 1; });
}
