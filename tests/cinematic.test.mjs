import test from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, readFile, writeFile, symlink, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';
import { createHash } from 'node:crypto';
import { bindAssembly } from '../engine/cinematic/index.mjs';
import '../engine/cinematic/studio.test.mjs';

const cli = fileURLToPath(new URL('../engine/cli.mjs', import.meta.url));
const digest = bytes => createHash('sha256').update(bytes).digest('hex');
function invoke(root, args, expected = null, mode = 'mixed') {
  const result = spawnSync(process.execPath, [cli,...args], {cwd:root, encoding:'utf8',
    env:{...process.env, ARK_MODE:mode}, timeout:20000});
  if (expected) {
    assert.notEqual(result.status, 0);
    assert.match(result.stderr, expected);
  } else assert.equal(result.status, 0, result.stderr);
  return result.stdout;
}

async function fixture(t, lengths = [24,48,36]) {
  const dir = await mkdtemp(join(tmpdir(),'cinematic-'));
  t.after(() => rm(dir,{recursive:true,force:true}));
  const root = join(dir,'film');
  const run = (cmd, ...args) => invoke(root,['cinematic',cmd,...args]);
  const reject = (re, ...args) => invoke(root,['cinematic',...args],re);
  const init = ['create','--mode','cinematic','--title','A song','--id','my-song','--out',root];
  invoke(dir,init,/Code-only/,'code-only');
  invoke(dir,init);
  invoke(dir,init,/EEXIST/);
  const put = (name,obj) => writeFile(join(root,name), typeof obj === 'string' || Buffer.isBuffer(obj) ? obj : JSON.stringify(obj));
  const get = async name => JSON.parse(await readFile(join(root,name)));
  const brief = await get('brief.json');
  const actor = 'Neighbor';
  brief.direction = {look:'Daylight',inspiration:['Test fixture']};
  brief.cast[actor] = {ref:'anchor',description:'Blue tunic'};
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=', 'base64');
  await put('inputs/anchor.png',png);
  await put('inputs/angle.png',png);
  let frames = 0;
  const captions = [];
  for (const [i,length] of lengths.entries()) {
    const start = frames / 24, end = (frames += length) / 24, text = 'Word'+i;
    captions.push({text, lines:[text], words:[{w:text,start:start+.1,end:end-.1}],in:start,out:end});
    brief.shots.push({id:'s'+i, frames:length, cast:[actor], ref:'angle', side:'R', seed:200+i,
      cues:[i], story:'Turn', prompt:'Raise a hand', outcome:'Hand visible', provenance:'Test plate'});
  }
  await put('brief.json',brief);
  await put('inputs/lyrics.txt','[Verse]\n'+captions.map(c=>c.text).join('\n'));
  await put('inputs/lettering.json',captions);
  const bytes = (frames*2000-777)*4;
  const wav = Buffer.alloc(44+bytes);
  wav.write('RIFF'); wav.writeUInt32LE(36+bytes,4); wav.write('WAVEfmt ',8);
  wav.writeUInt32LE(16,16); wav.writeUInt16LE(1,20); wav.writeUInt16LE(2,22);
  wav.writeUInt32LE(48000,24); wav.writeUInt32LE(192000,28);
  wav.writeUInt16LE(4,32); wav.writeUInt16LE(16,34); wav.write('data',36); wav.writeUInt32LE(bytes,40);
  await put('inputs/original.wav',wav);
  for (let i=44;i<wav.length;i+=4) wav.writeUInt32LE(i,i);
  await symlink(fileURLToPath(new URL('../node_modules',import.meta.url)),join(root,'node_modules'),'dir');
  return {root,brief,actor,put,get,run,reject,wav,frames,png};
}

test('mixed performances route only sung words to the exact stem slice', async t => {
  const {root,brief,actor,put,get,run,reject,wav,frames} = await fixture(t);
  brief.shots[1].performance = {mode:'sing',performer:actor};
  brief.shots[2].performance = {mode:'speak',performer:actor,text:'Come inside.'};
  await put('brief.json',brief);
  reject(/voice.wav/,'prepare');
  await put('inputs/voice.wav',wav);
  assert.equal(JSON.parse(run('clock')).frames,frames);
  run('prepare');
  invoke(root,['validate','--project','project.json']);
  invoke(root,['render','--project','project.json','--out','wrong.mp4'],/cinematic render/);
  assert.equal(JSON.parse(run('layout')).shots,3);
  const shots = (await get('shot-plan.json')).shots.slice(0,-2);
  assert.deepEqual(shots.map(s=>s.performance.mode),['silent','sing','speak']);
  assert.deepEqual(shots.map(s=>s.tool),['fasth3-omni','fasth3-audiodrive','fasth3-omni']);
  const [silent,sing,speak] = await Promise.all(shots.map(s=>get(s.graph)));
  assert.match(silent['8'].inputs.prompt,/Mouths closed/);
  assert.match(sing['8'].inputs.prompt,/sung_lyrics: Word1/);
  assert.match(speak['8'].inputs.prompt,/Come inside/);
  for (const g of [silent,speak]) {
    assert.ok(!g['40'] && !g['41'] && !g['16'].inputs.audio);
    assert.deepEqual(g['13'].inputs.latent_image,['8',1]);
  }
  assert.deepEqual(sing['13'].inputs.latent_image,['41',0]);
  const guide = await readFile(join(root,'inputs/s1-sing.wav'));
  assert.deepEqual(guide.subarray(44), wav.subarray(44+24*8000,44+72*8000));
  assert.equal(digest(guide),shots[1].vocalHash);
  assert.equal((await get('project.json')).words.map(x=>x.text).join(' '),'Word0 Word1 Word2');
  run('verify');
  await put('inputs/s1-sing.wav',wav);
  reject(/Unprepared/,'verify');
});

