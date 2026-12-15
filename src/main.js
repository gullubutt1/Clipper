// Reel Studio — desktop shell.
// On first launch it installs its own Python engine (uv -> Python 3.11 -> packages
// -> FFmpeg -> speech model), so users never open a terminal.

const { app, BrowserWindow, ipcMain, dialog, shell, net, clipboard, powerSaveBlocker } = require('electron');
const path = require('path');
const fs = require('fs');
const { spawn } = require('child_process');
const mixamo = require('./mixamo');

const ENGINE_VERSION = 3; // bump when the package list changes, to re-run setup
const PYTHON_VERSION = '3.11';
const PACKAGES = ['yt-dlp', 'faster-whisper', 'static-ffmpeg', 'fastembed', 'kokoro-onnx'];

let win = null;

// ------------------------------------------------------------------ paths

const root = () => path.join(app.getPath('userData'), 'engine');
const P = {
  uvDir: () => path.join(root(), 'uv'),
  pythonDir: () => path.join(root(), 'python'),
  venv: () => path.join(root(), 'venv'),
  cache: () => path.join(root(), 'cache'),
  models: () => path.join(root(), 'models'),
  work: () => path.join(root(), 'work'),
  stamp: () => path.join(root(), 'ready.json'),
  log: () => path.join(root(), 'setup-log.txt'),
  settings: () => path.join(app.getPath('userData'), 'settings.json'),
  venvPython: () =>
    process.platform === 'win32'
      ? path.join(root(), 'venv', 'Scripts', 'python.exe')
      : path.join(root(), 'venv', 'bin', 'python'),
  engineScript: () =>
    app.isPackaged
      ? path.join(process.resourcesPath, 'engine', 'engine.py')
      : path.join(__dirname, '..', 'engine', 'engine.py'),
  storyScript: () => path.join(path.dirname(P.engineScript()), 'story.py'),
  physicsScript: () => path.join(path.dirname(P.engineScript()), 'physics.py'),
  physicsHistory: () => path.join(app.getPath('userData'), 'physics', 'history.json'),
  stories: () => path.join(app.getPath('userData'), 'stories'),
  history: () => path.join(app.getPath('userData'), 'stories', 'history.json'),
};

// ------------------------------------------------------------------ settings

function defaultSettings() {
  return {
    outDir: path.join(app.getPath('videos'), 'Reel Studio'),
    captions: true,
    model: 'small',
    language: 'auto',
    wordsPerLine: 3,
    uppercase: true,
    highlight: '#FFE14D',
    font: 'Arial Black',
    cookiesBrowser: 'none',
    longVideos: 'clips',
    clipsPerVideo: 10,
    clipLength: 'medium',
    picker: 'auto',
    // 3D Stories
    assetsDir: path.join(app.getPath('documents'), 'Reel Studio Assets'),
    blenderPath: '',
    storyNiche: '',
    storyVoice: 'am_michael',
    storySpeed: 1.05,
    storyQuality: 'final',
    storyMusic: true,
    storyTextures: true,
    storyFog: true,
    storyGlow: true,
    storyMotionBlur: true,
    storyHandheld: false,
    storyGrade: true,
    storySfx: true,
    storyReveal: true,
    storyLabels: true,
    storyCameraMotion: 'normal',
    storyCharVoices: true,
    storySmartCaptions: true,
    storyTransitions: true,
    storyProgress: true,
    storyLoop: true,
    storyGenMusic: 'auto',
    storyNameTags: false,
    physicsQuality: 'final',
    physicsText: 'start',
    physicsCounter: true,
    physicsMusic: 'auto',
    physicsMusicVolume: 0.28,
    physicsLoop: true,
    physicsProgress: false,
    physicsMaxSeconds: 55,
  };
}

function loadSettings() {
  try {
    return { ...defaultSettings(), ...JSON.parse(fs.readFileSync(P.settings(), 'utf8')) };
  } catch {
    return defaultSettings();
  }
}

function saveSettings(s) {
  const merged = { ...loadSettings(), ...s };
  fs.mkdirSync(path.dirname(P.settings()), { recursive: true });
  fs.writeFileSync(P.settings(), JSON.stringify(merged, null, 2));
  return merged;
}

