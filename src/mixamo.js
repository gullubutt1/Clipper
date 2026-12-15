// Mixamo inside Reel Studio.
// Mixamo has no public API, so this uses the same private API the mixamo.com website uses, with the
// user's own login: they sign in to Adobe in a Mixamo window inside the app (we never see the password),
// and the app reads the site's sign-in token from that window to search and download animations.
// Animations are exported "without skin", 30 fps, In Place where Mixamo offers it, for the user's
// current Mixamo character, straight into the assets folder's animations/.

const { BrowserWindow, session } = require('electron');
const fs = require('fs');
const path = require('path');

const SITE = 'https://www.mixamo.com';
const API = `${SITE}/api/v1`;
const PARTITION = 'persist:mixamo'; // keeps the Mixamo sign-in between app starts

// One Mixamo animation for every action the 3D Stories tool knows. `q` is searched, `names` are
// preferred exact matches (Mixamo names are not unique).
const PACK = [
  { key: 'idle', q: 'standing idle', names: ['Standing Idle', 'Idle', 'Breathing Idle'] },
  { key: 'walk', q: 'walking', names: ['Walking', 'Standard Walk'] },
  { key: 'run', q: 'running', names: ['Running', 'Fast Run'] },
  { key: 'sit', q: 'sitting idle', names: ['Sitting Idle', 'Sitting'] },
  { key: 'talk', q: 'talking', names: ['Talking', 'Talking 1'] },
  { key: 'point', q: 'pointing', names: ['Pointing', 'Pointing Forward'] },
  { key: 'drink', q: 'drinking', names: ['Drinking'] },
  { key: 'collapse', q: 'dying', names: ['Dying', 'Falling Back Death', 'Death'] },
  { key: 'nervous', q: 'nervous look around', names: ['Nervously Look Around', 'Nervous Look Around'] },
  { key: 'look', q: 'looking around', names: ['Looking Around'] },
  { key: 'hands_up', q: 'surrender', names: ['Surrender', 'Standing Surrender'] },
  { key: 'turn', q: 'turn', names: ['Left Turn', 'Turn', 'Right Turn'] },
  { key: 'open_door', q: 'opening', names: ['Opening', 'Open Door', 'Opening A Door'] },
  { key: 'knock', q: 'knocking', names: ['Knocking', 'Knocking On Door'] },
  { key: 'pickup', q: 'picking up', names: ['Picking Up', 'Picking Up Object'] },
  { key: 'phone', q: 'talking on phone', names: ['Talking On Phone', 'Talking On A Cell Phone'] },
  { key: 'type', q: 'typing', names: ['Typing'] },
  { key: 'sneak', q: 'sneak walk', names: ['Sneak Walk', 'Sneaking Forward'] },
  { key: 'cry', q: 'crying', names: ['Crying'] },
  { key: 'angry', q: 'angry', names: ['Angry', 'Angry Gesture'] },
  { key: 'think', q: 'thinking', names: ['Thinking'] },
];

let token = null;
let loginWin = null;

const ses = () => session.fromPartition(PARTITION);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function readToken(w) {
  try {
    const t = await w.webContents.executeJavaScript('localStorage.getItem("access_token")', true);
    return t && t.length > 20 ? t : null;
  } catch {
    return null;
  }
}

// Read the token from a hidden Mixamo page (works while the saved sign-in is still valid).
async function tokenFromSavedLogin() {
  const w = new BrowserWindow({ show: false, webPreferences: { partition: PARTITION } });
  try {
    await w.loadURL(SITE).catch(() => {});
    for (let i = 0; i < 16; i++) {
      const t = await readToken(w);
      if (t) return t;
      await sleep(500);
    }
    return null;
  } finally {
    if (!w.isDestroyed()) w.destroy();
  }
}

