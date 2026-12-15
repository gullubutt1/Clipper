const $ = (s) => document.querySelector(s);
const STEPS = ['uv', 'python', 'packages', 'ffmpeg', 'model'];
const STAGES = [
  ['download', 'Download'],
  ['transcribe', 'Captions'],
  ['render', 'Render'],
];
const STORY_STAGES = [
  ['voice', 'Voice'],
  ['blender', '3D render'],
  ['finish', 'Captions + music'],
];
const PREVIEW_STAGES = [['blender', 'Preview stills']];
const PROJECT_STAGES = [['voice', 'Voice + captions'], ['blender', 'Build Blender project']];
const RENDER_PROJECT_STAGES = [['blender', 'Render your project'], ['finish', 'Captions + music']];
const PHYSICS_STAGES = [['blender', 'Physics + 3D render'], ['finish', 'Sounds + music']];
const stagesFor = (job) =>
  job.kind === 'physics' ? (job.mode === 'preview' ? PREVIEW_STAGES : PHYSICS_STAGES)
  : job.kind !== 'story' ? STAGES
  : job.mode === 'preview' ? PREVIEW_STAGES
  : job.mode === 'project' ? PROJECT_STAGES
  : job.mode === 'render-project' ? RENDER_PROJECT_STAGES
  : STORY_STAGES;

let settings = {};
const jobEls = new Map();

// ------------------------------------------------------------ boot

async function boot() {
  const state = await window.api.getState();
  settings = state.settings;
  $('#version').textContent = 'v' + state.version;
  fillSettings();
  state.jobs.forEach(renderJob);
  show(state.ready ? 'main' : 'setup');
}

function show(view) {
  $('#setupView').classList.toggle('hidden', view !== 'setup');
  $('#mainView').classList.toggle('hidden', view !== 'main');
}

// ------------------------------------------------------------ setup

$('#startSetup').addEventListener('click', async () => {
  $('#startSetup').disabled = true;
  $('#startSetup').textContent = 'Installing…';
  $('#setupError').classList.add('hidden');
  $('#setupLog').textContent = '';
  document.querySelectorAll('#steps li').forEach((li) => {
    li.className = '';
    li.querySelector('em').textContent = '';
  });
  const res = await window.api.runSetup();
  if (res.ok) {
    $('#setupStatus').textContent = 'All set!';
    setTimeout(() => show('main'), 700);
  } else {
    $('#setupError').textContent = res.error;
    $('#setupError').classList.remove('hidden');
    $('#startSetup').disabled = false;
    $('#startSetup').textContent = 'Try again';
  }
});

$('#openLog').addEventListener('click', () => window.api.openSetupLog());

window.api.onSetupProgress((d) => {
  const li = document.querySelector(`#steps li[data-id="${d.id}"]`);
  if (!li) return;
  li.className = d.status;
  if (d.message && d.status !== 'error') $('#setupStatus').textContent = d.message;
  const em = li.querySelector('em');
  em.textContent = d.status === 'active' && typeof d.pct === 'number' && d.pct < 100 ? Math.round(d.pct) + '%' : '';
  if (d.log) {
    const log = $('#setupLog');
    log.textContent += d.log + '\n';
    if (log.textContent.length > 20000) log.textContent = log.textContent.slice(-15000);
    log.scrollTop = log.scrollHeight;
  }
  // overall bar: finished steps + share of the current one
  const doneCount = STEPS.filter((id) => document.querySelector(`#steps li[data-id="${id}"]`).classList.contains('done')).length;
  const part = d.status === 'active' && typeof d.pct === 'number' ? d.pct / 100 : 0;
  $('#setupBar').style.width = Math.min(100, ((doneCount + part) / STEPS.length) * 100) + '%';
});

// ------------------------------------------------------------ settings

function fillSettings() {
  $('#outDir').textContent = settings.outDir;
  $('#outDir').title = settings.outDir;
  $('#assetsDir').textContent = settings.assetsDir || '';
  $('#assetsDir').title = settings.assetsDir || '';
  $('#blenderPath').textContent = settings.blenderPath || 'Not found yet. Press Find, or Choose blender.exe';
  $('#blenderPath').title = settings.blenderPath || '';
  document.querySelectorAll('[data-key]').forEach((el) => {
    const v = settings[el.dataset.key];
    if (el.type === 'checkbox') el.checked = !!v;
    else if (v !== undefined) el.value = v;
  });
}