function engineReady() {
  try {
    const s = JSON.parse(fs.readFileSync(P.stamp(), 'utf8'));
    return s.version === ENGINE_VERSION && fs.existsSync(P.venvPython());
  } catch {
    return false;
  }
}

// ------------------------------------------------------------------ helpers

function send(channel, payload) {
  if (win && !win.isDestroyed()) win.webContents.send(channel, payload);
}

function appendLog(line) {
  try {
    fs.appendFileSync(P.log(), line + '\n');
  } catch {}
}

function engineEnv() {
  return {
    ...process.env,
    UV_PYTHON_INSTALL_DIR: P.pythonDir(),
    UV_CACHE_DIR: P.cache(),
    HF_HOME: P.models(),
    PYTHONUNBUFFERED: '1',
    PYTHONIOENCODING: 'utf-8',
  };
}

// Run a program, stream its output lines, reject with the last lines on failure.
function run(cmd, args, { onLine, cwd } = {}) {
  return new Promise((resolve, reject) => {
    const tail = [];
    const child = spawn(cmd, args, { cwd, env: engineEnv(), windowsHide: true });
    const handle = (buf) => {
      for (const raw of buf.toString().split(/\r?\n|\r/)) {
        const line = raw.trim();
        if (!line) continue;
        tail.push(line);
        if (tail.length > 30) tail.shift();
        appendLog(line);
        onLine && onLine(line);
      }
    };
    child.stdout.on('data', handle);
    child.stderr.on('data', handle);
    child.on('error', reject);
    child.on('close', (code) =>
      code === 0 ? resolve() : reject(new Error(`${path.basename(cmd)} failed:\n${tail.join('\n')}`))
    );
  });
}

async function download(url, dest, onProgress) {
  const res = await net.fetch(url); // follows redirects, respects system proxy
  if (!res.ok) throw new Error(`Download failed (${res.status}): ${url}`);
  const total = Number(res.headers.get('content-length')) || 0;
  const out = fs.createWriteStream(dest);
  const reader = res.body.getReader();
  let done = 0;
  for (;;) {
    const { value, done: finished } = await reader.read();
    if (finished) break;
    done += value.length;
    if (!out.write(Buffer.from(value))) await new Promise((r) => out.once('drain', r));
    if (total) onProgress((done / total) * 100);
  }
  await new Promise((r, j) => out.end((e) => (e ? j(e) : r())));
}

function uvAssetName() {
  const arm = process.arch === 'arm64';
  if (process.platform === 'win32')
    return arm ? 'uv-aarch64-pc-windows-msvc.zip' : 'uv-x86_64-pc-windows-msvc.zip';
  if (process.platform === 'darwin')
    return arm ? 'uv-aarch64-apple-darwin.tar.gz' : 'uv-x86_64-apple-darwin.tar.gz';
  return arm ? 'uv-aarch64-unknown-linux-gnu.tar.gz' : 'uv-x86_64-unknown-linux-gnu.tar.gz';
}

function findFile(dir, name) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      const hit = findFile(full, name);
      if (hit) return hit;
    } else if (entry.name === name) return full;
  }
  return null;
}

// ------------------------------------------------------------------ setup

let setupRunning = false;

