// =====================================================================
// Nethen dashboard — single-file ES module. No bundler.
// =====================================================================

const $  = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));

const state = {
  serverOnline: false,
  callActive: false,
  callConnectionId: null,
  callStartedAt: null,
  target: null,
  voice: null,
  config: {},
  configMasked: {},      // raw values from GET /dashboard/config (secrets still masked)
  configSecretKeys: new Set(['ACS_CONNECTION_STRING', 'GEMINI_API_KEY', 'AUTH_TOKEN']),
  configDirty: {},       // keys the user has actually edited
  autoscroll: true,
  sse: null,
  timerInterval: null,
};

// ---------------------------------------------------------------------
// Toasts
// ---------------------------------------------------------------------
function toast(message, { kind = 'info', title = null, timeout = 3000 } = {}) {
  const root = $('#toasts');
  const el = document.createElement('div');
  el.className = `toast toast--${kind}`;
  const titleText = title ?? (kind === 'success' ? 'ok' : kind === 'error' ? 'err' : 'info');
  el.innerHTML = `<div class="toast__title">${titleText}</div><div>${escapeHtml(message)}</div>`;
  root.appendChild(el);
  setTimeout(() => {
    el.style.transition = 'opacity .2s ease, transform .2s ease';
    el.style.opacity = '0';
    el.style.transform = 'translateX(8px)';
    setTimeout(() => el.remove(), 220);
  }, timeout);
}

function escapeHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

// ---------------------------------------------------------------------
// Auth header helper
// ---------------------------------------------------------------------
function authHeaders(extra = {}) {
  const token = state.configMasked.AUTH_TOKEN_RAW || sessionStorage.getItem('authToken') || '';
  const h = { ...extra };
  if (token) h['X-Auth'] = token;
  return h;
}

// ---------------------------------------------------------------------
// Status polling — GET /
// ---------------------------------------------------------------------
async function pollStatus() {
  try {
    const r = await fetch('/', { cache: 'no-store' });
    if (!r.ok) throw new Error('bad status');
    const data = await r.json();
    state.serverOnline = true;
    setServerPill('online');

    const wasActive = state.callActive;
    state.callActive = !!data.callActive;
    state.voice = data.voice;

    if (state.callActive && !wasActive) {
      onCallBecameActive({ voice: data.voice });
    } else if (!state.callActive && wasActive) {
      onCallEnded();
    }
  } catch (_) {
    state.serverOnline = false;
    setServerPill('offline');
  }
}

function setServerPill(status) {
  const pill = $('#server-pill');
  pill.dataset.status = status;
  $('#server-pill-label').textContent =
    status === 'online' ? 'server online' : status === 'offline' ? 'server down' : 'checking';
}

// ---------------------------------------------------------------------
// Call lifecycle UI
// ---------------------------------------------------------------------
function onCallBecameActive({ voice } = {}) {
  $('#call-pill').hidden = false;
  $('[data-view="idle"]').hidden = true;
  $('[data-view="live"]').hidden = false;
  $('#composer-status').textContent = 'live';
  $('#inject-card').dataset.disabled = 'false';
  const injectBtn = $('#btn-inject');
  injectBtn.disabled = false;
  injectBtn.querySelector('.btn__label').textContent = 'inject';

  if (state.callConnectionId) {
    $('#live-connid-text').textContent = state.callConnectionId;
  }
  if (state.target) $('#live-target').textContent = state.target;
  if (voice || state.voice) $('#live-voice').textContent = voice || state.voice;

  state.callStartedAt = state.callStartedAt ?? Date.now();
  startTimer();
  connectSSE();
}

function onCallEnded() {
  $('#call-pill').hidden = true;
  $('[data-view="idle"]').hidden = false;
  $('[data-view="live"]').hidden = true;
  $('#composer-status').textContent = 'idle';
  $('#inject-card').dataset.disabled = 'true';
  const injectBtn = $('#btn-inject');
  injectBtn.disabled = true;
  injectBtn.querySelector('.btn__label').textContent = 'no active call';

  state.callConnectionId = null;
  state.callStartedAt = null;
  state.target = null;
  stopTimer();
  loadRecordings(); // refresh so the just-ended call shows up
}

function startTimer() {
  stopTimer();
  const el = $('#live-timer');
  const tick = () => {
    if (!state.callStartedAt) return;
    const elapsed = Math.floor((Date.now() - state.callStartedAt) / 1000);
    const m = String(Math.floor(elapsed / 60)).padStart(2, '0');
    const s = String(elapsed % 60).padStart(2, '0');
    el.textContent = `${m}:${s}`;
  };
  tick();
  state.timerInterval = setInterval(tick, 1000);
}
function stopTimer() {
  if (state.timerInterval) clearInterval(state.timerInterval);
  state.timerInterval = null;
  $('#live-timer').textContent = '00:00';
}