document.querySelectorAll('[data-key]').forEach((el) => {
  el.addEventListener('change', async () => {
    let v = el.type === 'checkbox' ? el.checked : el.value;
    if (el.dataset.type === 'number') v = Number(v);
    settings = await window.api.saveSettings({ [el.dataset.key]: v });
  });
});

$('#changeFolder').addEventListener('click', async () => {
  settings = await window.api.chooseFolder();
  fillSettings();
});
$('#openFolderTop').addEventListener('click', () => window.api.openFolder());

// ------------------------------------------------------------ jobs

$('#make').addEventListener('click', async () => {
  const urls = $('#links').value.split(/\s+/).filter(Boolean);
  const added = await window.api.addJobs(urls);
  if (added) $('#links').value = '';
  else $('#links').focus();
});
$('#stop').addEventListener('click', () => window.api.stopJobs());
$('#clear').addEventListener('click', async () => {
  const remaining = await window.api.clearJobs();
  const keep = new Set(remaining.map((j) => j.id));
  for (const [id, el] of jobEls) if (!keep.has(id)) { el.remove(); jobEls.delete(id); }
  $('#empty').classList.toggle('hidden', jobEls.size > 0);
});

window.api.onJobUpdate(renderJob);

function renderJob(job) {
  let el = jobEls.get(job.id);
  if (!el) {
    el = document.createElement('div');
    el.innerHTML = `
      <div class="title"></div>
      <div class="url"></div>
      <div class="pills"></div>
      <div class="bar"><div></div></div>
      <div class="status"><span class="msg"></span><span class="actions"></span></div>`;
    $('#queue').appendChild(el);
    jobEls.set(job.id, el);
  }
  $('#empty').classList.add('hidden');
  el.className = 'job st-' + job.status;

  el.querySelector('.title').textContent = job.title || (job.status === 'done' ? 'Reel' : 'Reel #' + job.id);
  el.querySelector('.url').textContent = job.url;

  const stages = stagesFor(job);
  const stageIndex = stages.findIndex(([k]) => k === job.step);
  el.querySelector('.pills').innerHTML = stages.map(([k, label], i) => {
    let cls = 'pill';
    if (job.status === 'done' || (stageIndex > i)) cls += ' ok';
    else if (job.status === 'working' && stageIndex === i) cls += ' on';
    return `<span class="${cls}">${label}</span>`;
  }).join('');

  const bar = el.querySelector('.bar');
  const fill = bar.firstElementChild;
  bar.classList.toggle('hidden', job.status !== 'working');
  const indeterminate = job.status === 'working' && typeof job.pct !== 'number';
  bar.classList.toggle('indeterminate', indeterminate);
  fill.style.width = indeterminate ? '' : (job.pct || 0) + '%';

  el.querySelector('.msg').textContent =
    job.status === 'queued'
      ? 'Waiting…'
      : job.status === 'review'
      ? `${job.autoCount || 0} clips found automatically — let Claude double-check them:`
      : job.status === 'done'
      ? job.stills || job.blend ? job.message : job.count > 1 ? `Saved ${job.count} clips ✓` : 'Saved to your folder ✓'
      : job.message || '';

  renderReview(el, job);
  renderStills(el, job);

  const actions = el.querySelector('.actions');
  actions.innerHTML = '';
  if (job.status === 'done' && job.file) {
    const b = document.createElement('button');
    b.className = 'ghost small-btn';
    if (job.count > 1 && job.folder) {
      b.textContent = 'Open clips folder';
      b.onclick = () => window.api.openPath(job.folder);
    } else {
      b.textContent = 'Show file';
      b.onclick = () => window.api.showFile(job.file);
    }
    actions.appendChild(b);
  }
  if (job.status === 'done' && job.blend) {
    const open = document.createElement('button');
    open.className = 'ghost small-btn';
    open.textContent = 'Open in Blender';
    open.onclick = () => window.api.story.openBlender(job.blend);
    const render = document.createElement('button');
    render.className = 'gold small-btn';
    render.textContent = 'Render final video';
    render.onclick = async () => {
      const res = await window.api.story.renderProject(job.projectDir, job.title);
      if (!res.ok) alert(res.error);
    };
    actions.append(open, render);
  }
  if (job.status === 'done' && job.stills && job.kind === 'physics' && job.idea) {
    const b = document.createElement('button');
    b.className = 'gold small-btn';
    b.textContent = 'Make full video';
    b.onclick = async () => {
      const res = await window.api.physics.make([job.idea], settings.physicsQuality);
      if (!res.ok) alert(res.error);
    };
    actions.appendChild(b);
  }
  if (job.status === 'done' && job.stills && job.scriptFile) {
    const b = document.createElement('button');
    b.className = 'gold small-btn';
    b.textContent = 'Make full video';
    b.onclick = async () => {
      const res = await window.api.story.make(job.scriptFile, settings.storyQuality, job.title.replace(/ \(preview\)$/, ''));
      if (!res.ok) alert(res.error);
    };
    actions.appendChild(b);
  }
}