async function runSetup() {
  if (setupRunning) return { ok: false, error: 'Setup is already running.' };
  setupRunning = true;
  fs.mkdirSync(root(), { recursive: true });
  fs.writeFileSync(P.log(), `Reel Studio setup — ${new Date().toISOString()}\n`);
  const step = (id, status, extra = {}) => send('setup:progress', { id, status, ...extra });
  let current = 'uv';

  try {
    // 1. uv (Python package manager)
    step('uv', 'active', { message: 'Downloading uv' });
    const uvName = process.platform === 'win32' ? 'uv.exe' : 'uv';
    let uv = fs.existsSync(P.uvDir()) ? findFile(P.uvDir(), uvName) : null;
    if (!uv) {
      fs.mkdirSync(P.uvDir(), { recursive: true });
      const asset = uvAssetName();
      const archive = path.join(P.uvDir(), asset);
      await download(`https://github.com/astral-sh/uv/releases/latest/download/${asset}`, archive, (pct) =>
        step('uv', 'active', { pct, message: 'Downloading uv' })
      );
      // Windows 10+ ships tar.exe, which also opens .zip files.
      await run('tar', ['-xf', archive, '-C', P.uvDir()]);
      uv = findFile(P.uvDir(), uvName);
      if (!uv) throw new Error('uv was downloaded but could not be unpacked.');
      if (process.platform !== 'win32') fs.chmodSync(uv, 0o755);
    }
    step('uv', 'done');

    // 2. Python
    current = 'python';
    step('python', 'active', { message: `Installing Python ${PYTHON_VERSION}` });
    await run(uv, ['python', 'install', PYTHON_VERSION], { onLine: (l) => step('python', 'active', { log: l }) });
    fs.rmSync(P.venv(), { recursive: true, force: true });
    await run(uv, ['venv', P.venv(), '--python', PYTHON_VERSION]);
    step('python', 'done');

    // 3. Packages
    current = 'packages';
    step('packages', 'active', { message: 'Installing engine packages (this is the big one)' });
    await run(uv, ['pip', 'install', '--python', P.venvPython(), ...PACKAGES], {
      onLine: (l) => step('packages', 'active', { log: l }),
    });
    step('packages', 'done');

    // 4 + 5. FFmpeg and speech model (done by the engine itself)
    current = 'ffmpeg';
    step('ffmpeg', 'active', { message: 'Downloading FFmpeg' });
    await runEngine(['selfcheck', '--model', loadSettings().model, '--models-dir', P.models()], {
      onProgress: (m) => {
        if (m.step === 'model' && current !== 'model') {
          step('ffmpeg', 'done');
          current = 'model';
        }
        step(current, m.pct === 100 ? 'done' : 'active', { message: m.message });
      },
      onLog: (l) => step(current, 'active', { log: l }),
    });
    step('model', 'done');

    fs.writeFileSync(P.stamp(), JSON.stringify({ version: ENGINE_VERSION, at: new Date().toISOString() }));
    return { ok: true };
  } catch (err) {
    appendLog('ERROR: ' + err.message);
    step(current, 'error', { message: err.message });
    return { ok: false, error: err.message };
  } finally {
    setupRunning = false;
  }
}

// ------------------------------------------------------------------ engine

let currentChild = null;

function runEngine(args, { onProgress, onLog, script, track = true } = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(P.venvPython(), [script || P.engineScript(), ...args], { env: engineEnv(), windowsHide: true });
    if (track) currentChild = child;
    let result = null;
    let error = null;
    let retry = false;
    let stdoutBuf = '';
    const tail = [];

    child.stdout.on('data', (buf) => {
      stdoutBuf += buf.toString();
      const lines = stdoutBuf.split(/\r?\n/);
      stdoutBuf = lines.pop();
      for (const line of lines) {
        let msg = null;
        try {
          msg = line.startsWith('{') ? JSON.parse(line) : null;
        } catch {}
        if (!msg) {
          onLog && onLog(line);
          continue;
        }
        if (msg.type === 'progress') onProgress && onProgress(msg);
        else if (msg.type === 'done') result = msg;
        else if (msg.type === 'error') {
          error = msg.message;
          retry = !!msg.retry;
        }
      }
    });
    child.stderr.on('data', (buf) => {
      for (const raw of buf.toString().split(/\r?\n|\r/)) {
        const line = raw.trim();
        if (!line) continue;
        tail.push(line);
        if (tail.length > 20) tail.shift();
        appendLog(line);
        onLog && onLog(line);
      }
    });
    child.on('error', reject);
    child.on('close', (code) => {
      if (track) currentChild = null;
      if (result && code === 0) resolve(result);
      else {
        const err = new Error(error || (code === null ? 'Stopped.' : tail.join('\n') || `Engine exited (${code})`));
        err.retry = retry;
        reject(err);
      }
    });
  });
}

// ------------------------------------------------------------------ job queue

const jobs = [];
let queueRunning = false;
let nextId = 1;

function updateJob(job, patch) {
  Object.assign(job, patch);
  send('job:update', { ...job });
}

let awakeId = null;   // keeps the computer from sleeping while videos render (overnight batches)