async function call(p, opts = {}, retry = 0) {
  if (!token) throw new Error('Not connected to Mixamo.');
  const res = await ses().fetch(p.startsWith('http') ? p : API + p, {
    method: opts.method || 'GET',
    headers: {
      Authorization: `Bearer ${token}`,
      'X-Api-Key': 'mixamo2',
      Accept: 'application/json',
      ...(opts.body ? { 'Content-Type': 'application/json' } : {}),
    },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (res.status === 429 && retry < 6) {   // Mixamo rate limit: wait and try again
    await sleep(2500 * (retry + 1));
    return call(p, opts, retry + 1);
  }
  if (res.status === 401 || res.status === 403) {
    token = null;
    throw new Error('Mixamo sign-in has expired. Press Connect Mixamo and sign in again.');
  }
  const text = await res.text();
  let json = null;
  try { json = text ? JSON.parse(text) : {}; } catch { json = null; }
  if (!res.ok) {
    const e = new Error(`Mixamo said ${res.status}${json && json.message ? `: ${json.message}` : ''}`);
    e.status = res.status;
    throw e;
  }
  return json;
}

async function primaryCharacter() {
  const j = await call('/characters/primary');
  if (!j || !j.primary_character_id) throw new Error('Mixamo has no character selected. Open Mixamo, pick a character (e.g. Y Bot) once, then try again.');
  return { id: j.primary_character_id, name: j.primary_character_name || 'your Mixamo character' };
}

// ---------------------------------------------------------------- public

async function status() {
  if (!token) token = await tokenFromSavedLogin();
  if (!token) return { connected: false };
  try {
    const c = await primaryCharacter();
    return { connected: true, character: c.name };
  } catch (e) {
    return { connected: !!token, error: e.message };
  }
}

// Opens Mixamo in a window; resolves once the user is signed in (the window then closes itself).
function connect(parent) {
  return new Promise((resolve) => {
    if (loginWin && !loginWin.isDestroyed()) { loginWin.focus(); return resolve({ connected: false, waiting: true }); }
    loginWin = new BrowserWindow({
      width: 1180, height: 820, parent, title: 'Sign in to Mixamo', autoHideMenuBar: true,
      webPreferences: { partition: PARTITION },
    });
    loginWin.webContents.setWindowOpenHandler(({ url }) => {   // Adobe sign-in pop-ups stay inside
      loginWin.loadURL(url);
      return { action: 'deny' };
    });
    loginWin.loadURL(SITE);
    let done = false;
    const timer = setInterval(async () => {
      if (!loginWin || loginWin.isDestroyed()) return;
      const url = loginWin.webContents.getURL();
      if (!url.startsWith(SITE)) return;
      const t = await readToken(loginWin);
      if (t) {
        token = t;
        try {
          const c = await primaryCharacter();
          done = true;
          clearInterval(timer);
          loginWin.close();
          resolve({ connected: true, character: c.name });
        } catch { /* signed in but no character picked yet: keep the window open */ }
      }
    }, 1500);
    loginWin.on('closed', () => {
      clearInterval(timer);
      loginWin = null;
      if (!done) resolve(token ? { connected: true } : { connected: false });
    });
  });
}

async function search(query, page = 1) {
  const q = encodeURIComponent(String(query || '').trim());
  const j = await call(`/products?page=${page}&limit=24&order=&type=Motion&query=${q}`);
  return {
    page: j.pagination ? j.pagination.page : page,
    pages: j.pagination ? j.pagination.num_pages : 1,
    results: (j.results || []).map((r) => ({
      id: r.id, name: r.name, description: r.description || '',
      thumb: r.thumbnail || '', thumbAnimated: r.thumbnail_animated || '', motion: r.type,
    })),
  };
}

function safeName(s) {
  return String(s).replace(/[^A-Za-z0-9 _.-]+/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 60) || 'animation';
}

// Export one animation for the user's Mixamo character and save it as <dir>/<fileStem>.fbx
async function downloadOne(product, fileStem, dir, char, onStep) {
  const details = await call(`/products/${product.id}?similar=0&character_id=${char.id}`);
  const d = details.details || {};
  const gms = d.gms_hash;
  if (!gms) throw new Error(`${product.name}: Mixamo gave no animation data.`);
  const g = { ...gms, params: (gms.params || []).map((x) => x[1]).join(',') };
  if (d.supports_inplace) g.inplace = true;    // the app moves characters itself
  onStep && onStep('Mixamo is preparing it…');
  let lastErr = null;
  for (const format of ['fbx7_2019', 'fbx7']) {
    try {
      await call('/animations/export', {
        method: 'POST',
        body: {
          character_id: char.id, gms_hash: [g], product_name: product.name, type: 'Motion',
          preferences: { format, skin: 'false', fps: '30', reducekf: '0' },
        },
      });
      lastErr = null;
      break;
    } catch (e) {
      lastErr = e;
      if (e.status !== 400 && e.status !== 422) break;
    }
  }
  if (lastErr) throw lastErr;
  let url = null;
  for (let i = 0; i < 120; i++) {   // up to ~3 minutes
    await sleep(1500);
    const m = await call(`/characters/${char.id}/monitor`);
    if (m.status === 'completed') { url = m.job_result; break; }
    if (m.status === 'failed') throw new Error(`${product.name}: Mixamo couldn't export it.`);
  }
  if (!url) throw new Error(`${product.name}: Mixamo took too long.`);
  onStep && onStep('Downloading…');
  const res = await ses().fetch(url);
  if (!res.ok) throw new Error(`${product.name}: download failed (${res.status}).`);
  const buf = Buffer.from(await res.arrayBuffer());
  fs.mkdirSync(dir, { recursive: true });
  const file = path.join(dir, `${safeName(fileStem)}.fbx`);
  fs.writeFileSync(file + '.part', buf);
  fs.renameSync(file + '.part', file);
  return file;
}

function pickBest(results, entry) {
  const want = entry.names.map((n) => n.toLowerCase());
  for (const n of want) {
    const hit = results.find((r) => String(r.name).toLowerCase() === n);
    if (hit) return hit;
  }
  return results[0] || null;
}

function haveKey(dir, key) {
  if (!fs.existsSync(dir)) return false;
  return fs.readdirSync(dir).some((f) => {
    const stem = f.replace(/\.fbx$/i, '').toLowerCase();
    return f.toLowerCase().endsWith('.fbx') && (stem === key || stem.startsWith(`${key} - `));
  });
}

// keys: which actions to get (null = the whole starter set). Skips ones already downloaded.
async function getPack(keys, dir, progress) {
  const char = await primaryCharacter();
  const list = PACK.filter((p) => !keys || keys.includes(p.key)).filter((p) => !haveKey(dir, p.key));
  const saved = [], failed = [];
  for (let i = 0; i < list.length; i++) {
    const e = list[i];
    const tell = (msg) => progress({ i, n: list.length, key: e.key, message: `${i + 1}/${list.length} ${e.names[0]}: ${msg}` });
    try {
      tell('searching…');
      const { results } = await search(e.q);
      const best = pickBest(results, e);
      if (!best) throw new Error(`nothing found for "${e.q}"`);
      const file = await downloadOne(best, `${e.key} - ${best.name}`, dir, char, tell);
      saved.push({ key: e.key, name: best.name, file });
    } catch (err) {
      failed.push({ key: e.key, error: err.message });
      if (!token) break;   // signed out: stop
    }
  }
  progress({ i: list.length, n: list.length, message: `Done: ${saved.length} downloaded${failed.length ? `, ${failed.length} failed` : ''}.` });
  return { saved, failed, skipped: (keys ? keys.length : PACK.length) - list.length, character: char.name };
}

// One animation picked from the search results. useFor = an action key, or '' to go by its name.
async function getOne(product, useFor, dir, progress) {
  const char = await primaryCharacter();
  const stem = useFor ? `${useFor} - ${product.name}` : product.name;
  const file = await downloadOne(product, stem, dir, char, (m) => progress({ message: `${product.name}: ${m}` }));
  progress({ message: `Saved ${path.basename(file)}` });
  return { file };
}

async function signOut() {
  token = null;
  await ses().clearStorageData();
  return { connected: false };
}

module.exports = { status, connect, search, getPack, getOne, signOut, PACK_KEYS: PACK.map((p) => p.key) };