function renderStills(el, job) {
  let box = el.querySelector('.stills');
  if (!job.stills || !job.stills.length) {
    if (box) box.remove();
    return;
  }
  if (box) return;
  box = document.createElement('div');
  box.className = 'stills';
  for (const src of job.stills) {
    const img = document.createElement('img');
    img.src = src;
    img.onclick = () => img.classList.toggle('big');
    box.appendChild(img);
  }
  el.querySelector('.status').before(box);
}

boot();

function renderReview(el, job) {
  let box = el.querySelector('.review');
  if (job.status !== 'review') {
    if (box) box.remove();
    return;
  }
  if (!box) {
    box = document.createElement('div');
    box.className = 'review';
    box.innerHTML = `
      <ol>
        <li><b>Copy the prompt</b> — it has the full transcript, numbered.</li>
        <li><b>Open Claude</b>, paste it, and send.</li>
        <li><b>Paste Claude's reply</b> below and press Make clips.</li>
      </ol>
      <div class="btns">
        <button class="gold small-btn copy">Copy prompt</button>
        <button class="ghost small-btn open">Open Claude</button>
      </div>
      <textarea class="reply" spellcheck="false" placeholder='Paste Claude&#39;s reply here, e.g. {"clips": [{"from": "S12", "to": "S19", ...}]}'></textarea>
      <div class="err hidden"></div>
      <div class="btns">
        <button class="gold small-btn make">Make clips</button>
        <button class="ghost small-btn auto">Skip — use automatic picks</button>
      </div>`;
    el.appendChild(box);
    const copyBtn = box.querySelector('.copy');
    copyBtn.onclick = async () => {
      await window.api.copyText(job.prompt || '');
      copyBtn.textContent = 'Copied ✓';
      setTimeout(() => (copyBtn.textContent = 'Copy prompt'), 1800);
    };
    box.querySelector('.open').onclick = () => window.api.openClaude();
    box.querySelector('.make').onclick = () => {
      const reply = box.querySelector('.reply').value;
      const err = box.querySelector('.err');
      if (!reply.includes('{')) {
        err.textContent = "Paste Claude's whole reply first — it should contain the JSON with the clips.";
        err.classList.remove('hidden');
        return;
      }
      window.api.submitReview(job.id, reply);
    };
    box.querySelector('.auto').onclick = () => window.api.submitReview(job.id, null);
  }
  const autoBtn = box.querySelector('.auto');
  autoBtn.textContent = `Skip — use automatic picks (${job.autoCount || 0})`;
  autoBtn.disabled = !job.autoCount;
  const err = box.querySelector('.err');
  err.textContent = job.error || '';
  err.classList.toggle('hidden', !job.error);
}

// ------------------------------------------------------------ tabs

document.querySelectorAll('.tab').forEach((t) =>
  t.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach((x) => x.classList.toggle('on', x === t));
    $('#clipsPanel').classList.toggle('hidden', t.dataset.tab !== 'clips');
    $('#storyPanel').classList.toggle('hidden', t.dataset.tab !== 'story');
    $('#physicsPanel').classList.toggle('hidden', t.dataset.tab !== 'physics');
    if (['story', 'physics'].includes(t.dataset.tab) && !settings.blenderPath) findBlender(true);
    if (t.dataset.tab === 'physics' && !ph.ideas.length) phNewIdeas();
  })
);