async function runQueue() {
  if (queueRunning) return;
  queueRunning = true;
  try {
    if (awakeId === null) awakeId = powerSaveBlocker.start('prevent-app-suspension');
  } catch {}
  try {
    for (;;) {
      const job = jobs.find((j) => j.status === 'queued');
      if (!job) break;
      const settings = loadSettings();
      fs.mkdirSync(settings.outDir, { recursive: true });
      if (job.kind === 'story') {
        await runStoryJob(job, settings);
        continue;
      }
      if (job.kind === 'physics') {
        await runPhysicsJob(job, settings);
        continue;
      }
      const rendering = job.phase === 'render';
      if (!job.workDir) job.workDir = path.join(P.work(), `job-${job.id}-${Date.now()}`);
      updateJob(job, {
        status: 'working', step: rendering ? 'render' : 'download', pct: null,
        message: rendering ? 'Preparing clips' : 'Starting', error: null,
      });
      const common = [
        '--out-dir', settings.outDir,
        '--work-dir', job.workDir,
        '--models-dir', P.models(),
        '--settings', JSON.stringify(settings),
      ];
      const args = rendering
        ? ['render', ...common, '--reply-file', job.replyFile || '']
        : ['process', '--url', job.url, ...common];
      try {
        const res = await runEngine(args, {
          onProgress: (m) => updateJob(job, { step: m.step, pct: m.pct, message: m.message }),
        });
        if (res.review) {
          updateJob(job, {
            status: 'review', title: res.title, prompt: res.prompt, autoCount: res.autoCount,
            message: 'Ready for Claude to check',
          });
        } else {
          updateJob(job, {
            status: 'done', file: res.file, folder: res.folder, count: res.count || 1,
            title: res.title, message: 'Saved', prompt: null,
          });
        }
      } catch (err) {
        if (err.retry) {
          updateJob(job, { status: 'review', phase: null, error: err.message, message: 'Ready for Claude to check' });
        } else {
          updateJob(job, { status: job.status === 'stopped' ? 'stopped' : 'error', message: err.message });
        }
      }
    }
  } finally {
    queueRunning = false;
    try {
      if (awakeId !== null) powerSaveBlocker.stop(awakeId);
    } catch {}
    awakeId = null;
  }
}

// ------------------------------------------------------------------ IPC

ipcMain.handle('state:get', () => ({
  ready: engineReady(),
  settings: loadSettings(),
  version: app.getVersion(),
  jobs,
}));
ipcMain.handle('setup:run', () => runSetup());
ipcMain.handle('setup:log', () => shell.openPath(P.log()));
ipcMain.handle('settings:save', (_e, s) => saveSettings(s));

ipcMain.handle('folder:choose', async () => {
  const r = await dialog.showOpenDialog(win, {
    title: 'Where should finished reels be saved?',
    defaultPath: loadSettings().outDir,
    properties: ['openDirectory', 'createDirectory'],
  });
  if (r.canceled || !r.filePaths[0]) return loadSettings();
  return saveSettings({ outDir: r.filePaths[0] });
});
ipcMain.handle('folder:open', () => {
  const dir = loadSettings().outDir;
  fs.mkdirSync(dir, { recursive: true });
  return shell.openPath(dir);
});
ipcMain.handle('file:show', (_e, file) => shell.showItemInFolder(file));
ipcMain.handle('path:open', (_e, p) => shell.openPath(p));

