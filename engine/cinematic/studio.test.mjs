import test from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { execFileSync } from 'node:child_process';
import { mkdtemp, mkdir, realpath, writeFile, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { runStudio } from './studio.mjs';

const digest = bytes => createHash('sha256').update(bytes).digest('hex');

async function fixture(t, convert = false) {
  const root = await realpath(await mkdtemp(join(tmpdir(), 'ark-studio-')));
  t.after(() => rm(root, { recursive: true, force: true }));
  const put = (path, data) => writeFile(join(root, path), typeof data === 'string' ? data : JSON.stringify(data));
  const get = path => readFile(join(root, path), 'utf8');
  await put('film.json', { mode: 'cinematic', kind: 'song-film' });
  const master = join(root, convert ? 'master.flac' : 'master.wav');
  execFileSync('ffmpeg', ['-v', 'error', '-nostdin', '-f', 'lavfi', '-i',
    convert ? 'anullsrc=r=44100:cl=mono' : 'anullsrc=r=48000:cl=stereo', '-t', '0.1', master]);
  const take = { id: 'take-1', approved: true, sha256: digest(await readFile(master)) };
  const work = { id: 'chapter:demo:1', kind: 'chapter', title: 'Demo', approvedTakeId: take.id,
    audioStatus: 'approved', version: 3, lyrics: '[A]\r\nOne two', takes: [take] };
  const state = { work, take, artifacts: [], writes: [] };
  async function api(path, method = 'GET', data) {
    const url = '/works/chapter%3Ademo%3A1';
    if (method === 'GET' && path === url) return structuredClone(work);
    if (method === 'GET' && path === url + '/artifacts') return structuredClone(state.artifacts);
    state.writes.push({ path, method, data });
    if (method === 'PATCH' && path === url) {
      Object.assign(work, data);
      return work;
    }
    if (method === 'POST' && path === url + '/artifacts') {
      const record = { ...data, workId: work.id, id: 'video-1', reviewStatus: 'pending', mimeType: 'video/mp4' };
      if (state.loss !== 'before') state.artifacts.push(record);
      if (state.loss) throw new Error('Lost connection');
      return record;
    }
    throw new Error('Unexpected call');
  }
  const run = (...args) => runStudio(args, root, api);
  const pin = (...extra) => run('pin', '--work', work.id, '--take', take.id, '--wav', master, ...extra);
  async function reviewed() {
    const { sourceSha256, lyricsSha256 } = await pin();
    await mkdir(join(root, 'out'));
    await put('out/film.mp4', 'reviewed edition');
    await put('shot-plan.json', { kind: 'song-film', mode: 'cinematic',
      source: { sha256: sourceSha256, lyrics: lyricsSha256, studio: digest(await get('inputs/studio.json')) } });
    await mkdir(join(root, 'out/gauntlet'));
    await put('out/gauntlet/review.json', 'reviewed report');
    const review = { quality:{machineAudioVerified:true, independentVisualReviewed:true, technicalVerified:true},
      reportSha256:digest('reviewed report'), sha256: digest('reviewed edition'), sourceSha256,
      planSha256: digest(await get('shot-plan.json')), passed: true };
    await put('out/review.json', review);
    return review;
  }
  return { root, put, get, run, pin, reviewed, state };
}

test('only approved full-song identity can be pinned, no remote mutations', async t => {
  const { state, run, pin, get, put } = await fixture(t);
  const { take, work } = state;
  work.approvedTakeId = 'other';
  await assert.rejects(pin(), /take mismatch/);
  work.approvedTakeId = take.id;
  const masterSha256 = take.sha256;
  take.sha256 = 'f'.repeat(64);
  await assert.rejects(pin(), /approved Studio SHA/);
  take.sha256 = masterSha256;
  const pinData = await pin();
  assert.equal(pinData.sourceSha256, masterSha256);
  assert.equal(await get('inputs/lyrics.txt'), '[A]\nOne two');
  assert.deepEqual(await run('check'), pinData);
  work.lyrics += ' edit';
  await assert.rejects(run('check'), /changed/);
  work.lyrics = '[A]\nOne two';
  await put('inputs/lyrics.txt', 'changed locally');
  await assert.rejects(run('link'), /changed/);
  await put('inputs/lyrics.txt', work.lyrics);
  await put('inputs/original.wav', 'swapped');
  await assert.rejects(run('check'), /changed/);
  await put('film.json', { mode: 'cinematic', kind: 'story' });
  await assert.rejects(run('link'), /song films/);
  assert.deepEqual(state.writes, []);
});

test('URL-only master requires matching evidence, converts without replacing source', async t => {
  const { state, put, pin, run } = await fixture(t, true);
  const receipt = { work: state.work.id, take: state.take.id, sha256: state.take.sha256 };
  delete state.take.sha256;
  await assert.rejects(pin(), /requires --receipt/);
  await put('source.json', { ...receipt, take: 'other' });
  await assert.rejects(pin('--receipt', 'source.json'), /Wrong private/);
  await put('source.json', receipt);
  const data = await pin('--receipt', 'source.json');
  assert.equal(data.masterSha256, receipt.sha256);
  assert.notEqual(data.masterSha256, data.sourceSha256);
  assert.deepEqual(await run('check'), data);
});

test('link sends only the version and project directory, preserves other links', async t => {
  const { run, pin, root, state } = await fixture(t);
  await pin();
  state.work.externalVideoProjectPath = '/other';
  await assert.rejects(run('link'), /Existing Studio link/);
  state.work.externalVideoProjectPath = '';
  assert.equal((await run('link')).linked, true);
  await run('link');
  assert.deepEqual(state.writes, [{ method: 'PATCH', path: '/works/chapter%3Ademo%3A1',
    data: { version: 3, externalVideoProjectPath: root } }]);
});

test('registration binds the reviewed plan, source, take and exact film', async t => {
  const { run, state, reviewed, put } = await fixture(t);
  const review = await reviewed();
  for (const bad of [{ passed: false }, {quality:{}}, {reportSha256:'old'}, { sourceSha256: '' }, { sha256: '' }, { planSha256: '' }]) {
    await put('out/review.json', { ...review, ...bad });
    await assert.rejects(run('register'), /stale encoded/);
  }
  await put('out/review.json', review);
  state.work.approvedTakeId = 'changed';
  await assert.rejects(run('register'), /take mismatch/);
  assert.deepEqual(state.writes, []);
});

test('lost response reconciles once with pending Studio bytes in an immutable edition', async t => {
  const { state, run, reviewed, put } = await fixture(t);
  const { sha256 } = await reviewed();
  state.loss = 'after';
  const result = await run('register');
  assert.equal(result.reviewStatus, 'pending');
  assert.equal(result.sha256, sha256);
  assert.deepEqual(await run('register'), result);
  assert.equal(state.writes.length, 1);
  assert.equal(state.writes[0].method, 'POST');
  assert.equal(state.writes[0].data.role, 'video');
  await put('out/film.mp4', 'changed');
  assert.equal(await readFile(state.artifacts[0].filePath, 'utf8'), 'reviewed edition');
  await assert.rejects(run('register'), /stale encoded/);
});

test('unresolved registration cannot silently post twice', async t => {
  const { state, run, reviewed } = await fixture(t);
  await reviewed();
  state.loss = 'before';
  await assert.rejects(run('register'), /uncertain/);
  await assert.rejects(run('register'), /unresolved/);
  assert.equal(state.writes.length, 1);
});

test('a delivery manifest binds both the private master and the current Studio delivery', async t => {
  const { state, put, run, pin } = await fixture(t);
  const r = { workId: state.work.id, approvedTakeId: state.take.id, sha256: digest('compressed'),
    sourceSha256: state.take.sha256, verifiedAt: new Date().toISOString() };
  delete state.take.sha256;
  await put('manifest.json', { objects: [r] });
  await assert.rejects(pin('--receipt', 'manifest.json'), /stale delivery/);
  state.work.publications = { website: { evidence: { audioDelivery: r } } };
  assert.equal((await pin('--receipt', 'manifest.json')).masterSha256, r.sourceSha256);
  r.sha256 = digest('new delivery');
  await assert.rejects(run('check'), /changed/);
});

test('reviewed plan must be pinned to this specific Studio selection', async t => {
  const { state, run, reviewed, put, get } = await fixture(t);
  await reviewed();
  await put('inputs/studio.json', (await get('inputs/studio.json')) + ' ');
  await assert.rejects(run('register'), /does not bind/);
  assert.deepEqual(state.writes, []);
});
