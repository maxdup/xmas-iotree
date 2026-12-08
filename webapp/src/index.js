import './index.scss';

const API = window.conf.deviceUrl + '/api/script/';

const $ = (id) => document.getElementById(id);
const list = $('list');

const state = {
  items: [],
  running: null,
  sort: 'added',
  busy: null,
  error: null,
};

const el = (tag, cls, text) => {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
};

const fmtDate = (iso) => {
  if (!iso) return '';
  const d = new Date(iso + 'T12:00:00');
  if (isNaN(d)) return iso;
  return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
};

const sorted = () => [...state.items].sort((a, b) => {
  if (state.sort === 'added') return (b.added || '').localeCompare(a.added || '') || a.title.localeCompare(b.title);
  if (state.sort === 'author') return (a.author || '￿').localeCompare(b.author || '￿') || a.title.localeCompare(b.title);
  return a.title.localeCompare(b.title);
});

const row = (item) => {
  const playing = item.file === state.running;
  const li = el('li', playing ? 'playing' : null);

  const text = el('div', 'text');
  const title = el('div', 'title', item.title);
  if (playing) title.appendChild(el('span', 'live', 'playing'));
  text.appendChild(title);

  const bits = [item.author || 'Unknown author', fmtDate(item.added)];
  if (item.tags.length) bits.push(item.tags.join(', '));
  text.appendChild(el('div', 'meta', bits.join(' · ')));

  if (item.description) text.appendChild(el('p', 'desc', item.description));
  li.appendChild(text);

  const btn = el('button', null, playing ? 'Stop' : 'Play');
  btn.type = 'button';
  btn.disabled = state.busy === item.file;
  btn.setAttribute('aria-label', (playing ? 'Stop ' : 'Play ') + item.title);
  btn.addEventListener('click', () => (playing ? stop() : play(item)));
  li.appendChild(btn);
  return li;
};

const render = () => {
  $('sort').value = state.sort;
  const now = state.items.find((i) => i.file === state.running);
  $('now-title').textContent = now ? now.title : 'Nothing';
  $('now').classList.toggle('idle', !now);
  $('now-stop').hidden = !now;
  $('now-stop').disabled = !!now && state.busy === now.file;
  $('status').textContent = state.error || '';
  list.replaceChildren(...sorted().map(row));
  if (!state.items.length && !state.error) list.appendChild(el('li', 'muted state', 'No scripts yet.'));
};

const load = async () => {
  try {
    const resp = await fetch(API);
    if (!resp.ok) throw new Error(resp.status);
    const body = await resp.json();
    state.items = (body.items || body.scripts.map((f) => ({ file: f, title: f.replace(/\.py$/, '') })))
      .map((i) => ({ ...i, tags: i.tags || [] }));
    state.running = body.running || null;
    state.error = null;
  } catch (e) {
    state.error = "Couldn't reach the tree.";
  }
  render();
};

const send = async (file, method, onOk, failMsg) => {
  state.busy = file;
  render();
  try {
    const resp = await fetch(API + encodeURIComponent(file), { method });
    if (!resp.ok) throw new Error(resp.status);
    onOk();
    state.error = null;
  } catch (e) {
    state.error = failMsg;
  }
  state.busy = null;
  render();
};

const play = (item) => send(item.file, 'PUT', () => { state.running = item.file; }, "Couldn't start " + item.title + '.');
const stop = () => state.running && send(state.running, 'DELETE', () => { state.running = null; }, "Couldn't stop it.");

$('now-stop').addEventListener('click', stop);

// Close the menu when tapping anywhere else.
document.addEventListener('click', (e) => {
  const menu = $('menu');
  if (menu.open && !menu.contains(e.target)) menu.open = false;
});

$('sort').addEventListener('change', (e) => {
  state.sort = e.target.value;
  try { localStorage.setItem('tree.sort', state.sort); } catch (_) { /* ignore */ }
  render();
});
try { state.sort = localStorage.getItem('tree.sort') || state.sort; } catch (_) { /* ignore */ }

load();
document.addEventListener('visibilitychange', () => { if (!document.hidden) load(); });
