const $ = (s) => document.querySelector(s);
const STEPS = ['uv', 'python', 'packages', 'ffmpeg', 'model'];
const STAGES = [
  ['download', 'Download'],
  ['transcribe', 'Captions'],
  ['render', 'Render'],
];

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

  const stageIndex = STAGES.findIndex(([k]) => k === job.step);
  el.querySelector('.pills').innerHTML = STAGES.map(([k, label], i) => {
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
      ? job.count > 1 ? `Saved ${job.count} clips ✓` : 'Saved to your folder ✓'
      : job.message || '';

  renderReview(el, job);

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