// ------------------------------------------------------------ 3D stories

const story = { ideas: [], idea: null, scriptPrompt: '', scriptFile: '', script: null, batch: null };
const esc = (t) => String(t ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function showErr(id, msg) {
  const e = $(id);
  e.textContent = msg || '';
  e.classList.toggle('hidden', !msg);
}

async function copyWithFeedback(btn, text) {
  await window.api.copyText(text || '');
  const old = btn.textContent;
  btn.textContent = 'Copied ✓';
  setTimeout(() => (btn.textContent = old), 1800);
}

document.querySelectorAll('.open-claude').forEach((b) => (b.onclick = () => window.api.openClaude()));

let ideasPrompt = '';
$('#genIdeas').addEventListener('click', async () => {
  const res = await window.api.story.ideasPrompt();
  if (!res.ok) return showErr('#ideasErr', res.error);
  ideasPrompt = res.prompt;
  $('#ideasStep').classList.remove('hidden');
  $('#ideasReply').value = '';
  showErr('#ideasErr', '');
  await copyWithFeedback($('#copyIdeas'), ideasPrompt);
  $('#genIdeas').textContent = 'Generate new ideas';
});
$('#copyIdeas').addEventListener('click', (e) => copyWithFeedback(e.target, ideasPrompt));

$('#showIdeas').addEventListener('click', async () => {
  const reply = $('#ideasReply').value;
  if (!reply.includes('{')) return showErr('#ideasErr', "Paste Claude's whole reply first: it should contain the JSON with the ideas.");
  const res = await window.api.story.parseIdeas(reply);
  if (!res.ok) return showErr('#ideasErr', res.error);
  showErr('#ideasErr', '');
  story.ideas = res.ideas;
  renderIdeas();
  $('#ideasStep').classList.add('hidden');
});

function renderIdeas() {
  const list = $('#ideasList');
  list.innerHTML = '';
  for (const idea of story.ideas) {
    const d = document.createElement('div');
    d.className = 'idea' + (idea.rejected ? ' rejected' : '');
    d.innerHTML = `
      <h3>${esc(idea.title)}</h3>
      <p>${esc(idea.logline)}</p>
      <p><b>Hook:</b> “${esc(idea.hook)}”</p>
      <p><b>Suspects:</b> ${esc((idea.suspects || []).join(', '))}</p>
      <details><summary>Show the twist (spoiler)</summary>
        <p><b>Culprit:</b> ${esc(idea.culprit)}</p>
        <p><b>Clue:</b> ${esc(idea.key_clue)}</p>
        <p><b>Twist:</b> ${esc(idea.twist)}</p>
      </details>
      <div class="btns">
        <button class="gold small-btn accept">Accept</button>
        <button class="ghost small-btn reject">Reject</button>
        <label class="check pick"><input type="checkbox" ${idea.picked ? 'checked' : ''} /> Pick for batch</label>
      </div>`;
    d.querySelector('.accept').onclick = () => acceptIdea(idea);
    d.querySelector('.pick input').onchange = (e) => {
      idea.picked = e.target.checked;
      updateBatchRow();
    };
    d.querySelector('.reject').onclick = async () => {
      idea.rejected = true;
      await window.api.story.record(idea, 'rejected');
      renderIdeas();
      if (story.ideas.every((i) => i.rejected)) {
        list.insertAdjacentHTML('beforeend', '<p class="muted small">All rejected. Press <b>Generate new ideas</b>: Claude will avoid these.</p>');
      }
    };
    if (idea.rejected) d.querySelector('.btns').remove();
    list.appendChild(d);
  }
}

function updateBatchRow() {
  const picked = story.ideas.filter((i) => i.picked && !i.rejected);
  $('#batchRow').classList.toggle('hidden', picked.length < 2);
  $('#batchCount').textContent = picked.length >= 2 ? `${picked.length} ideas picked` : '';
}

$('#batchScripts').addEventListener('click', async () => {
  const picked = story.ideas.filter((i) => i.picked && !i.rejected);
  if (picked.length < 2) return;
  for (const i of picked) await window.api.story.record(i, 'accepted');
  const res = await window.api.story.scriptPrompt(picked.map(({ picked: _p, rejected: _r, ...rest }) => rest));
  if (!res.ok) return showErr('#scriptErr', res.error);
  story.scriptPrompt = res.prompt;
  story.idea = null;
  story.ideas = story.ideas.filter((i) => !i.picked);
  renderIdeas();
  updateBatchRow();
  $('#scriptCard').classList.remove('hidden');
  $('#chosenIdea').innerHTML = `<b>Batch: ${picked.length} stories</b>${picked.map((i) => esc(i.title)).join(' · ')}`;
  $('#scriptReply').value = '';
  $('#scriptReport').classList.add('hidden');
  $('#makeRow').classList.add('hidden');
  $('#projectRow').classList.add('hidden');
  $('#batchMakeRow').classList.add('hidden');
  showErr('#scriptErr', '');
  await copyWithFeedback($('#copyScript'), story.scriptPrompt);
  $('#scriptCard').scrollIntoView({ behavior: 'smooth' });
});

async function acceptIdea(idea) {
  await window.api.story.record(idea, 'accepted');
  story.idea = idea;
  story.ideas = [];
  renderIdeas();
  const res = await window.api.story.scriptPrompt(idea);
  if (!res.ok) return showErr('#scriptErr', res.error);
  story.scriptPrompt = res.prompt;
  $('#scriptCard').classList.remove('hidden');
  $('#chosenIdea').innerHTML = `<b>${esc(idea.title)}</b>${esc(idea.logline)}`;
  $('#scriptReply').value = '';
  $('#scriptReport').classList.add('hidden');
  $('#makeRow').classList.add('hidden');
  $('#projectRow').classList.add('hidden');
  $('#batchMakeRow').classList.add('hidden');
  story.batch = null;
  showErr('#scriptErr', '');
  await copyWithFeedback($('#copyScript'), story.scriptPrompt);
  $('#scriptCard').scrollIntoView({ behavior: 'smooth' });
}
$('#copyScript').addEventListener('click', (e) => copyWithFeedback(e.target, story.scriptPrompt));

$('#checkScript').addEventListener('click', async () => {
  const reply = $('#scriptReply').value;
  if (!reply.includes('{')) return showErr('#scriptErr', "Paste Claude's whole reply first: it should contain the script JSON.");
  const res = await window.api.story.parseScript(reply);
  if (!res.ok) return showErr('#scriptErr', res.error);
  showErr('#scriptErr', '');
  if (res.batch) {
    story.batch = res.batch.filter((b) => b.scriptFile);
    story.scriptFile = '';
    $('#scriptReport').innerHTML = `<h4>${story.batch.length} stories ready</h4>` + res.batch.map((b) => b.error
      ? `<div class="warn">⚠ ${esc(b.error)}</div>`
      : `<div style="margin:6px 0"><b>${esc(b.script.title)}</b> · ${b.report.shots} shots · about ${b.report.seconds} s` +
        `${(b.warnings || []).length ? ` · <span class="warn">${b.warnings.length} warning(s)</span>` : ''}</div>`).join('');
    $('#scriptReport').classList.remove('hidden');
    $('#makeRow').classList.add('hidden');
    $('#projectRow').classList.add('hidden');
    $('#batchMakeRow').classList.remove('hidden');
    return;
  }
  story.batch = null;
  $('#batchMakeRow').classList.add('hidden');
  story.script = res.script;
  story.scriptFile = res.scriptFile;
  const r = res.report;
  const a = r.assets;
  $('#scriptReport').innerHTML = `
    <h4>${esc(res.script.title)}</h4>
    <div>${r.shots} shots · ${r.words} words · about ${r.seconds} seconds</div>
    ${(res.warnings || []).map((w) => `<div class="warn">⚠ ${esc(w)}</div>`).join('')}
    <ol>${res.script.shots.map((s) => `<li><span>${esc(s.shot)}</span>${esc(s.narration || '(no narration)')}${
      (s.characters || []).length ? `<em class="acts">${s.characters.map((c) => esc(`${nameOf(res.script, c.id)}: ${c.action.replace('_', ' ')}`)).join(' · ')}</em>` : ''}</li>`).join('')}</ol>
    ${(a.notes || []).map((n) => `<div class="warn">⚠ ${esc(n)}</div>`).join('')}
    ${(a.missing_anims || []).length ? `<button class="ghost small-btn mx-fix" id="mxMissing">Get ${a.missing_anims.length === 1 ? 'this animation' : `these ${a.missing_anims.length} animations`} from Mixamo</button>` : ''}
    <div class="assets">Cast: ${a.found.length ? esc(a.found.join(', ')) : 'mannequins only'}<br/>
    Built from shapes: ${esc(a.builtin.join(', ') || 'nothing')}<br/>
    Music: ${settings.storyMusic ? (a.music.length ? esc(a.music.join(', ')) : 'none in your music folder') : 'off'}</div>`;
  $('#scriptReport').classList.remove('hidden');
  $('#mxMissing')?.addEventListener('click', async (e) => {
    const st = await window.api.mixamo.status();
    if (!st.ok || !st.connected) {
      const c = await window.api.mixamo.connect();
      if (!c.ok || !c.connected) return;
      mxShow(c);
    }
    e.target.disabled = true;
    await mxPack(a.missing_anims);
    e.target.textContent = 'Done: check the script again to see the new animations';
  });
  $('#makeRow').classList.remove('hidden');
  $('#projectRow').classList.remove('hidden');
});

function nameOf(script, id) {
  const c = (script.characters || []).find((x) => x.id === id);
  return c ? c.name : id;
}

async function queueStory(mode) {
  if (!story.scriptFile) return;
  const res = await window.api.story.make(story.scriptFile, mode, story.script && story.script.title);
  if (!res.ok) showErr('#scriptErr', res.error);
}
$('#previewStory').addEventListener('click', () => queueStory('preview'));
$('#makeProject').addEventListener('click', () => queueStory('project'));
$('#renderSaved').addEventListener('click', async () => {
  const res = await window.api.story.chooseProject();
  if (!res.ok && !res.canceled) alert(res.error);
});
$('#makeStory').addEventListener('click', () => queueStory(settings.storyQuality || 'final'));

async function findBlender(quiet) {
  settings = await window.api.detectBlender();
  fillSettings();
  if (!settings.blenderPath && !quiet) alert("Couldn't find Blender. Press Choose… and pick blender.exe (usually in C:\\Program Files\\Blender Foundation).");
}
$('#findBlender').addEventListener('click', () => findBlender(false));
$('#chooseBlender').addEventListener('click', async () => {
  settings = await window.api.chooseBlender();
  fillSettings();
});
$('#openAssets').addEventListener('click', () => window.api.openAssets());
$('#changeAssets').addEventListener('click', async () => {
  settings = await window.api.chooseAssets();
  fillSettings();
});

$('#makeTemplates').addEventListener('click', async () => {
  const btn = $('#makeTemplates');
  btn.disabled = true;
  $('#templatesMsg').textContent = 'Blender is making 7 starter sets (about 30 s)…';
  const res = await window.api.story.templates();
  btn.disabled = false;
  $('#templatesMsg').textContent = res.ok
    ? 'Done: the folder is open. Dress a set in Blender, then save it into the sets folder (e.g. sets/office.blend).'
    : res.error;
});

async function queueBatch(mode) {
  if (!story.batch || !story.batch.length) return;
  const items = story.batch.map((b) => ({ scriptFile: b.scriptFile, title: b.script.title }));
  const res = await window.api.story.makeMany(items, mode);
  if (!res.ok) showErr('#scriptErr', res.error);
}
$('#batchMake').addEventListener('click', () => queueBatch(settings.storyQuality || 'final'));
$('#batchPreview').addEventListener('click', () => queueBatch('preview'));


// ------------------------------------------------------------------ Mixamo

const MX_USES = [
  ['', 'Use for: by its name'], ['idle', 'Standing'], ['walk', 'Walking in'], ['run', 'Running out'],
  ['sneak', 'Sneaking'], ['talk', 'Talking'], ['point', 'Pointing'], ['sit', 'Sitting'], ['drink', 'Drinking'],
  ['collapse', 'Collapsing / lying dead'], ['nervous', 'Nervous'], ['look', 'Looking around'],
  ['hands_up', 'Hands up'], ['turn', 'Turning round'], ['open_door', 'Door (open / lock)'], ['knock', 'Knocking'],
  ['pickup', 'Picking up'], ['phone', 'Phone call'], ['type', 'Typing'], ['cry', 'Crying'], ['angry', 'Angry'],
  ['think', 'Thinking'],
];
const mx = { query: '', page: 1, pages: 1 };

function mxShow(st) {
  const on = !!(st && st.connected);
  $('#mxStatus').textContent = on
    ? `Connected${st.character ? ` · animations are made for ${st.character}` : ''}${st.error ? ` · ${st.error}` : ''}`
    : 'Not connected. Sign in with your free Adobe account; Reel Studio never sees your password.';
  $('#mxConnect').classList.toggle('hidden', on);
  $('#mxSignOut').classList.toggle('hidden', !on);
  $('#mxTools').classList.toggle('hidden', !on);
}

async function mxStatus() {
  const r = await window.api.mixamo.status();
  mxShow(r.ok ? r : { connected: false });
}

$('#mxConnect').addEventListener('click', async () => {
  $('#mxStatus').textContent = 'Sign in to Mixamo in the window that opened. It closes by itself when you are in.';
  const r = await window.api.mixamo.connect();
  if (r.ok) mxShow(r); else $('#mxStatus').textContent = r.error;
});
$('#mxSignOut').addEventListener('click', async () => {
  await window.api.mixamo.signOut();
  mxShow({ connected: false });
  $('#mxResults').innerHTML = '';
});

async function mxPack(keys) {
  $('#mxProgress').textContent = 'Starting…';
  const r = await window.api.mixamo.getPack(keys || null);
  if (!r.ok) { $('#mxProgress').textContent = r.error; mxStatus(); return; }
  const parts = [`${r.saved.length} downloaded`];
  if (r.skipped) parts.push(`${r.skipped} already there`);
  if (r.failed.length) parts.push(`failed: ${r.failed.map((f) => `${f.key} (${f.error})`).join('; ')}`);
  $('#mxProgress').textContent = `Done: ${parts.join(', ')}.`;
}
$('#mxPack').addEventListener('click', () => mxPack(null));

async function mxSearch(page) {
  const q = $('#mxQuery').value.trim();
  if (!q) return;
  mx.query = q;
  mx.page = page || 1;
  if (mx.page === 1) $('#mxResults').innerHTML = '<div class="muted small">Searching…</div>';
  const r = await window.api.mixamo.search(q, mx.page);
  if (!r.ok) { $('#mxResults').innerHTML = `<div class="warn">${esc(r.error)}</div>`; mxStatus(); return; }
  mx.pages = r.pages || 1;
  if (mx.page === 1) $('#mxResults').innerHTML = '';
  if (!r.results.length && mx.page === 1) $('#mxResults').innerHTML = '<div class="muted small">Nothing found.</div>';
  for (const item of r.results) {
    const el = document.createElement('div');
    el.className = 'mx-item';
    el.innerHTML = `${item.thumb ? `<img src="${esc(item.thumb)}" alt="" loading="lazy"/>` : ''}
      <b>${esc(item.name)}</b><span class="desc">${esc(item.description)}</span>
      <select>${MX_USES.map(([v, t]) => `<option value="${v}">${esc(t)}</option>`).join('')}</select>
      <button class="ghost">Add to my animations</button>`;
    el.querySelector('img')?.addEventListener('mouseenter', (e) => { if (item.thumbAnimated) e.target.src = item.thumbAnimated; });
    el.querySelector('button').addEventListener('click', async (e) => {
      const b = e.target;
      b.disabled = true;
      b.textContent = 'Downloading…';
      const res = await window.api.mixamo.getOne({ id: item.id, name: item.name }, el.querySelector('select').value);
      b.textContent = res.ok ? 'Added ✓' : 'Try again';
      b.disabled = res.ok;
      if (!res.ok) $('#mxProgress').textContent = res.error;
    });
    $('#mxResults').appendChild(el);
  }
  $('#mxMore').classList.toggle('hidden', mx.page >= mx.pages);
}
$('#mxSearch').addEventListener('click', () => mxSearch(1));
$('#mxQuery').addEventListener('keydown', (e) => { if (e.key === 'Enter') mxSearch(1); });
$('#mxNext').addEventListener('click', () => mxSearch(mx.page + 1));
window.api.mixamo.onProgress((p) => { $('#mxProgress').textContent = p.message || ''; });
mxStatus();


// ------------------------------------------------------------------ satisfying physics

const ph = { ideas: [] };
const PAL = { candy: ['#ff8fab', '#ffd6a5', '#9bf6ff', '#bdb2ff'], rainbow: ['#ff595e', '#ffca3a', '#8ac926', '#1982c4', '#6a4c93'],
  ocean: ['#03045e', '#0077b6', '#00b4d8', '#caf0f8'], sunset: ['#ffbe0b', '#fb5607', '#ff006e', '#8338ec'],
  mint: ['#2d6a4f', '#52b788', '#b7e4c7'], noir: ['#f8f9fa', '#adb5bd', '#e9c46a'], gold: ['#b8860b', '#f1c232', '#fff3c4'],
  neon: ['#ff00e5', '#7b2ff7', '#00e0ff', '#00ffa3'] };

async function phNewIdeas() {
  $('#phErr').classList.add('hidden');
  $('#phList').innerHTML = '<div class="muted small">Thinking up ideas…</div>';
  const r = await window.api.physics.ideas($('#phOnly').value);
  if (!r.ok) { showErr('#phErr', r.error); $('#phList').innerHTML = ''; return; }
  ph.ideas = r.ideas.map((i) => ({ ...i, picked: false }));
  phRender();
}

function phRender() {
  const box = $('#phList');
  box.innerHTML = '';
  for (const idea of ph.ideas) {
    const el = document.createElement('div');
    el.className = 'idea' + (idea.rejected ? ' rejected' : '');
    const sw = (PAL[idea.palette] || []).map((c) => `<i data-c="${c}"></i>`).join('');
    el.innerHTML = `<h3>${esc(idea.title)}</h3>
      <p><b>${esc(idea.label)}</b> · about ${idea.est} s · on screen: “${esc(idea.hook)}”</p>
      <div class="swatch">${sw}</div>
      <div class="btns">
        <button class="ghost small-btn" data-a="preview">Preview</button>
        <button class="gold small-btn" data-a="make">Make video</button>
        <button class="ghost small-btn" data-a="reject">${idea.rejected ? 'Rejected' : 'Not for me'}</button>
        <label class="pick"><input type="checkbox" ${idea.picked ? 'checked' : ''}/> Pick</label>
      </div>`;
    el.querySelectorAll('.swatch i').forEach((i) => { i.style.background = i.dataset.c; });
    el.querySelector('[data-a=preview]').onclick = () => phMake([idea], 'preview');
    el.querySelector('[data-a=make]').onclick = async (e) => {
      window.api.physics.record(idea, 'accepted');
      e.target.textContent = 'Added to queue ✓';
      e.target.disabled = true;
      phMake([idea], settings.physicsQuality || 'final');
    };
    el.querySelector('[data-a=reject]').onclick = () => {
      if (idea.rejected) return;
      idea.rejected = true;
      idea.picked = false;
      window.api.physics.record(idea, 'rejected');
      phRender();
    };
    el.querySelector('.pick input').onchange = (e) => { idea.picked = e.target.checked; phBatchRow(); };
    box.appendChild(el);
  }
  phBatchRow();
}

function phBatchRow() {
  const n = ph.ideas.filter((i) => i.picked).length;
  $('#phBatch').classList.toggle('hidden', n === 0);
  $('#phPicked').textContent = n ? `${n} picked` : '';
}

async function phMake(list, mode) {
  const res = await window.api.physics.make(list, mode);
  if (!res.ok) showErr('#phErr', res.error);
}

$('#phIdeas').addEventListener('click', phNewIdeas);
$('#phMakeAll').addEventListener('click', () => {
  const list = ph.ideas.filter((i) => i.picked);
  list.forEach((i) => window.api.physics.record(i, 'accepted'));
  phMake(list, settings.physicsQuality || 'final');
  list.forEach((i) => { i.picked = false; });
  phRender();
});