ipcMain.handle('jobs:add', (_e, urls) => {
  const clean = [...new Set(urls.map((u) => u.trim()).filter((u) => /^https?:\/\//i.test(u)))];
  for (const url of clean) {
    const job = { id: nextId++, url, status: 'queued', message: 'Waiting' };
    jobs.push(job);
    send('job:update', { ...job });
  }
  runQueue();
  return clean.length;
});
ipcMain.handle('jobs:review', (_e, id, reply) => {
  const job = jobs.find((j) => j.id === id);
  if (!job || job.status !== 'review') return false;
  job.replyFile = '';
  if (reply && reply.trim()) {
    job.replyFile = path.join(job.workDir, 'claude-reply.txt');
    fs.writeFileSync(job.replyFile, reply, 'utf8');
  }
  updateJob(job, { status: 'queued', phase: 'render', message: 'Waiting', error: null });
  runQueue();
  return true;
});
ipcMain.handle('clipboard:write', (_e, text) => clipboard.writeText(text));
ipcMain.handle('claude:open', () => shell.openExternal('https://claude.ai/new'));

ipcMain.handle('jobs:stop', () => {
  for (const j of jobs) if (j.status === 'queued') updateJob(j, { status: 'stopped', message: 'Stopped' });
  const working = jobs.find((j) => j.status === 'working');
  if (working) updateJob(working, { status: 'stopped', message: 'Stopped' });
  if (currentChild) killTree(currentChild);
});
ipcMain.handle('jobs:clear', () => {
  for (let i = jobs.length - 1; i >= 0; i--) if (!['working', 'queued', 'review'].includes(jobs[i].status)) jobs.splice(i, 1);
  return jobs;
});

// ------------------------------------------------------------------ 3D stories

// Blender runs as a child of the Python engine, so Stop has to end the whole process tree.
function killTree(child) {
  try {
    if (process.platform === 'win32') spawn('taskkill', ['/pid', String(child.pid), '/T', '/F'], { windowsHide: true });
    else child.kill();
  } catch {}
}

function versionKey(name) {
  return (name.match(/\d+/g) || []).map(Number).reduce((acc, n) => acc * 1000 + n, 0);
}

function detectBlender() {
  const saved = loadSettings().blenderPath;
  if (saved && fs.existsSync(saved)) return saved;
  const found = [];
  if (process.platform === 'win32') {
    const roots = [process.env.ProgramFiles, process.env['ProgramFiles(x86)'], 'C:\\Program Files'].filter(Boolean);
    for (const r of roots) {
      const base = path.join(r, 'Blender Foundation');
      if (!fs.existsSync(base)) continue;
      for (const d of fs.readdirSync(base)) {
        const exe = path.join(base, d, 'blender.exe');
        if (fs.existsSync(exe)) found.push({ exe, v: versionKey(d) });
      }
    }
    const steam = 'C:\\Program Files (x86)\\Steam\\steamapps\\common\\Blender\\blender.exe';
    if (fs.existsSync(steam)) found.push({ exe: steam, v: 0 });
  } else if (process.platform === 'darwin') {
    for (const d of ['/Applications', path.join(app.getPath('home'), 'Applications')]) {
      if (!fs.existsSync(d)) continue;
      for (const a of fs.readdirSync(d).filter((n) => /^Blender.*\.app$/i.test(n))) {
        const exe = path.join(d, a, 'Contents', 'MacOS', 'Blender');
        if (fs.existsSync(exe)) found.push({ exe, v: versionKey(a) });
      }
    }
  } else {
    for (const d of (process.env.PATH || '').split(':').concat(['/snap/bin', '/usr/bin', '/usr/local/bin'])) {
      const exe = path.join(d, 'blender');
      if (fs.existsSync(exe)) found.push({ exe, v: 0 });
    }
  }
  found.sort((a, b) => b.v - a.v);
  return found.length ? found[0].exe : '';
}

function storyFile(name) {
  fs.mkdirSync(P.stories(), { recursive: true });
  return path.join(P.stories(), name);
}

// Quick engine calls for the 3D Stories panel (they don't touch the queue).
async function storyCall(args) {
  try {
    const res = await runEngine(args, { script: P.storyScript(), track: false });
    return { ok: true, ...res };
  } catch (err) {
    return { ok: false, error: err.message, retry: !!err.retry };
  }
}

function imageData(file) {
  try {
    return 'data:image/png;base64,' + fs.readFileSync(file).toString('base64');
  } catch {
    return null;
  }
}

async function runStoryJob(job, settings) {
  const blender = detectBlender();
  if (!job.workDir || job.mode !== 'preview') job.workDir = path.join(P.work(), `story-${job.id}-${Date.now()}`);
  updateJob(job, {
    status: 'working', step: ['preview', 'render-project'].includes(job.mode) ? 'blender' : 'voice', pct: null,
    message: 'Starting', error: null,
  });
  const args = job.mode === 'render-project'
    ? [
        'render-project',
        '--project-dir', job.projectDir,
        '--models-dir', P.models(),
        '--assets-dir', settings.assetsDir || '',
        '--blender', blender,
        '--settings', JSON.stringify(settings),
      ]
    : [
        'make',
        '--script-file', job.scriptFile,
        '--work-dir', job.workDir,
        '--out-dir', settings.outDir,
        '--models-dir', P.models(),
        '--assets-dir', settings.assetsDir || '',
        '--blender', blender,
        '--settings', JSON.stringify(settings),
        '--mode', job.mode,
      ];
  try {
    const res = await runEngine(args, {
      script: P.storyScript(),
      onProgress: (m) => updateJob(job, { step: m.step === 'model' ? 'voice' : m.step, pct: m.pct, message: m.message }),
    });
    if (res.project) {
      updateJob(job, {
        status: 'done', blend: res.blend, projectDir: res.projectDir, folder: res.folder, title: res.title,
        message: 'Blender project saved. Open it, change anything you like, save, close Blender, then press Render final video.',
      });
    } else if (res.preview) {
      updateJob(job, {
        status: 'done', message: `Preview ready: ${res.stills.length} shots, about ${res.seconds} s`,
        stills: res.stills.map(imageData).filter(Boolean), title: (res.title || job.title) + ' (preview)',
      });
    } else {
      updateJob(job, {
        status: 'done', file: res.file, folder: res.folder, count: 1, title: res.title, message: 'Saved',
      });
    }
  } catch (err) {
    updateJob(job, { status: job.status === 'stopped' ? 'stopped' : 'error', message: err.message });
  }
}

// ------------------------------------------------------------------ satisfying physics

async function physicsCall(args) {
  try {
    return { ok: true, ...(await runEngine(args, { script: P.physicsScript(), track: false })) };
  } catch (err) {
    return { ok: false, error: err.message };
  }
}

async function runPhysicsJob(job, settings) {
  const blender = detectBlender();
  job.workDir = path.join(P.work(), `physics-${job.id}-${Date.now()}`);
  updateJob(job, { status: 'working', step: 'blender', pct: null, message: 'Starting', error: null });
  const args = [
    'make', '--idea-file', job.ideaFile, '--work-dir', job.workDir, '--out-dir', settings.outDir,
    '--assets-dir', settings.assetsDir || '', '--blender', blender, '--settings', JSON.stringify(settings),
    '--mode', job.mode,
  ];
  try {
    const res = await runEngine(args, {
      script: P.physicsScript(),
      onProgress: (m) => updateJob(job, { step: m.step === 'finish' ? 'finish' : 'blender', pct: m.pct, message: m.message }),
    });
    if (res.preview) {
      updateJob(job, {
        status: 'done', message: `Preview ready: about ${res.seconds} s long`,
        stills: res.stills.map(imageData).filter(Boolean), title: `${res.title} (preview)`,
      });
    } else {
      updateJob(job, { status: 'done', file: res.file, folder: res.folder, count: 1, title: res.title, message: `Saved (${res.seconds} s)` });
    }
  } catch (err) {
    updateJob(job, { status: job.status === 'stopped' ? 'stopped' : 'error', message: err.message });
  }
}

function queuePhysics(idea, mode) {
  const dir = path.join(app.getPath('userData'), 'physics');
  fs.mkdirSync(dir, { recursive: true });
  const ideaFile = path.join(dir, `idea-${Date.now()}-${nextId}.json`);
  fs.writeFileSync(ideaFile, JSON.stringify(idea, null, 1), 'utf8');
  const job = {
    id: nextId++, kind: 'physics', mode, ideaFile, idea,
    url: mode === 'preview' ? 'Preview: 4 stills from the simulation' : `Satisfying physics · ${idea.label || ''}`,
    title: idea.title || 'Satisfying video', status: 'queued', message: 'Waiting',
  };
  jobs.push(job);
  send('job:update', { ...job });
  return job;
}

ipcMain.handle('physics:ideas', (_e, only) =>
  physicsCall(['ideas', '--history', P.physicsHistory(), '--count', '6', '--only', only || '']));
ipcMain.handle('physics:record', (_e, idea, decision) =>
  physicsCall(['record', '--history', P.physicsHistory(), '--idea', JSON.stringify(idea), '--decision', decision]));
ipcMain.handle('physics:make', (_e, ideas, mode) => {
  if (!detectBlender()) return { ok: false, error: "Blender wasn't found. Set it in 3D Stories settings (Find or Choose…)." };
  const m = mode || loadSettings().physicsQuality || 'final';
  for (const idea of ideas || []) queuePhysics(idea, m);
  runQueue();
  return { ok: true };
});

ipcMain.handle('story:ideasPrompt', () =>
  storyCall(['ideas-prompt', '--history', P.history(), '--niche', loadSettings().storyNiche || ''])
);
ipcMain.handle('story:parseIdeas', (_e, reply) => {
  const f = storyFile('ideas-reply.txt');
  fs.writeFileSync(f, reply || '', 'utf8');
  return storyCall(['parse-ideas', '--reply-file', f]);
});
ipcMain.handle('story:record', (_e, idea, decision) =>
  storyCall(['record', '--history', P.history(), '--idea', JSON.stringify(idea), '--decision', decision])
);
ipcMain.handle('story:scriptPrompt', (_e, idea) => {
  const f = storyFile('idea.json');
  fs.writeFileSync(f, JSON.stringify(idea, null, 1), 'utf8');
  const args = ['script-prompt', '--idea-file', f, '--assets-dir', loadSettings().assetsDir || ''];
  if (loadSettings().storyLoop === false) args.push('--no-loop');
  return storyCall(args);
});
ipcMain.handle('story:makeMany', (_e, items, mode) => {
  if (!detectBlender()) return { ok: false, error: "Blender wasn't found. Press 'Find' next to Blender in 3D Stories settings." };
  const m = mode || loadSettings().storyQuality || 'final';
  for (const it of items || []) {
    if (!it.scriptFile || !fs.existsSync(it.scriptFile)) continue;
    const job = {
      id: nextId++, kind: 'story', mode: m, scriptFile: it.scriptFile,
      url: m === 'preview' ? 'Preview: one still per shot' : '3D story (batch)',
      title: it.title || '3D story', status: 'queued', message: 'Waiting',
    };
    jobs.push(job);
    send('job:update', { ...job });
  }
  runQueue();
  return { ok: true };
});
ipcMain.handle('story:parseScript', (_e, reply) => {
  const f = storyFile('script-reply.txt');
  fs.writeFileSync(f, reply || '', 'utf8');
  const out = storyFile(`script-${Date.now()}.json`);
  return storyCall(['parse-script', '--reply-file', f, '--out-file', out, '--assets-dir', loadSettings().assetsDir || '']);
});
ipcMain.handle('story:make', (_e, scriptFile, mode, title) => {
  if (!scriptFile || !fs.existsSync(scriptFile)) return { ok: false, error: 'Check the script first.' };
  if (!detectBlender()) return { ok: false, error: "Blender wasn't found. Press 'Find Blender' in 3D Stories settings." };
  const job = {
    id: nextId++, kind: 'story', mode: mode || loadSettings().storyQuality || 'final',
    scriptFile, url: mode === 'preview' ? 'Preview: one still per shot' : '3D story',
    title: title || '3D story', status: 'queued', message: 'Waiting',
  };
  jobs.push(job);
  send('job:update', { ...job });
  runQueue();
  return { ok: true, id: job.id };
});
ipcMain.handle('blender:detect', () => {
  const exe = detectBlender();
  return exe ? saveSettings({ blenderPath: exe }) : { ...loadSettings(), blenderPath: '' };
});
ipcMain.handle('blender:choose', async () => {
  const r = await dialog.showOpenDialog(win, {
    title: 'Choose the Blender program (blender.exe)',
    properties: ['openFile'],
    filters: process.platform === 'win32' ? [{ name: 'Blender', extensions: ['exe'] }] : [],
  });
  if (r.canceled || !r.filePaths[0]) return loadSettings();
  let exe = r.filePaths[0];
  if (exe.endsWith('.app')) exe = path.join(exe, 'Contents', 'MacOS', 'Blender');
  return saveSettings({ blenderPath: exe });
});
ipcMain.handle('story:templates', async () => {
  const blender = detectBlender();
  if (!blender) return { ok: false, error: "Blender wasn't found. Press 'Find' next to Blender first." };
  const res = await storyCall(['templates', '--assets-dir', loadSettings().assetsDir, '--blender', blender]);
  if (res.ok && res.folder) shell.openPath(res.folder);
  return res;
});
function queueProjectRender(projectDir, title) {
  const job = {
    id: nextId++, kind: 'story', mode: 'render-project', projectDir,
    url: 'Render of your Blender project', title: title || 'Blender project', status: 'queued', message: 'Waiting',
  };
  jobs.push(job);
  send('job:update', { ...job });
  runQueue();
  return { ok: true, id: job.id };
}
ipcMain.handle('story:renderProject', (_e, projectDir, title) => {
  if (!detectBlender()) return { ok: false, error: "Blender wasn't found. Press 'Find' next to Blender." };
  return queueProjectRender(projectDir, title);
});
ipcMain.handle('story:chooseProject', async () => {
  if (!detectBlender()) return { ok: false, error: "Blender wasn't found. Press 'Find' next to Blender." };
  const r = await dialog.showOpenDialog(win, {
    title: "Pick the story's folder (inside 3D Stories)",
    defaultPath: path.join(loadSettings().outDir, '3D Stories'),
    properties: ['openDirectory'],
  });
  if (r.canceled || !r.filePaths[0]) return { ok: false, canceled: true };
  return queueProjectRender(r.filePaths[0], path.basename(r.filePaths[0]));
});
ipcMain.handle('blender:open', (_e, file) => {
  const exe = detectBlender();
  if (!exe || !file || !fs.existsSync(file)) return false;
  spawn(exe, [file], { detached: true, stdio: 'ignore', windowsHide: false }).unref();
  return true;
});
ipcMain.handle('assets:open', () => {
  const dir = loadSettings().assetsDir;
  for (const sub of ['characters', 'animations', 'props', 'music', 'sets']) fs.mkdirSync(path.join(dir, sub), { recursive: true });
  return shell.openPath(dir);
});
// ------------------------------------------------------------------ Mixamo

const animDir = () => {
  const dir = path.join(loadSettings().assetsDir, 'animations');
  fs.mkdirSync(dir, { recursive: true });
  return dir;
};
const wrap = (fn) => async (...a) => {
  try { return { ok: true, ...(await fn(...a)) }; } catch (e) { return { ok: false, error: e.message }; }
};
let mixamoBusy = false;
const busyWrap = (fn) => wrap(async (...a) => {
  if (mixamoBusy) throw new Error('Mixamo is already downloading. Wait for it to finish.');
  mixamoBusy = true;
  try { return await fn(...a); } finally { mixamoBusy = false; }
});
ipcMain.handle('mixamo:status', wrap(() => mixamo.status()));
ipcMain.handle('mixamo:connect', wrap(() => mixamo.connect(win)));
ipcMain.handle('mixamo:signOut', wrap(() => mixamo.signOut()));
ipcMain.handle('mixamo:search', wrap((_e, q, page) => mixamo.search(q, page)));
ipcMain.handle('mixamo:getPack', busyWrap((_e, keys) =>
  mixamo.getPack(keys && keys.length ? keys : null, animDir(), (p) => send('mixamo:progress', p))));
ipcMain.handle('mixamo:getOne', busyWrap((_e, product, useFor) =>
  mixamo.getOne(product, useFor, animDir(), (p) => send('mixamo:progress', p))));

ipcMain.handle('assets:choose', async () => {
  const r = await dialog.showOpenDialog(win, {
    title: 'Folder with your 3D models and music',
    defaultPath: loadSettings().assetsDir,
    properties: ['openDirectory', 'createDirectory'],
  });
  if (r.canceled || !r.filePaths[0]) return loadSettings();
  return saveSettings({ assetsDir: r.filePaths[0] });
});

// ------------------------------------------------------------------ window

function createWindow() {
  win = new BrowserWindow({
    width: 1100,
    height: 780,
    minWidth: 820,
    minHeight: 600,
    backgroundColor: '#14121a',
    title: 'Reel Studio',
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      contextIsolation: true,
      nodeIntegration: false,
    },
  });
  win.loadFile(path.join(__dirname, 'renderer', 'index.html'));
}

app.whenReady().then(createWindow);
app.on('window-all-closed', () => {
  if (currentChild) killTree(currentChild);
  app.quit();
});