test('arbitrary cut counts and film-wide speaking require no guide or fixed beat length', async t => {
  const {brief,actor,put,get,run,reject,frames} = await fixture(t,[47,102,78,33,67,162,135]);
  brief.performance = {mode:'speak',performer:actor};
  brief.shots[2].performance = {mode:'silent'};
  await put('brief.json',brief);
  run('prepare');
  const plan = await get('shot-plan.json');
  assert.equal(plan.delivery.frames,frames);
  assert.equal((await get('film.json')).scenes.length,7);
  assert.equal(plan.shots[2].performance.mode,'silent');
  assert.equal(plan.shots[5].performance.text,'Word5');
  assert.ok(!plan.source.isolatedSha256);
  for (const [error, key, value] of [[/requires/,'frames',46],[/envelope/,'frames',176],
    [/performer/,'cast',[]],[/outside shot/,'cues',[4]],[/Unsafe/,'id','../other'],[/duplicate/,'id','s1']]) {
    const other = structuredClone(brief);
    other.shots[0][key]=value;
    await put('brief.json',other);
    reject(error,'prepare');
  }
  await put('brief.json',{...brief,kind:'short'});
  reject(/song films only/,'prepare');
  await put('brief.json',brief);
  await put('inputs/lyrics.txt','Different words');
  reject(/canonical lyrics/,'prepare');
});

test('a reviewed take cannot be rebound to another identity or a stale graph', async t => {
  const {brief,put,get,run,reject,png} = await fixture(t,[60]);
  run('prepare');
  const s = (await get('shot-plan.json')).shots[0];
  const clip = 'review fixture';
  await put('clips/s0.mp4',clip);
  await put('out/s0-render.json',{id:s.id,file:'clips/s0.mp4',sha256:digest(clip),graph:s.graphHash});
  reject(/exact native/,'accept-hd','s0','--sha256','wrong','--notes','Example');
  run('accept-hd','s0','--sha256',digest(clip),'--notes','Example observation');
  assert.equal((await get('out/hd/s0.json')).sha256,digest(clip));
  await put('inputs/anchor.png', Buffer.concat([png,Buffer.from('change')]));
  reject(/fresh take/,'prepare');
  brief.shots[0].id='s0b';
  await put('brief.json',brief);
  run('prepare');
  assert.equal((await get('out/hd/s0.json')).graphHash,s.graphHash);
});

test('gauntlet receipt binds both revisions and selected UHD files', () => {
  const plan = {shots:[{id:'a',startFrame:0,frames:24}]};
  const assembly = {sources:[{file:'uhd/a.mp4',shot:'a',startFrame:0,frames:24,sha256:'a'}]};
  const before = {revisionHash:'rev',assets:[{path:'uhd/a.mp4',sha256:'a'}]};
  const after = structuredClone(before);
  assert.deepEqual(bindAssembly(assembly,plan,before,after),{sourceRevision:before,sourceRevisionEnd:after});
  assert.throws(()=>bindAssembly(assembly,plan,before,{...after,revisionHash:'changed'}),/Source changed/);
  assembly.sources[0].sha256='changed';
  assert.throws(()=>bindAssembly(assembly,plan,before,after),/UHD selection/);
});

test('free singing needs no stem, keeps the lyric and permits a synced override', async t => {
  const {brief,actor,put,get,run,reject,wav} = await fixture(t);
  assert.equal(brief.singingSync,'synced');
  brief.performance = {mode:'sing',performer:actor};
  brief.singingSync = 'unsynced';
  brief.shots[2].performance = {mode:'silent'};
  await put('brief.json',brief);
  run('prepare');
  const shot = (await get('shot-plan.json')).shots[0];
  assert.equal(shot.singer,actor);
  assert.equal(shot.tool,'fasth3-omni');
  assert.equal(shot.vocalHash,undefined);
  const graph = await get(shot.graph);
  assert.equal(graph['40'],undefined);
  assert.equal(graph['41'],undefined);
  assert.match(graph['8'].inputs.prompt,/Neighbor visibly sings.*Word0/);
  brief.shots[1].performance = {...brief.performance,sync:'synced'};
  await put('brief.json',brief);
  reject(/voice.wav/,'prepare');
  await put('inputs/voice.wav',wav);
  run('prepare');
  assert.deepEqual((await get('shot-plan.json')).shots.slice(0,3).map(s=>s.tool),
    ['fasth3-omni','fasth3-audiodrive','fasth3-omni']);
  brief.shots[1].performance.sync = 'no';
  await put('brief.json',brief);
  reject(/synced or unsynced/,'prepare');
});

