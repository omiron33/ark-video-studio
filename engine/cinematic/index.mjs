import { cp, mkdir, readFile, writeFile, access } from 'node:fs/promises';
import { spawn } from 'node:child_process';
import { parseArgs } from 'node:util';
import { homedir } from 'node:os';
import { resolve, join } from 'node:path';
import { atomicJson, fileHash } from '../project.mjs';

const help = `Ark cinematic · full song films
  cinematic init --out new-song-dir --id song-id --title "Song"
  cinematic <clock|prepare|verify|layout|check|status> --dir song-dir
  cinematic direct --dir song-dir     (advisory before generation, no references needed)
  cinematic takes --dir song-dir [--library other/out/visual-index.json ...]
  cinematic recall --dir song-dir [--image frame.png] [--query words] [--library index.json ...]
  cinematic portrait --dir song-dir [--first ID --last ID]   (9:16 clean-take filters and caption timing)
  cinematic generate|upscale --dir song-dir [take IDs...] [--dry-run]
  cinematic accept-hd --dir song-dir ID --sha256 HASH --notes "Decoded observations"
  cinematic render|review|seal --dir song-dir
From the song directory use node studio.mjs pin|check|link|register.
See docs/CINEMATIC.md for directing silent, sung and conversational scenes.`;

async function init(args) {
  const { values: v } = parseArgs({args, options: Object.fromEntries(
    ['out','title','id','mode'].map(k => [k, {type:'string'}]))});
  if (!v.out || !v.title?.trim() || !/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(v.id ?? '') ||
      (v.mode && v.mode !== 'cinematic')) throw Error(help);
  const root = resolve(v.out);
  await mkdir(root); // Never overwrite a directed cut, even if it looks unfinished.
  for (const d of ['inputs','out','graphs','clips','uhd']) await mkdir(join(root,d));
  for (const f of ['plan.py','cinema.py','direction.py','editorial.py','vision.py','studio.mjs','STUDIO.md','h3.json','runner','compositor','LICENSE']) {
    await cp(new URL(f, import.meta.url), join(root,f), {
      recursive: true, filter: src => !/(?:__pycache__|\/test_[^/]+\.py$|\.pyc$)/.test(src)
    });
  }
  await cp(new URL('../../docs/CINEMATIC.md', import.meta.url), join(root,'CINEMATIC.md'));
  const write = async (file, text) => {
    const path = join(root,file);
    await mkdir(resolve(path,'..'),{recursive:true});
    await writeFile(path,text);
  };
  const base = {title:v.title, kind:'song-film', mode:'cinematic'};
  await atomicJson(join(root,'film.json'), {...base, scenes:[]});
  await atomicJson(join(root,'brief.json'), {...base, project:v.id, public_product:false,
    direction:{look:'',inspiration:[]}, singingSync:'synced', performance:{mode:'silent'}, cast:{}, shots:[]});
  await atomicJson(join(root,'package.json'), {name:v.id.toLowerCase(), private:true, type:'module',
    engines:{node:'>=22'}, dependencies:{'@napi-rs/canvas':'1.0.9'},
    scripts:{prepareFilm:'python3 -B cinema.py prepare',render:'python3 -B cinema.py render'}});
  await write('.gitignore', 'inputs/\nout/\nuhd/\nclips/\ngraphs/\nvsr/\nnode_modules/\n__pycache__/\n*.mp4\n*.wav\n*.env\n.review-cache/\n.dashboard/\nproject.json\nshot-plan.json\nfilm.json\nbrief.json\n');
  await write('README.md', `# ${v.title}

Built with the Ark engine: https://github.com/omiron33/ark-video-studio

This standalone cinematic project uses Python 3.11+, Node 22+, FFmpeg and FFprobe.
Keep private inputs, directed cut, receipts and media outside Git. Restore them from the film archive.
Run \`npm install\`, then \`python3 cinema.py verify\` and \`npm run render\` from selected takes.
See [the film guide](CINEMATIC.md) and [Studio intake](STUDIO.md).
`);
  await write('CONTRIBUTING.md', '# Contributing\n\nPull requests are welcome. Every PR needs review by @omiron33. Keep private media out of commits.\n');
  await write('.github/CODEOWNERS','* @omiron33\n');
  await write('.github/pull_request_template.md','## Change and verification\n\nDescribe the change and the checks performed. Request @omiron33 for review.\n');
  for (const [key, title, body] of [['bug_report','Bug report','Reproduction and expected result'],['feature_request','Feature request','Desired behavior and reason']]) {
    await write('.github/ISSUE_TEMPLATE/'+key+'.md', `---\nname: ${title}\nabout: ${body}\n---\n\n## ${body}\n`);
  }
  console.log(`Initialized ${root}. Pin the song, then direct brief.json. No jobs submitted.`);
}

const read = async f => JSON.parse(await readFile(f,'utf8'));
async function execute(root, argv) {
  const env = {...process.env};
  const config = join(homedir(), '.config','ark','cinematic.json');
  try {
    const settings = await read(config);
    for (const k of ['ARK_GPU_API','ARK_COMFY_URL','ARK_GPU_SSH','ARK_GPU_PYTHON','ARK_TOOLBOX']) {
      if (settings[k]) env[k] ??= settings[k];
    }
  } catch (err) { if (err.code !== 'ENOENT') throw err; }
  await new Promise((ok, fail) => {
    const proc = spawn(env.ARK_PYTHON || 'python3', ['-B','cinema.py',...argv], {cwd:root,stdio:'inherit',env});
    proc.once('error',fail);
    proc.once('close',(code,signal) => code === 0 ? ok() : fail(Error(`Cinematic ${argv[0]} stopped (${signal ?? code})`)));
  });
}