// ---------------------------------------------------------------------
// Place call
// ---------------------------------------------------------------------
$('#btn-call').addEventListener('click', placeCall);
$('#input-target').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') { e.preventDefault(); placeCall(); }
});

async function placeCall() {
  const target = $('#input-target').value.trim();
  const prompt = $('#input-prompt').value.trim();
  if (!target) {
    toast('Target number required', { kind: 'error' });
    $('#input-target').focus();
    return;
  }
  const qs = new URLSearchParams({ target });
  if (prompt) qs.set('prompt', prompt);

  try {
    const r = await fetch('/call?' + qs.toString(), {
      method: 'POST',
      headers: authHeaders(),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      toast(data.error || `call failed (${r.status})`, { kind: 'error' });
      return;
    }
    state.callConnectionId = data.callConnectionId;
    state.target = data.target;
    state.voice = data.voice;
    state.callStartedAt = Date.now();
    toast(`Calling ${data.target}`, { kind: 'success' });
    // /call returns before callActive flips; optimistically enter live UI.
    onCallBecameActive({ voice: data.voice });
  } catch (e) {
    toast(`call failed: ${e.message}`, { kind: 'error' });
  }
}

// ---------------------------------------------------------------------
// Hang up (with confirm modal)
// ---------------------------------------------------------------------
$('#btn-hangup').addEventListener('click', () => {
  $('#modal-hangup').hidden = false;
  $('#btn-hangup-confirm').focus();
});
$$('#modal-hangup [data-modal-close]').forEach((el) =>
  el.addEventListener('click', () => ($('#modal-hangup').hidden = true))
);
$('#btn-hangup-confirm').addEventListener('click', async () => {
  $('#modal-hangup').hidden = true;
  try {
    const r = await fetch('/hangup', { method: 'POST', headers: authHeaders() });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      toast(data.error || `hangup failed (${r.status})`, { kind: 'error' });
      return;
    }
    toast('Hanging up', { kind: 'info' });
  } catch (e) {
    toast(`hangup failed: ${e.message}`, { kind: 'error' });
  }
});

// Copy connection id
$('#live-connid').addEventListener('click', async () => {
  const text = $('#live-connid-text').textContent;
  if (!text || text === '—') return;
  try {
    await navigator.clipboard.writeText(text);
    toast('Copied', { kind: 'success', timeout: 1200 });
  } catch {
    toast('Copy failed', { kind: 'error' });
  }
});

// ---------------------------------------------------------------------
// Inject
// ---------------------------------------------------------------------
$('#btn-inject').addEventListener('click', sendInject);
$('#input-inject').addEventListener('keydown', (e) => {
  if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); sendInject(); }
});