test('direct works before references, prepare refreshes advice without changing the cut', async t => {
  const {brief,run,put,get} = await fixture(t,[120,124,122,118,122,121]);
  for (const s of brief.shots) s.prompt='Locked wide shot in sunlight';
  brief.shots[0].editorial={exit:{cup:'host'},reason:'Ritual'};
  brief.shots[1].editorial={enter:{cup:'guest'}};
  await put('brief.json',brief);
  run('direct');
  const d=await get('out/direction.json');
  const codes=d.notes.map(n=>n.code);
  for (const code of ['pace','scale','camera','light','outcome','continuity','peak']) assert.ok(codes.includes(code));
  assert.equal(d.notes.find(n=>n.code==='pace').endFrame,d.frames);
  assert.deepEqual(d.notes.find(n=>n.code==='pace').reasons,['Ritual']);
  assert.ok(d.shots.every(s=>Number.isFinite(s.mixDbFS)));
  brief.shots[2].editorial={hero:true,scale:'detail'};
  await put('brief.json',brief);
  run('prepare');
  assert.equal((await get('out/direction.json')).shots[2].scale,'detail');
  assert.deepEqual(await get('brief.json'),brief);
  run('verify');
});

test('review real footage and alternatives, preserve approvals and reject changed bytes', async t => {
  const cv=spawnSync(process.env.ARK_PYTHON || 'python3',['-c','import cv2, numpy']);
  if (cv.status) return t.skip('OpenCV unavailable');
  const {root,brief,run,get,put,reject}=await fixture(t,[175,175,175]);
  brief.shots[0].editorial={focus:[[0,.15],[174,.83]]};
  await put('brief.json',brief);
  run('prepare');
  const plan=await get('shot-plan.json');
  const media=async name=>readFile(new URL('../projects/psalm23-present-day/assets/video/'+name+'.mp4',import.meta.url));
  const a=await media('jesus-with-people'), b=await media('jesus-with-people-v2');
  for (const [id,bytes] of [['s0',a],['s1',a],['s2',a],['alt',b]]) {
    const s=plan.shots.find(s=>s.id===id) || plan.shots[1];
    if(id==='alt') await put('graphs/alt.json',await readFile(join(root,s.graph)));
    await put('clips/'+id+'.mp4',bytes);
    await put('out/'+id+'-render.json',{id,file:'clips/'+id+'.mp4',sha256:digest(bytes),graph:s.graphHash});
  }
  await put('inputs/takes.json',{s1:{alt:{sha256:digest(b),rating:4,reject:true}}});
  run('takes');
  assert.equal((await get('out/takes.json')).recommendations[1].suggested,'s1');
  await put('inputs/takes.json',{s1:{alt:{sha256:digest(b),rating:4}}});
  run('takes');
  const report=await get('out/takes.json');
  assert.equal(report.recommendations[1].suggested,'alt');
  assert.ok(report.notes.some(n=>n.code==='similar'));
  assert.equal((await get('out/visual-index.json')).items.length,0);
  run('accept-hd','s0','--sha256',digest(a),'--notes','Synthetic test receipt');
  assert.deepEqual(JSON.parse(run('recall','--query','Neighbor')).map(r=>r.shot),['s0']);
  assert.equal(JSON.parse(run('recall','--image','inputs/anchor.png'))[0].sha256,digest(a));
  run('portrait');
  const portrait=await get('out/portrait.json');
  const shot=portrait.shots[0];
  assert.equal(shot.source,'focus');
  assert.ok(shot.offsets[174]>shot.offsets[0]);
  assert.equal(portrait.captions[1].startFrame,175);
  assert.ok(shot.offsets.every(x=>x%2===0 && x>=0 && x+shot.cropWidth<=960));
  assert.deepEqual(await get('brief.json'),brief);
  run('portrait','--first','s1','--last','s2');
  const {argv,firstFrame,endFrame}= (await get('out/portrait.json')).export;
  assert.deepEqual([firstFrame,endFrame],[175,525]);
  assert.match(await readFile(join(root,'out/portrait.srt'),'utf8'),/^1\n00:00:00,000 --> .*\nWord1/);
  const probe=spawnSync(argv[0],['-v','error',...argv.slice(1,argv.indexOf('-r')),
    '-frames:v','2','-f','null','-'],{cwd:root,encoding:'utf8',timeout:10000});
  assert.equal(probe.status,0,probe.stderr);
  const other=await get('out/visual-index.json');
  other.items[0].project='other-film';
  await put('inputs/other.json',other);
  run('takes','--library','inputs/other.json');
  assert.ok((await get('out/takes.json')).notes.some(n=>n.code==='library-match'));
  await put('clips/s0.mp4',b);
  run('takes');
  assert.equal((await get('out/visual-index.json')).items.length,0);
  assert.ok((await get('out/takes.json')).excluded.some(x=>x.take==='s0'));
  reject(/Missing or excluded/,'portrait');
});