export function bindAssembly(assembly, plan, sourceRevision, sourceRevisionEnd) {
  if (sourceRevision.revisionHash !== sourceRevisionEnd.revisionHash)
    throw Error('Source changed during the render or standalone import');
  const hashes = new Map(sourceRevisionEnd.assets.map(a => [a.path, a.sha256]));
  const shots = plan.shots.filter(s => s.startFrame !== undefined);
  if (shots.length !== assembly.sources.length || shots.some((shot, i) => {
    const input = assembly.sources[i];
    return input.shot !== shot.id || input.file !== 'uhd/'+shot.id+'.mp4' ||
      input.startFrame !== shot.startFrame || input.frames !== shot.frames ||
      !input.sha256 || hashes.get(input.file) !== input.sha256;
  })) throw Error('Current UHD selection differs from the assembled film');
  return {sourceRevision, sourceRevisionEnd};
}

async function review(root, stage, sourceRevision) {
  const { computeRevision, reviewVideo, checkReview } = await import('../gauntlet.mjs');
  const { reviewAudio } = await import('../audio-review.mjs');
  const { reviewRenderedArtifact } = await import('../studio-critic.mjs');
  const projectPath = join(root,'project.json'), videoPath = join(root,'out/film.mp4');
  const outDir = join(root,'out/gauntlet'), reportPath = join(outDir,'review.json');
  const assembly = await read(join(root,'out/assembly.json'));
  const sha256 = await fileHash(videoPath), planSha256 = await fileHash(join(root,'shot-plan.json'));
  const sourceSha256 = await fileHash(join(root,'inputs/original.wav'));
  if (sha256 !== assembly.sha256 || assembly.audio?.sourceOnly !== true ||
      sourceSha256 !== assembly.audio.sha256 || assembly.code?.['shot-plan.json'] !== planSha256)
    throw Error('Assembly evidence does not match the current plan, recording and film');
  for (const [src, hash] of Object.entries(assembly.code)) {
    if (await fileHash(join(root,src)) !== hash) throw Error('Changed assembly dependency: '+src);
  }
  const binding = bindAssembly(assembly, await read(join(root,'shot-plan.json')),
    sourceRevision, await computeRevision(projectPath));
  if (stage === 'seal') {
    const result = await checkReview({projectPath,videoPath,reportPath});
    if (!result.passed || !result.quality.machineAudioVerified || !result.quality.independentVisualReviewed)
      throw Error(`Cinematic review incomplete (${result.status}): ${result.reasons.join(', ')}. Require measured audio and independent visual review.`);
    await atomicJson(join(root,'out/review.json'), {sha256,planSha256,sourceSha256,passed:true,
      reportSha256:await fileHash(reportPath), quality:result.quality, publicationApproved:false});
    console.log('Verified independent visual and machine audio reviews. Ready for pending Studio registration.');
    return;
  }
  const receipt = {projectPath, output:videoPath, sha256, ...binding,
    bindingScope: stage === 'render' ? 'render' : 'verified-standalone-import', audioSha256:sourceSha256,
    sourceStart:0, duration:assembly.frames/assembly.fps, frames:assembly.frames, fps:assembly.fps,
    width:assembly.width,height:assembly.height};
  await atomicJson(videoPath+'.render.json', receipt);
  const critic = await reviewRenderedArtifact(receipt);
  console.log('Studio Critic (advisory):',critic.status,critic.reviewUrl || critic.error || '');
  const audio = await reviewAudio({projectPath, videoPath, outDir:join(root,'out/audio-review'), repair:false});
  await reviewVideo({projectPath,videoPath,outDir,audioReviewPath:audio.reportPath});
  console.log('Encoded evidence:',reportPath,'Audio:',audio.status,'Independent visual review required.');
  if (audio.status !== 'passed') throw Error('Measured audio checks failed. Inspect the evidence before resequencing.');
}

export async function cinematic(argv) {
  const stage = argv.shift();
  if (!stage || ['help','--help'].includes(stage) || argv.includes('--help')) return console.log(help);
  if (process.env.ARK_MODE === 'code-only' || (!process.env.ARK_MODE &&
      (process.env.ARK_AGENT === 'claude' || process.env.CLAUDECODE === '1' || process.env.CLAUDE_CODE_ENTRYPOINT)))
    throw Error('Cinematic requires mixed mode. Code-only mode remains active.');
  if (stage === 'init') return init(argv);
  const at = argv.indexOf('--dir');
  if (at !== -1 && !argv[at+1]) throw Error(help);
  const root = resolve(at === -1 ? '.' : argv.splice(at,2)[1]);
  await access(join(root,'cinema.py'));
  if (!['clock','direct','takes','recall','portrait','prepare','verify','layout','check','generate','upscale','status','accept-hd','render','review','seal'].includes(stage))
    throw Error(help);
  if (!['render','review','seal'].includes(stage)) return execute(root,[stage,...argv]);
  if (argv.length) throw Error(help);
  const { computeRevision } = await import('../gauntlet.mjs');
  const before = await computeRevision(join(root,'project.json'));
  await execute(root,[stage === 'render' ? 'render' : 'check']);
  await review(root,stage,before);
}