async function sendInject() {
  const ta = $('#input-inject');
  const text = ta.value.trim();
  if (!text) return;
  try {
    const r = await fetch('/inject', {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify({ text }),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      toast(data.error || `inject failed (${r.status})`, { kind: 'error' });
      return;
    }
    ta.value = '';
    toast('Prompt queued', { kind: 'success', timeout: 1400 });
  } catch (e) {
    toast(`inject failed: ${e.message}`, { kind: 'error' });
  }
}

function flashInject() {
  const card = $('#inject-card');
  card.classList.remove('inject-flash');
  // force reflow
  void card.offsetWidth;
  card.classList.add('inject-flash');
}

// ---------------------------------------------------------------------
// SSE transcript
// ---------------------------------------------------------------------
function connectSSE() {
  if (state.sse) return;
  try {
    state.sse = new EventSource('/dashboard/transcript-stream');
  } catch (e) {
    return;
  }
  state.sse.addEventListener('transcript', (ev) => {
    try {
      const entry = JSON.parse(ev.data);
      renderTranscriptRow(entry);
      if (entry.kind === 'inject') flashInject();
    } catch {}
  });
  state.sse.addEventListener('heartbeat', () => {});
  state.sse.onerror = () => {
    // browser auto-reconnects; let it be.
  };
}

function disconnectSSE() {
  if (state.sse) { state.sse.close(); state.sse = null; }
}

function renderTranscriptRow(entry) {
  const list = $('#transcript-list');
  $('#transcript-empty').style.display = 'none';

  const kind = entry.kind || 'system';
  const row = document.createElement('li');
  row.className = `t-row t-row--${kind}`;

  const offset = formatOffset(entry, kind === 'call_start');
  const text = pickEntryText(entry);

  row.innerHTML = `
    <span class="t-row__ts">${escapeHtml(offset)}</span>
    <span class="t-row__kind">${escapeHtml(displayKind(kind))}</span>
    <span class="t-row__text">${escapeHtml(text)}</span>
  `;
  list.appendChild(row);

  if (state.autoscroll) {
    const scroller = $('#transcript');
    scroller.scrollTop = scroller.scrollHeight;
  }
}

function displayKind(kind) {
  switch (kind) {
    case 'whisper_caller': return 'whisper';
    case 'system_prompt':  return 'sys-prompt';
    case 'acs_event':      return 'acs';
    case 'call_start':     return 'start';
    case 'call_end':       return 'end';
    default:               return kind;
  }
}

function pickEntryText(entry) {
  if (entry.text) return entry.text;
  if (entry.type) return entry.type;
  if (entry.call_id) return entry.call_id;
  if (entry.data) return String(entry.data);
  return JSON.stringify(entry);
}

function formatOffset(entry, isStart) {
  // Offset from call_start if we know it, else wall clock HH:MM:SS
  if (!state.transcriptStartTs) state.transcriptStartTs = null;
  if (isStart || !state.transcriptStartTs) {
    if (entry.ts && isStart) state.transcriptStartTs = entry.ts;
  }
  if (state.transcriptStartTs && entry.ts) {
    const d = entry.ts - state.transcriptStartTs;
    const sign = d < 0 ? '-' : '+';
    const abs = Math.abs(d);
    const m = Math.floor(abs / 60);
    const s = (abs % 60).toFixed(1).padStart(4, '0');
    return `${sign}${String(m).padStart(2, '0')}:${s}`;
  }
  if (entry.ts) {
    const date = new Date(entry.ts * 1000);
    return date.toISOString().slice(11, 19);
  }
  return '';
}

// autoscroll toggle
$('#toggle-autoscroll').addEventListener('change', (e) => {
  state.autoscroll = e.target.checked;
});

$('#btn-clear-transcript').addEventListener('click', () => {
  $('#transcript-list').innerHTML = '';
  $('#transcript-empty').style.display = '';
  state.transcriptStartTs = null;
});

// ---------------------------------------------------------------------
// Recordings
// ---------------------------------------------------------------------
async function loadRecordings() {
  try {
    const r = await fetch('/dashboard/recordings', { cache: 'no-store' });
    if (!r.ok) throw new Error('fail');
    const data = await r.json();
    renderRecordings(data.recordings || []);
  } catch {
    // silent
  }
}

function renderRecordings(items) {
  const list = $('#recordings-list');
  const empty = $('#recordings-empty');
  list.innerHTML = '';
  if (!items.length) {
    empty.style.display = '';
    return;
  }
  empty.style.display = 'none';

  for (const rec of items) {
    const li = document.createElement('li');
    li.className = 'rec';
    li.innerHTML = `
      <button class="rec__head" type="button" data-short="${escapeHtml(rec.short_id)}">
        <span class="rec__id mono">${escapeHtml(rec.short_id)}</span>
        <span class="rec__when">${escapeHtml(relativeTime(rec.start_iso))}</span>
        <span class="rec__duration">${formatDuration(rec.duration_seconds)}</span>
        <span class="rec__dots" title="audio files">
          <span class="rec__dot" data-on="${!!rec.has_caller_wav}"></span>
          <span class="rec__dot" data-on="${!!rec.has_nethen_wav}"></span>
        </span>
      </button>
      <div class="rec__panel" hidden>
        <div class="rec__audio">
          <span class="rec__audio-label">caller</span>
          <audio controls preload="none" ${rec.has_caller_wav ? `src="/dashboard/recordings/${encodeURIComponent(rec.caller_wav_name)}"` : ''}></audio>
          <span class="rec__audio-label">nethen</span>
          <audio controls preload="none" ${rec.has_nethen_wav ? `src="/dashboard/recordings/${encodeURIComponent(rec.nethen_wav_name)}"` : ''}></audio>
        </div>
        <div class="rec__transcript mono" data-transcript-for="${escapeHtml(rec.transcript_name)}"></div>
      </div>
    `;
    list.appendChild(li);

    const head = li.querySelector('.rec__head');
    const panel = li.querySelector('.rec__panel');
    const tEl = li.querySelector('.rec__transcript');

    head.addEventListener('click', async () => {
      const willOpen = panel.hidden;
      panel.hidden = !willOpen;
      if (willOpen && !tEl.dataset.loaded) {
        try {
          const txt = await fetch('/dashboard/recordings/' + encodeURIComponent(rec.transcript_name))
            .then((r) => r.text());
          tEl.innerHTML = renderInlineTranscript(txt);
          tEl.dataset.loaded = '1';
        } catch {
          tEl.textContent = 'failed to load transcript';
        }
      }
    });
  }
}

function renderInlineTranscript(jsonl) {
  const lines = jsonl.split(/\r?\n/).filter(Boolean);
  let startTs = null;
  const rows = lines.map((line) => {
    let obj;
    try { obj = JSON.parse(line); } catch { return ''; }
    if (obj.kind === 'call_start') startTs = obj.ts;
    const offset = (startTs && obj.ts)
      ? `+${((obj.ts - startTs)).toFixed(1).padStart(5, '0')}`
      : '';
    const text = obj.text || obj.type || obj.data || obj.call_id || '';
    return `<div class="t-row t-row--${obj.kind}">
      <span class="t-row__ts">${escapeHtml(offset)}</span>
      <span class="t-row__kind">${escapeHtml(displayKind(obj.kind))}</span>
      <span class="t-row__text">${escapeHtml(text)}</span>
    </div>`;
  });
  return rows.join('');
}

function relativeTime(iso) {
  if (!iso) return '';
  const then = new Date(iso).getTime();
  if (isNaN(then)) return iso;
  const diff = Math.floor((Date.now() - then) / 1000);
  if (diff < 60)    return `${diff}s ago`;
  if (diff < 3600)  return `${Math.floor(diff/60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff/3600)}h ago`;
  return `${Math.floor(diff/86400)}d ago`;
}

function formatDuration(sec) {
  if (sec == null) return '—';
  const s = Math.max(0, Math.floor(sec));
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${String(m).padStart(2,'0')}:${String(rem).padStart(2,'0')}`;
}

$('#btn-refresh-recordings').addEventListener('click', loadRecordings);

// ---------------------------------------------------------------------
// Config drawer
// ---------------------------------------------------------------------
const drawer = $('#drawer');
$('#btn-config').addEventListener('click', openDrawer);
$$('#drawer [data-close]').forEach((el) => el.addEventListener('click', closeDrawer));
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    if (!drawer.hidden) closeDrawer();
    if (!$('#modal-hangup').hidden) $('#modal-hangup').hidden = true;
  }
});

async function openDrawer() {
  drawer.hidden = false;
  await loadConfig();
}
function closeDrawer() { drawer.hidden = true; }

async function loadConfig() {
  try {
    const r = await fetch('/dashboard/config', { cache: 'no-store' });
    if (!r.ok) throw new Error('fail');
    const data = await r.json();
    state.configMasked = data;
    state.configDirty = {};

    // Populate form inputs
    $$('#config-form [data-key]').forEach((el) => {
      const key = el.dataset.key;
      const value = data[key];
      if (el.type === 'checkbox') {
        el.checked = !!(value === true || value === '1' || value === 'true');
      } else {
        el.value = value ?? '';
      }
      // Record original so we only submit changed fields for secrets
      el.dataset.original = String(value ?? '');
      el.addEventListener('input', () => { state.configDirty[key] = true; }, { once: true });
      el.addEventListener('change', () => { state.configDirty[key] = true; }, { once: true });
    });
  } catch {
    toast('Could not load config', { kind: 'error' });
  }
}

// reveal toggles
$$('[data-reveal]').forEach((btn) => {
  btn.addEventListener('click', () => {
    const input = btn.previousElementSibling;
    if (!input) return;
    const revealed = input.type === 'text';
    input.type = revealed ? 'password' : 'text';
    btn.textContent = revealed ? 'reveal' : 'hide';
  });
});

// save config
$('#btn-save-config').addEventListener('click', saveConfig);

async function saveConfig() {
  const payload = {};
  $$('#config-form [data-key]').forEach((el) => {
    const key = el.dataset.key;
    let val;
    if (el.type === 'checkbox') val = el.checked ? '1' : '0';
    else val = el.value;

    // For secrets: only include if user actually modified the field
    // (otherwise we'd overwrite the real secret with its masked display value).
    const isSecret = state.configSecretKeys.has(key);
    if (isSecret) {
      if (state.configDirty[key]) payload[key] = val;
    } else {
      payload[key] = val;
    }
  });

  try {
    const r = await fetch('/dashboard/config', {
      method: 'POST',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(payload),
    });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) {
      toast(data.error || `save failed (${r.status})`, { kind: 'error' });
      return;
    }
    toast('Configuration saved', { kind: 'success' });
    closeDrawer();
  } catch (e) {
    toast(`save failed: ${e.message}`, { kind: 'error' });
  }
}

// ---------------------------------------------------------------------
// Boot
// ---------------------------------------------------------------------
async function boot() {
  await pollStatus();
  setInterval(pollStatus, 5000);
  connectSSE();      // always on; server heartbeats when idle
  loadRecordings();
  setInterval(loadRecordings, 30000);
}

boot();
