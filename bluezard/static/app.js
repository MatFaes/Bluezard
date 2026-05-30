/**
 * Bluezard — frontend application
 *
 * Architecture:
 *  • Connects WebSocket on load; receives full status on first message
 *  • REST API calls for all actions (pair/connect/trust etc.)
 *  • WebSocket events update state in-place without full re-renders
 *  • No framework dependencies — vanilla ES2022
 */

'use strict';

// ---------------------------------------------------------------------------
// State
// ---------------------------------------------------------------------------

const state = {
  adapters: {},     // hci → AdapterModel
  devices: {},      // address → DeviceModel
  ws: null,
  wsReady: false,
  reconnectDelay: 1500,
  pendingActions: new Set(), // addresses with in-flight requests
  pairMode: null,   // active pairing session metadata
  activeTab: 'main',
  serviceHealth: { bluetooth_active: null, bluealsa_active: null },
  settings: {},
  players: [],
  selectedDeviceAddress: null,
  lastPairedAddress: null,
  advancedMode: localStorage.getItem('bluezard_advanced') === 'true',
};

// ---------------------------------------------------------------------------
// DOM helpers
// ---------------------------------------------------------------------------

const $ = (sel, ctx = document) => ctx.querySelector(sel);
const $$ = (sel, ctx = document) => [...ctx.querySelectorAll(sel)];
const el = (tag, attrs = {}, ...children) => {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') node.className = v;
    else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v);
    else if (k === 'html') node.innerHTML = v;
    else node.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c == null) continue;
    node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c);
  }
  return node;
};

// ---------------------------------------------------------------------------
// Toast
// ---------------------------------------------------------------------------

function toast(message, type = 'info', duration = 3500) {
  const icon = { success: '✓', error: '✗', info: 'ℹ' }[type] || '';
  const container = $('#toast-container');
  const node = el('div', { class: `toast toast-${type}` }, icon + ' ' + message);
  container.appendChild(node);
  setTimeout(() => {
    node.style.opacity = '0';
    node.style.transition = 'opacity .3s';
    setTimeout(() => node.remove(), 300);
  }, duration);
}

// ---------------------------------------------------------------------------
// API calls
// ---------------------------------------------------------------------------

const TOKEN_STORAGE_KEY = 'bluezard_token';
const TOKEN_MAX_AGE = 60 * 60 * 24 * 365;

async function api(method, path, body = null) {
  return apiRequest(method, path, body, true);
}

function hasTokenCookie() {
  return document.cookie.split(';').some(c => c.trim().startsWith('bluezard_token='));
}

function persistToken(token) {
  const secure = location.protocol === 'https:' ? ';Secure' : '';
  localStorage.setItem(TOKEN_STORAGE_KEY, token);
  document.cookie = `bluezard_token=${encodeURIComponent(token)};path=/;max-age=${TOKEN_MAX_AGE};SameSite=Strict${secure}`;
}

function restoreTokenCookie() {
  if (hasTokenCookie()) return;
  const token = localStorage.getItem(TOKEN_STORAGE_KEY);
  if (token) persistToken(token);
}

function requestToken() {
  const token = prompt('Bluezard token');
  if (!token) return false;
  persistToken(token);
  return true;
}

async function apiRequest(method, path, body = null, allowUnlock = true) {
  const opts = {
    method,
    headers: { 'Content-Type': 'application/json' },
  };
  if (body !== null) opts.body = JSON.stringify(body);
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && allowUnlock && requestToken()) {
    return apiRequest(method, path, body, false);
  }
  if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
  return data;
}

function withBtn(btn, promise) {
  btn.classList.add('loading');
  btn.disabled = true;
  return promise
    .then(r => { toast(r.message || 'Done', 'success'); return r; })
    .catch(e => { toast(e.message || 'Error', 'error'); })
    .finally(() => { btn.classList.remove('loading'); btn.disabled = false; });
}

// ---------------------------------------------------------------------------
// Confirmation modal
// ---------------------------------------------------------------------------

let _confirmCancel = null;
let _renameCancel = null;
let _lastPairedHighlightTimer = null;

const RENAME_ICON = `<svg class="detail-rename-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 20h9"/><path d="M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z"/></svg>`;

function promptDeviceRename(d) {
  const modal = $('#rename-modal');
  const input = $('#rename-input');
  if (!modal || !input) return Promise.resolve(null);

  $('#rename-title').textContent = `Rename ${deviceLabel(d)}`;
  input.value = d.alias || '';
  input.placeholder = d.name || d.address;

  modal.classList.add('open');
  input.focus();
  input.select();

  return new Promise(resolve => {
    const save = $('#rename-save');
    const cancel = $('#rename-cancel');
    const close = $('#rename-close');

    const done = value => {
      modal.classList.remove('open');
      save.removeEventListener('click', onSave);
      cancel.removeEventListener('click', onCancel);
      close.removeEventListener('click', onCancel);
      modal.removeEventListener('click', onBackdrop);
      input.removeEventListener('keydown', onKeydown);
      _renameCancel = null;
      resolve(value);
    };

    const onSave = () => {
      const alias = input.value.trim();
      if (!alias) {
        toast('Name cannot be empty', 'error');
        input.focus();
        return;
      }
      done(alias);
    };

    const onCancel = () => done(null);
    const onBackdrop = e => {
      if (e.target === e.currentTarget) done(null);
    };
    const onKeydown = e => {
      if (e.key === 'Enter') {
        e.preventDefault();
        onSave();
      }
    };

    save.addEventListener('click', onSave);
    cancel.addEventListener('click', onCancel);
    close.addEventListener('click', onCancel);
    modal.addEventListener('click', onBackdrop);
    input.addEventListener('keydown', onKeydown);
    _renameCancel = onCancel;
  });
}

async function openDeviceRenameDialog(d) {
  const alias = await promptDeviceRename(d);
  if (!alias) return;
  try {
    await saveDeviceAlias(d.address, alias);
  } catch (e) {
    toast(e.message || 'Error', 'error');
  }
}

function confirmAction({ title, message, detail = '', confirmLabel = 'Confirm', danger = true }) {
  const modal = $('#confirm-modal');
  if (!modal) {
    return Promise.resolve(window.confirm([message, detail].filter(Boolean).join('\n\n')));
  }

  $('#confirm-title').textContent = title;
  $('#confirm-message').textContent = message;
  $('#confirm-detail').textContent = detail;
  $('#confirm-detail').classList.toggle('hidden', !detail);

  const accept = $('#confirm-accept');
  const cancel = $('#confirm-cancel');
  const close = $('#confirm-close');
  accept.textContent = confirmLabel;
  accept.className = `btn ${danger ? 'btn-danger' : 'btn-warn'}`;
  modal.classList.add('open');

  return new Promise(resolve => {
    const done = value => {
      modal.classList.remove('open');
      accept.removeEventListener('click', onAccept);
      cancel.removeEventListener('click', onCancel);
      close.removeEventListener('click', onCancel);
      modal.removeEventListener('click', onBackdrop);
      _confirmCancel = null;
      resolve(value);
    };
    const onAccept = () => done(true);
    const onCancel = () => done(false);
    const onBackdrop = e => {
      if (e.target === e.currentTarget) done(false);
    };

    accept.addEventListener('click', onAccept);
    cancel.addEventListener('click', onCancel);
    close.addEventListener('click', onCancel);
    modal.addEventListener('click', onBackdrop);
    _confirmCancel = onCancel;
  });
}

// ---------------------------------------------------------------------------
// Service health badges
// ---------------------------------------------------------------------------

function updateServiceBadges({ bluetooth_active, bluealsa_active }) {
  state.serviceHealth = { bluetooth_active, bluealsa_active };
  setBadge('badge-bt',       bluetooth_active, 'BT');
  setBadge('badge-bluealsa', bluealsa_active,  'BlueALSA');
  renderHealthBanner();
  renderSystem();
  updateSidebarStatus();
  renderMainDashboard();
}

function setBadge(id, active, label) {
  const node = $(`#${id}`);
  if (!node) return;
  node.className = `badge ${active ? 'badge-active' : 'badge-inactive'}`;
  const dot = active ? '<span class="dot dot-green"></span>' : '<span class="dot dot-gray"></span>';
  node.innerHTML = `${dot} ${label}`;
}

function hasSystemIssue() {
  const { bluetooth_active, bluealsa_active } = state.serviceHealth;
  return bluetooth_active === false || bluealsa_active === false;
}

function updateDiagnosticsButton() {
  $('#header-diagnostics')?.classList.toggle('hidden', !hasSystemIssue());
}

function renderHealthBanner() {
  const banner = $('#health-banner');
  if (!banner) return;

  updateDiagnosticsButton();

  const issues = [];
  if (state.serviceHealth.bluetooth_active === false) issues.push('Bluetooth is not running');
  if (state.serviceHealth.bluealsa_active === false) issues.push('BlueALSA is not running');

  if (issues.length === 0) {
    banner.classList.add('hidden');
    banner.replaceChildren();
    return;
  }

  banner.classList.remove('hidden');
  banner.replaceChildren(
    el('span', { class: 'health-banner-text' }, issues.join(' · ')),
    el('button', {
      type: 'button',
      class: 'btn btn-default btn-sm health-banner-action',
      onclick: openDiagnostics,
    }, 'Diagnostics')
  );
}

// ---------------------------------------------------------------------------
// WebSocket
// ---------------------------------------------------------------------------

function connectWS() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const url = `${proto}://${location.host}/ws`;
  const ws = new WebSocket(url);
  state.ws = ws;

  ws.addEventListener('open', () => {
    state.wsReady = true;
    state.reconnectDelay = 1500;
    setWsIndicator(true);
  });

  ws.addEventListener('message', e => {
    let msg;
    try { msg = JSON.parse(e.data); } catch { return; }
    handleEvent(msg);
  });

  ws.addEventListener('close', () => {
    state.wsReady = false;
    setWsIndicator(false);
    if (!hasTokenCookie()) {
      requestToken();
    }
    // Reconnect with backoff
    setTimeout(() => {
      state.reconnectDelay = Math.min(state.reconnectDelay * 1.5, 30000);
      connectWS();
    }, state.reconnectDelay);
  });

  ws.addEventListener('error', () => ws.close());
}

function setWsIndicator(connected) {
  const node = $('#ws-status');
  if (!node) return;
  node.innerHTML = connected
    ? '<span class="dot dot-green"></span> Live'
    : '<span class="dot dot-red"></span> Reconnecting…';
  renderSystem();
  updateSidebarStatus();
}

function updateSidebarStatus() {
  const dot = $('#sidebar-status-dot');
  const text = $('#sidebar-status-text');
  if (!dot || !text) return;

  const { bluetooth_active, bluealsa_active } = state.serviceHealth;
  const online = state.wsReady && bluetooth_active !== false && bluealsa_active !== false;

  dot.className = `dot ${online ? 'dot-green' : (state.wsReady ? 'dot-amber' : 'dot-gray')}`;
  if (online) {
    text.textContent = 'System online';
  } else if (!state.wsReady) {
    text.textContent = 'Reconnecting…';
  } else {
    text.textContent = 'Service issue';
  }
}

// Keep-alive ping so the server side can detect disconnect
setInterval(() => {
  if (state.ws?.readyState === WebSocket.OPEN) state.ws.send('ping');
}, 25000);

// ---------------------------------------------------------------------------
// Event dispatch
// ---------------------------------------------------------------------------

function handleEvent(msg) {
  const { type, data, timestamp } = msg;
  addLogEntry(type, data, timestamp);

  switch (type) {
    case 'status':
      // Full state on initial connect
      state.adapters = {};
      state.devices = {};
      for (const a of data.adapters || []) state.adapters[a.hci] = a;
      for (const d of data.devices || []) state.devices[d.address] = d;
      renderAll();
      updateServiceBadges(data);
      break;

    case 'adapter_changed':
      if (data.removed) {
        delete state.adapters[data.hci];
      } else {
        state.adapters[data.hci] = data;
      }
      renderAdapters();
      renderSystem();
      break;

    case 'device_added':
      state.devices[data.address] = data;
      renderDevices();
      renderAdapters();
      if (state.pairMode && isNewPairingDiscovery(data)) {
        toast(`${deviceLabel(data)} detected`, 'info');
      }
      break;

    case 'device_removed':
      delete state.devices[data.address];
      renderDevices();
      break;

    case 'device_changed':
      const previous = state.devices[data.address];
      state.devices[data.address] = data;
      updateDeviceItem(data);
      if (
        previous?.connected !== data.connected
        || previous?.a2dp !== data.a2dp
        || previous?.trusted !== data.trusted
      ) {
        loadPlayers();
      }
      if (isPairingSuccess(data, previous)) {
        highlightLastPairedDevice(data.address);
        state.selectedDeviceAddress = data.address;
        toast(`${deviceLabel(data)} paired. Connect it from Devices.`, 'success', 5500);
        stopPairMode();
        setTab('devices');
      }
      break;
  }
}

function isNewPairingDiscovery(device) {
  if (!state.pairMode) return false;
  return (
    !state.pairMode.knownAddresses.has(device.address) &&
    !device.paired &&
    !device.trusted
  );
}

function isPairingSuccess(device, previous) {
  if (!state.pairMode || !device.paired) return false;
  if (previous?.paired) return false;
  return !state.pairMode.knownPairedAddresses.has(device.address);
}

function highlightLastPairedDevice(address, duration = 5500) {
  state.lastPairedAddress = address;
  if (_lastPairedHighlightTimer) clearTimeout(_lastPairedHighlightTimer);
  _lastPairedHighlightTimer = setTimeout(() => {
    if (state.lastPairedAddress === address) {
      state.lastPairedAddress = null;
      renderDevices();
    }
    _lastPairedHighlightTimer = null;
  }, duration);
}

// ---------------------------------------------------------------------------
// Full renders (initial load)
// ---------------------------------------------------------------------------

function renderAll() {
  renderAdapters();
  renderDevices();
  renderSettings();
  renderPlayers();
  renderOutputs();
  renderSystem();
  loadPlayers();
}

// ---------------------------------------------------------------------------
// Adapter rendering
// ---------------------------------------------------------------------------

function renderPairArea(container, { context = 'main' } = {}) {
  if (!container) return;
  container.innerHTML = '';
  const adapters = Object.values(state.adapters);
  const hasDevices = Object.values(state.devices).length > 0;

  if (adapters.length === 0) {
    container.classList.remove('is-pairing');
    if (context === 'main') {
      container.classList.remove('hidden');
      container.appendChild(el('div', { class: 'empty compact-empty' }, 'No Bluetooth adapter found'));
    } else {
      container.classList.add('hidden');
    }
    return;
  }

  const a = adapters[0];
  const pairingActive = state.pairMode?.hci === a.hci;
  container.classList.toggle('is-pairing', pairingActive);

  if (pairingActive) {
    container.classList.remove('hidden');
    container.appendChild(buildPairingGuide(a, { embedded: context === 'devices' }));
    return;
  }

  if (context === 'devices') {
    container.classList.remove('is-pairing');
    container.classList.add('hidden');
    return;
  }

  if (!hasDevices) {
    container.classList.remove('hidden');
    const wrap = el('div', { class: 'pair-btn-wrap' });
    wrap.appendChild(el('button', {
      type: 'button',
      class: 'btn btn-primary pair-new-btn',
      onclick: () => startPairMode(a.hci),
    }, '+ Pair new device'));
    container.appendChild(wrap);
  } else {
    container.classList.add('hidden');
  }
}

function renderAdapters() {
  const advancedContainer = $('#adapter-advanced-container');
  const adapters = Object.values(state.adapters);

  renderPairArea($('#main-pair-area'), { context: 'main' });
  renderPairArea($('#devices-pair-area'), { context: 'devices' });

  if (!advancedContainer) {
    renderMainDashboard();
    return;
  }
  if (!state.advancedMode) {
    advancedContainer.innerHTML = '';
    renderMainDashboard();
    return;
  }
  if (adapters.length === 0) {
    advancedContainer.innerHTML = '<div class="empty">No Bluetooth adapters found</div>';
    renderMainDashboard();
    return;
  }
  advancedContainer.innerHTML = '';
  for (const a of adapters) advancedContainer.appendChild(buildAdapterCard(a, { advanced: true }));
  renderMainDashboard();
}

function pipelineBar(label, valueText, ratio) {
  const pct = Math.max(0, Math.min(100, Math.round(ratio * 100)));
  return el('div', { class: 'pipeline-row' },
    el('div', { class: 'pipeline-row-head' },
      el('span', { class: 'pipeline-label' }, label),
      el('span', { class: 'pipeline-value' }, valueText)
    ),
    el('div', { class: 'pipeline-track' },
      el('div', { class: 'pipeline-fill', style: `width:${pct}%` })
    )
  );
}

function codecBadgeClass(codec) {
  if (!codec) return 'badge-inactive';
  return codec.toLowerCase() === 'sbc' ? 'badge-warn' : 'badge-active';
}

function codecBadges(codecs) {
  const wrap = el('div', { class: 'codec-badges' });
  codecs.forEach(c => {
    wrap.appendChild(el('span', { class: `badge badge-sm ${codecBadgeClass(c)}` }, c));
  });
  return wrap;
}

function renderMainPipeline() {
  const container = $('#main-pipeline');
  if (!container) return;

  const connectedA2dp = Object.values(state.devices).filter(d => d.connected && d.a2dp).length;
  const playersRunning = state.players.filter(p => p.running).length;
  const playersTotal = state.players.length;
  const defaultOut = _outputs?.default_pcm || 'system default';

  container.innerHTML = '';
  container.appendChild(pipelineBar(
    'Active players',
    playersTotal ? `${playersRunning} / ${playersTotal}` : 'None',
    playersTotal ? playersRunning / Math.max(playersTotal, 1) : 0
  ));
  container.appendChild(pipelineBar(
    'Connected sources',
    String(connectedA2dp),
    Math.min(connectedA2dp / 3, 1)
  ));
  container.appendChild(el('div', { class: 'pipeline-codec-row' },
    el('span', { class: 'pipeline-label' }, 'Output'),
    el('span', { class: 'pipeline-codec' }, defaultOut)
  ));
  if (_systemCodecs && _systemCodecs.length) {
    container.appendChild(el('div', { class: 'pipeline-codec-row' },
      el('span', { class: 'pipeline-label' }, 'Codecs'),
      codecBadges(_systemCodecs)
    ));
  }
}

function renderMainDashboard() {
  fetchSystemCodecs().then(() => renderMainPipeline());
}

function formatStreamMetric(value, formatted) {
  return value == null ? '—' : formatted;
}

function isMobileViewport() {
  return window.matchMedia('(max-width: 768px)').matches;
}

function buildStreamMetricsRow(d) {
  const m = _streamMetrics[d.address] || {};
  const sample = formatStreamMetric(
    m.sample_rate_hz,
    m.sample_rate_hz >= 1000
      ? `${(m.sample_rate_hz / 1000).toFixed(m.sample_rate_hz % 1000 === 0 ? 0 : 1)} kHz`
      : `${m.sample_rate_hz} Hz`
  );
  const jitter = formatStreamMetric(m.jitter_buffer_ms, `${m.jitter_buffer_ms} ms`);
  const throughput = formatStreamMetric(m.throughput_kbps, `${m.throughput_kbps} kbps`);
  const codecDotClass = (c) => {
    if (!c) return 'dot-gray';
    if (c.toLowerCase() === 'sbc') return 'dot-amber';
    return 'dot-green';
  };
  const codecEl = m.codec
    ? el('span', { class: 'codec-quality' },
        el('span', { class: `dot ${codecDotClass(m.codec)}` }),
        m.codec
      )
    : '—';

  const metrics = el('div', { class: 'now-playing-metrics', 'data-addr': d.address },
    el('div', { class: 'now-playing-metric' },
      el('span', { class: 'now-playing-metric-label' }, 'Codec'),
      el('span', { class: 'now-playing-metric-value' }, codecEl)
    ),
    el('div', { class: 'now-playing-metric' },
      el('span', { class: 'now-playing-metric-label' }, 'Sample rate'),
      el('span', { class: 'now-playing-metric-value' }, sample)
    ),
    el('div', { class: 'now-playing-metric' },
      el('span', { class: 'now-playing-metric-label' }, 'Jitter buffer'),
      el('span', { class: 'now-playing-metric-value' }, jitter)
    ),
    el('div', { class: 'now-playing-metric' },
      el('span', { class: 'now-playing-metric-label' }, 'Throughput'),
      el('span', { class: 'now-playing-metric-value' }, throughput)
    )
  );

  if (isMobileViewport()) {
    return el('details', { class: 'now-playing-metrics-wrap' },
      el('summary', { class: 'now-playing-metrics-summary' }, 'Stream info'),
      metrics
    );
  }
  return metrics;
}

let _streamMetrics = {};
let _deviceCodecs = {};
let _systemCodecs = null;
let _streamMetricsPoll = null;
let _streamMetricsPollKey = '';

async function fetchSystemCodecs() {
  if (_systemCodecs !== null) return;
  _systemCodecs = [];
  try {
    const r = await api('GET', '/api/stream/codecs');
    _systemCodecs = r.active || [];
  } catch {
    _systemCodecs = [];
  }
}

async function refreshStreamMetrics(addresses) {
  const addrs = [...addresses];
  await Promise.all(addrs.map(async addr => {
    try {
      const q = encodeURIComponent(addr);
      _streamMetrics[addr] = await api('GET', `/api/stream/metrics?address=${q}`);
    } catch {
      _streamMetrics[addr] = { available: false };
    }
    if (_streamMetrics[addr]?.available && !_deviceCodecs[addr]) {
      try {
        const q = encodeURIComponent(addr);
        const r = await api('GET', `/api/devices/${q}/codecs`);
        _deviceCodecs[addr] = r.codecs || [];
      } catch {
        _deviceCodecs[addr] = [];
      }
    }
  }));
}

function syncStreamMetricsPoll(addresses) {
  const key = [...addresses].sort().join('|');
  if (!addresses.length) {
    if (_streamMetricsPoll) {
      clearInterval(_streamMetricsPoll);
      _streamMetricsPoll = null;
      _streamMetricsPollKey = '';
    }
    return;
  }
  if (key === _streamMetricsPollKey && _streamMetricsPoll) return;

  if (_streamMetricsPoll) clearInterval(_streamMetricsPoll);
  _streamMetricsPollKey = key;

  const poll = async () => {
    if (state.activeTab !== 'main') return;
    await refreshStreamMetrics(addresses);
    renderA2dpStatus(false);
  };
  poll();
  _streamMetricsPoll = setInterval(poll, 3000);
}

function buildAdapterCard(a, { advanced = false } = {}) {
  const wrap = el('div', { class: 'adapter-info' });

  wrap.appendChild(    el('div', { class: 'flex-center' },
    el('div', { class: 'adapter-address' }, a.address),
    el('div', { class: 'ml-auto adapter-alias' }, a.alias || a.name || '')
  ));

  if (advanced) {
    const grid = el('div', { class: 'adapter-controls' });
    grid.appendChild(makeToggle('Power',       a.powered,      'green', () => togglePower(a.hci, !a.powered)));
    grid.appendChild(makeToggle('Discoverable',a.discoverable, '',      () => toggleDiscoverable(a.hci, !a.discoverable)));
    grid.appendChild(makeToggle('Pairable',    a.pairable,     '',      () => togglePairable(a.hci, !a.pairable)));
    const scanBtn = el('button', {
      class: `scan-btn${a.discovering ? ' scanning' : ''}`,
      onclick: () => toggleScan(a.hci, !a.discovering),
    }, a.discovering ? '⟳ Scanning…' : '⟳ Scan');
    grid.appendChild(scanBtn);
    wrap.appendChild(grid);
  }
  return wrap;
}

function buildPairingGuide(a, { embedded = false } = {}) {
  const remaining = Math.max(0, Math.ceil((state.pairMode.expiresAt - Date.now()) / 1000));
  const mins = String(Math.floor(remaining / 60)).padStart(2, '0');
  const secs = String(remaining % 60).padStart(2, '0');
  const discovered = Object.values(state.devices).filter(d => isNewPairingDiscovery(d));

  const discoveredBox = el('div', { class: 'pair-discovered' },
    el('div', { class: 'card-title pair-discovered-label' }, 'Detected during pairing')
  );
  if (discovered.length === 0) {
    discoveredBox.appendChild(el('div', { class: 'pair-discovered-empty' }, 'Waiting for a new device…'));
  } else {
    for (const d of discovered.slice(0, 4)) {
      discoveredBox.appendChild(el('div', { class: 'pair-discovered-row' },
        el('span', {}, deviceIcon(d) + ' ' + deviceLabel(d)),
        d.paired ? el('span', { class: 'chip chip-paired' }, 'paired') : null
      ));
    }
  }

  return el('div', { class: `card pair-card${embedded ? ' pair-card-embedded' : ''}` },
    el('div', { class: 'card-header' },
      el('div', { class: 'pair-card-head' },
        el('span', { class: 'dot dot-green' }),
        el('span', { class: 'card-title' }, 'Pairing active'),
        el('span', { class: 'pair-timer' }, `${mins}:${secs}`)
      ),
      el('button', { type: 'button', class: 'btn btn-default btn-sm', onclick: stopPairMode }, 'Stop')
    ),
    el('div', { class: 'pair-card-body' },
      el('ol', { class: 'pair-steps' },
        el('li', {}, `${a.alias || a.name || 'Bluezard'} is visible over Bluetooth`),
        el('li', {}, 'Open Bluetooth on your phone or tablet'),
        el('li', {}, 'Select Bluezard, then use Devices to connect')
      ),
      discoveredBox
    )
  );
}

function makeToggle(label, active, colorClass, onClick) {
  const cls = `toggle-btn${active ? ` active ${colorClass}` : ''}`;
  const btn = el('button', { class: cls, onclick: onClick },
    el('span', {}, label),
    el('span', { class: 'pill' })
  );
  return btn;
}

// ---------------------------------------------------------------------------
// Device rendering
// ---------------------------------------------------------------------------

const ICONS = {
  phone:    '📱',
  computer: '💻',
  audio:    '🎵',
  default:  '🔷',
};

function deviceIcon(d) {
  if (d.a2dp) return '🎵';
  const ic = (d.icon || '').toLowerCase();
  if (ic.includes('phone'))   return ICONS.phone;
  if (ic.includes('computer') || ic.includes('laptop')) return ICONS.computer;
  return ICONS.default;
}

function deviceLabel(d) {
  return d.alias || d.name || d.address;
}

function renderA2dpStatus(refreshDashboard = true) {
  const a2dpEl = $('#a2dp-status');
  if (!a2dpEl) return;
  const a2dpConnected = Object.values(state.devices).filter(d => d.connected && d.a2dp);
  syncVolumePollers(new Set(a2dpConnected.map(d => d.address)));
  renderPlayerBar();
  if (refreshDashboard) renderMainDashboard();
  syncStreamMetricsPoll(a2dpConnected.map(d => d.address));
  if (a2dpConnected.length === 0) {
    const knownAudio = Object.values(state.devices).filter(d => d.a2dp || d.trusted || d.paired).length;
    a2dpEl.innerHTML = knownAudio
      ? '<div class="empty now-playing-empty">No audio source connected</div>'
      : '<div class="empty now-playing-empty">Pair a phone or tablet to start playback</div>';
    return;
  }
  a2dpEl.innerHTML = '';
  for (const d of a2dpConnected) {
    a2dpEl.appendChild(buildNowPlayingItem(d));
  }
}

function buildNowPlayingItem(d) {
  const wrap = el('div', { class: 'now-playing-item' });

  const status = d.player_status || 'ready';
  const deviceLink = el('button', {
    type: 'button',
    class: 'now-playing-device-link',
    onclick: () => openDeviceDetails(d.address),
  }, deviceIcon(d) + ' ' + deviceLabel(d));
  const header = el('div', { class: 'now-playing-header' },
    el('div', { class: 'now-playing-device-block' }, deviceLink),
    el('span', { class: `now-playing-status status-${status}` }, status),
  );
  wrap.appendChild(header);

  if (d.track && (d.track.title || d.track.artist)) {
    const trackRow = el('div', { class: `now-playing-track-row${d.track.artwork ? ' has-artwork' : ''}` });

    if (d.track.artwork) {
      trackRow.appendChild(el('div', { class: 'track-artwork-frame' }, el('img', {
        class: 'track-artwork',
        src: d.track.artwork,
        alt: 'Album art',
      })));
    } else {
      trackRow.appendChild(el('div', { class: 'idle-artwork' }, '♪'));
    }

    const trackText = el('div', { class: 'now-playing-track' });
    if (d.track.title)  trackText.appendChild(el('div', { class: 'track-title' }, d.track.title));
    if (d.track.artist || d.track.album) {
      const sub = [d.track.artist, d.track.album].filter(Boolean).join(' · ');
      trackText.appendChild(el('div', { class: 'track-sub' }, sub));
    }
    trackRow.appendChild(trackText);
    wrap.appendChild(trackRow);
  } else {
    wrap.appendChild(el('div', { class: 'now-playing-idle' },
      el('div', { class: 'idle-artwork' }, '♪'),
      el('div', { class: 'now-playing-track' },
        el('div', { class: 'track-title' }, 'Ready for audio'),
        el('div', { class: 'track-sub' }, 'Connected, waiting for playback metadata')
      )
    ));
  }

  wrap.appendChild(buildStreamMetricsRow(d));
  return wrap;
}

// ---------------------------------------------------------------------------
// Bottom player bar
// ---------------------------------------------------------------------------

let _playerBarBound = false;

const PLAYER_ART_PLACEHOLDER = `<svg class="player-art-placeholder" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" aria-hidden="true"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></svg>`;

const PLAYER_ICON_PLAY = `<svg class="player-icon" width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><polygon points="5 3 19 12 5 21 5 3"/></svg>`;

const PLAYER_ICON_PAUSE = `<svg class="player-icon" width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true"><rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/></svg>`;

function setPlayerToggleIcon(playing) {
  const btn = $('#player-toggle');
  if (!btn) return;
  btn.innerHTML = playing ? PLAYER_ICON_PAUSE : PLAYER_ICON_PLAY;
  btn.title = playing ? 'Pause' : 'Play';
  btn.setAttribute('aria-label', playing ? 'Pause' : 'Play');
}

function setPlayerArtPlaceholder(artEl) {
  if (!artEl) return;
  artEl.innerHTML = PLAYER_ART_PLACEHOLDER;
}

function ensurePlayerBarHandlers() {
  if (_playerBarBound) return;
  const bar = $('#player-bar');
  if (!bar) return;

  const prevBtn = $('#player-prev');
  const nextBtn = $('#player-next');
  const toggleBtn = $('#player-toggle');
  const volSlider = $('#player-vol');
  const volLabel = $('#player-vol-label');

  const currentDevice = () => getPrimaryA2dpDevice();
  const media = action => {
    const d = currentDevice();
    if (!d) return;
    api('POST', `/api/devices/${d.address}/media/${action}`).catch(e => toast(e.message, 'error'));
  };

  prevBtn?.addEventListener('click', () => media('previous'));
  nextBtn?.addEventListener('click', () => media('next'));
  toggleBtn?.addEventListener('click', () => {
    const d = currentDevice();
    if (!d) return;
    const st = d.player_status || 'ready';
    media(st === 'playing' ? 'pause' : 'play');
  });

  // Volume (debounced)
  let _vd = null;
  volSlider?.addEventListener('input', () => {
    if (!volLabel) return;
    volLabel.textContent = volSlider.value + '%';
    clearTimeout(_vd);
    _vd = setTimeout(() => {
      const d = currentDevice();
      if (!d) return;
      const vol = parseInt(volSlider.value);
      _volumeCache[d.address] = vol;
      api('POST', `/api/devices/${d.address}/volume`, { volume: vol }).catch(e => toast(e.message, 'error'));
    }, 200);
  });

  bar.querySelector('.player-meta')?.addEventListener('click', () => {
    if (!getPrimaryA2dpDevice()) setTab('devices');
  });

  _playerBarBound = true;
}

function getPrimaryA2dpDevice() {
  const list = Object.values(state.devices).filter(d => d.connected && d.a2dp);
  if (list.length === 0) return null;
  const score = s => (s === 'playing' ? 3 : s === 'paused' ? 2 : 1);
  return [...list].sort((a, b) => score(b.player_status) - score(a.player_status))[0];
}

function setPlayerBarControlsEnabled(enabled) {
  for (const id of ['player-prev', 'player-toggle', 'player-next', 'player-vol']) {
    const node = $(`#${id}`);
    if (node) node.disabled = !enabled;
  }
}

function renderPlayerBar() {
  const bar = $('#player-bar');
  if (!bar) return;
  ensurePlayerBarHandlers();

  const titleEl = $('#player-title');
  const subEl = $('#player-sub');
  const artEl = $('#player-art');
  const volSlider = $('#player-vol');
  const volLabel = $('#player-vol-label');

  const d = getPrimaryA2dpDevice();
  if (!d) {
    bar.classList.add('player-bar--idle');

    const knownAudio = Object.values(state.devices).some(x => x.a2dp || x.trusted || x.paired);
    if (titleEl) titleEl.textContent = 'Not playing';
    if (subEl) {
      subEl.textContent = knownAudio
        ? 'Connect a phone or tablet to start playback'
        : 'Pair a device from Devices';
    }
    setPlayerArtPlaceholder(artEl);
    setPlayerToggleIcon(false);
    if (volSlider) volSlider.value = '80';
    if (volLabel) volLabel.textContent = '—';
    setPlayerBarControlsEnabled(false);
    return;
  }

  bar.classList.remove('player-bar--idle');
  setPlayerBarControlsEnabled(true);

  const status = d.player_status || 'ready';
  setPlayerToggleIcon(status === 'playing');

  const title = d.track?.title || deviceLabel(d);
  const sub = d.track?.artist
    ? [d.track.artist, d.track.album].filter(Boolean).join(' · ')
    : d.address;
  if (titleEl) titleEl.textContent = title;
  if (subEl) subEl.textContent = sub;

  if (artEl) {
    artEl.innerHTML = '';
    if (d.track?.artwork) {
      artEl.appendChild(el('img', { src: d.track.artwork, alt: 'Album art' }));
    } else {
      setPlayerArtPlaceholder(artEl);
    }
  }

  const cachedVol = _volumeCache[d.address] ?? 80;
  if (volSlider) volSlider.value = String(cachedVol);
  if (volLabel) volLabel.textContent = cachedVol + '%';
  startVolumePoller(d.address, volSlider, volLabel);
}

function openDeviceDetailSheet() {
  $('#device-detail-sheet')?.classList.add('open');
}

function closeDeviceDetailSheet() {
  $('#device-detail-sheet')?.classList.remove('open');
}

function openDeviceDetails(address) {
  if (!address) return;
  selectDevice(address);
  if (!isMobileViewport()) setTab('devices');
}

function selectDevice(address) {
  state.selectedDeviceAddress = address;
  renderDeviceDetail();
  for (const node of $$('.history-row[data-addr]')) {
    node.classList.toggle('is-selected', node.dataset.addr === address);
  }
  if (isMobileViewport() && address) openDeviceDetailSheet();
  else closeDeviceDetailSheet();
}

function ensureDeviceSelection(devices) {
  const addrs = new Set(devices.map(d => d.address));
  if (state.selectedDeviceAddress && addrs.has(state.selectedDeviceAddress)) return;
  const connected = devices.filter(d => d.connected);
  state.selectedDeviceAddress = connected[0]?.address || devices.find(d => d.paired || d.trusted)?.address || devices[0]?.address || null;
}

function deviceKindLabel(d) {
  if (d.a2dp) return 'A2DP audio';
  const ic = (d.icon || '').toLowerCase();
  if (ic.includes('phone')) return 'Phone';
  if (ic.includes('computer') || ic.includes('laptop')) return 'Computer';
  return 'Bluetooth device';
}

function formatLastSeen(ts) {
  if (ts == null || ts === '') return 'Never';
  const seconds = Number(ts);
  if (!Number.isFinite(seconds) || seconds <= 0) return 'Never';
  const rel = formatRelativeTime(seconds);
  if (rel === 'just now') return 'Just now';
  return rel.charAt(0).toUpperCase() + rel.slice(1);
}

function buildHistoryActions(d) {
  const wrap = el('div', { class: 'history-actions' });

  if (!d.paired) {
    wrap.appendChild(el('button', {
      type: 'button',
      class: 'action-link',
      onclick(e) { withBtn(e.target, api('POST', `/api/devices/${d.address}/pair`)); },
    }, 'Pair'));
  } else if (!d.connected) {
    wrap.appendChild(el('button', {
      type: 'button',
      class: 'action-link',
      onclick(e) { withBtn(e.target, api('POST', `/api/devices/${d.address}/connect`)); },
    }, 'Connect'));
  } else {
    wrap.appendChild(el('button', {
      type: 'button',
      class: 'action-link',
      async onclick(e) {
        const ok = await confirmAction({
          title: 'Disconnect device',
          message: `Disconnect ${deviceLabel(d)}?`,
          detail: 'Current playback from this source will stop immediately.',
          confirmLabel: 'Disconnect',
          danger: false,
        });
        if (ok) withBtn(e.currentTarget, api('POST', `/api/devices/${d.address}/disconnect`));
      },
    }, 'Disconnect'));
  }

  wrap.appendChild(el('button', {
    type: 'button',
    class: 'action-link action-link-danger',
    async onclick(e) {
      const ok = await confirmAction({
        title: 'Remove device',
        message: `Remove ${deviceLabel(d)}?`,
        detail: `This forgets ${d.address}. You may need to pair it again before it can reconnect.`,
        confirmLabel: 'Remove',
      });
      if (ok) withBtn(e.currentTarget, api('DELETE', `/api/devices/${d.address}`));
    },
  }, 'Forget'));

  return wrap;
}

function buildHistoryRow(d) {
  const selected = state.selectedDeviceAddress === d.address;
  const openDetails = () => selectDevice(d.address);
  const main = el('div', {
    class: 'history-row-main',
    role: 'button',
    tabindex: '0',
    onclick: openDetails,
    onkeydown(e) {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        openDetails();
      }
    },
  },
    el('div', { class: 'history-name-cell' },
      el('span', { class: 'history-icon' }, deviceIcon(d)),
      el('div', { class: 'history-name-block' },
        el('span', { class: `history-name${state.lastPairedAddress === d.address ? ' device-name-highlight' : ''}` }, deviceLabel(d)),
        el('span', { class: 'history-sub' }, deviceKindLabel(d))
      )
    ),
    el('span', { class: 'history-seen' }, d.connected ? 'Connected' : formatLastSeen(d.last_seen))
  );
  const row = el('div', {
    class: `history-row${selected ? ' is-selected' : ''}${d.connected ? ' history-row-connected' : ''}`,
    'data-addr': d.address,
  }, main, buildHistoryActions(d));
  row.querySelectorAll('.history-actions button').forEach(btn => {
    btn.addEventListener('click', e => e.stopPropagation());
  });
  return row;
}

function renderDevicesControls() {
  renderPairArea($('#devices-pair-area'), { context: 'devices' });

  const container = $('#devices-controls');
  if (!container) return;
  container.innerHTML = '';

  const hci = Object.keys(state.adapters)[0];
  if (hci && !state.pairMode) {
    container.appendChild(el('button', {
      type: 'button',
      class: 'btn btn-primary btn-block devices-pair-btn',
      onclick: () => startPairMode(hci),
    }, 'Pair new device'));
  }
}

function buildDeviceDetailContent(d) {
  const wrap = el('div', { class: 'device-detail-inner' });
  const status = d.connected ? 'connected' : (d.paired ? 'paired' : 'available');
  const statusClass = d.connected ? 'chip-connected' : (d.paired ? 'chip-paired' : 'chip-rssi');

  wrap.appendChild(el('div', { class: 'detail-head' },
    el('div', { class: 'detail-icon-wrap' }, el('span', { class: 'detail-icon' }, deviceIcon(d))),
    el('div', { class: 'detail-head-text' },
      el('div', { class: 'detail-name-row' },
        el('div', { class: 'detail-name' }, deviceLabel(d)),
        el('button', {
          type: 'button',
          class: 'detail-rename-btn',
          title: 'Rename device',
          'aria-label': 'Rename device',
          html: RENAME_ICON,
          onclick: () => openDeviceRenameDialog(d),
        })
      ),
      el('span', { class: `chip ${statusClass}` }, status)
    )
  ));

  const specs = el('dl', { class: 'detail-specs' });
  const addSpec = (label, value) => {
    if (!value) return;
    specs.appendChild(el('dt', {}, label));
    specs.appendChild(el('dd', {}, value));
  };
  addSpec('MAC address', d.address);
  addSpec('Protocol', d.a2dp ? 'A2DP / AVRCP' : 'Bluetooth');
  const activeCodec = _streamMetrics[d.address]?.codec;
  if (activeCodec) addSpec('Codec', activeCodec);
  addSpec('Paired', d.paired ? 'Yes' : 'No');
  addSpec('Trusted', d.trusted ? 'Yes' : 'No');
  if (d.rssi != null) addSpec('Signal', `${d.rssi} dBm`);
  if (d.player_status) addSpec('Player', d.player_status);
  addSpec('Last seen', d.connected ? 'Now' : formatLastSeen(d.last_seen));
  if (d.track?.title) addSpec('Now playing', d.track.title);
  wrap.appendChild(specs);

  wrap.appendChild(el('div', { class: 'detail-actions' }, ...buildHistoryActions(d).children));

  const sel = buildOutputSelector(d);
  if (sel) {
    wrap.appendChild(el('div', { class: 'detail-output' },
      el('span', { class: 'detail-output-label' }, 'Output'),
      sel
    ));
  } else if (_outputs && !_outputs.cards.length) {
    wrap.appendChild(el('div', { class: 'detail-output detail-output-empty' },
      el('span', { class: 'detail-output-label' }, 'Output'),
      el('span', { class: 'detail-output-value' }, _outputs.default_pcm || 'Default')
    ));
  }

  const devCodecs = _deviceCodecs[d.address] || [];
  if (devCodecs.length) {
    wrap.appendChild(el('div', { class: 'detail-output' },
      el('span', { class: 'detail-output-label' }, 'Codecs'),
      codecBadges(devCodecs)
    ));
  }

  return wrap;
}

async function saveDeviceAlias(address, alias) {
  await api('POST', `/api/devices/${address}/alias`, { alias });
  toast('Device renamed', 'success');
}

function renderDeviceDetail() {
  const d = state.selectedDeviceAddress ? state.devices[state.selectedDeviceAddress] : null;
  const targets = [
    { node: $('#device-detail'), empty: 'Select a device from the list' },
    { node: $('#device-detail-sheet-body'), empty: '' },
  ];

  for (const { node, empty } of targets) {
    if (!node) continue;
    node.innerHTML = '';
    if (!d) {
      if (empty) node.innerHTML = `<div class="empty compact-empty">${empty}</div>`;
      continue;
    }
    node.appendChild(buildDeviceDetailContent(d));
  }

  if (d?.connected && d?.a2dp && _deviceCodecs[d.address] === undefined) {
    _deviceCodecs[d.address] = [];
    api('GET', `/api/devices/${encodeURIComponent(d.address)}/codecs`)
      .then(r => {
        _deviceCodecs[d.address] = r.codecs || [];
        if (_deviceCodecs[d.address].length) renderDeviceDetail();
      })
      .catch(() => {});
  }
}

let _deviceSort = { col: 'status', dir: 1 };

function sortDevices(all) {
  return [...all].sort((a, b) => {
    const { col, dir } = _deviceSort;
    let cmp = 0;
    if (col === 'name') {
      cmp = deviceLabel(a).localeCompare(deviceLabel(b));
    } else {
      if (a.connected !== b.connected) cmp = a.connected ? -1 : 1;
      else if ((a.paired || a.trusted) !== (b.paired || b.trusted))
        cmp = (a.paired || a.trusted) ? -1 : 1;
      else cmp = (b.last_seen || 0) - (a.last_seen || 0);
    }
    return cmp * dir;
  });
}

function initDeviceSortHeaders() {
  const setSort = (col) => {
    if (_deviceSort.col === col) _deviceSort.dir *= -1;
    else _deviceSort = { col, dir: 1 };
    renderDevices();
  };
  $('#sort-name')?.addEventListener('click', () => setSort('name'));
  $('#sort-status')?.addEventListener('click', () => setSort('status'));
}

function updateSortArrows() {
  const arrow = (col) => _deviceSort.col === col ? (_deviceSort.dir === 1 ? ' ▲' : ' ▼') : '';
  const nameBtn = $('#sort-name');
  const statusBtn = $('#sort-status');
  if (nameBtn) nameBtn.textContent = 'Device' + arrow('name');
  if (statusBtn) statusBtn.textContent = 'Last seen' + arrow('status');
}

function renderDevices() {
  renderA2dpStatus();
  renderDevicesControls();

  const all = Object.values(state.devices);
  ensureDeviceSelection(all);

  const listEl = $('#device-list');
  updateSortArrows();
  if (listEl) {
    if (all.length === 0) {
      listEl.innerHTML = '<div class="empty compact-empty">No devices found — use System Controls to pair</div>';
    } else {
      listEl.innerHTML = '';
      for (const d of sortDevices(all)) listEl.appendChild(buildHistoryRow(d));
    }
  }

  renderDeviceDetail();
  renderSystem();
}

function updateDeviceItem(d) {
  renderA2dpStatus();
  renderAdapters();
  renderDevices();
}

// ---------------------------------------------------------------------------
// Tabs
// ---------------------------------------------------------------------------

const TAB_LABELS = { main: 'Dashboard', devices: 'Devices', settings: 'Settings' };

function openSidebar() {
  document.body.classList.add('sidebar-open');
  $('#sidebar-backdrop')?.setAttribute('aria-hidden', 'false');
  const btn = $('#sidebar-toggle');
  btn?.setAttribute('aria-expanded', 'true');
  btn?.setAttribute('aria-label', 'Close menu');
}

function closeSidebar() {
  document.body.classList.remove('sidebar-open');
  $('#sidebar-backdrop')?.setAttribute('aria-hidden', 'true');
  const btn = $('#sidebar-toggle');
  btn?.setAttribute('aria-expanded', 'false');
  btn?.setAttribute('aria-label', 'Open menu');
}

function toggleSidebar() {
  if (document.body.classList.contains('sidebar-open')) closeSidebar();
  else openSidebar();
}

function setTab(tab) {
  state.activeTab = tab;
  closeDeviceDetailSheet();
  closeSidebar();
  for (const name of ['main', 'devices', 'settings']) {
    const active = tab === name;
    $(`#tab-${name}`)?.classList.toggle('nav-active', active);
    $(`#tab-${name}`)?.setAttribute('aria-selected', String(active));
    $(`#panel-${name}`)?.classList.toggle('hidden', !active);
    $(`#panel-${name}`)?.classList.toggle('tab-panel-active', active);
  }
  const title = $('#page-title');
  if (title) title.textContent = TAB_LABELS[tab] || tab;
  if (tab === 'main') renderMainDashboard();
  if (tab === 'devices') renderDevices();
  if (tab === 'settings' && state.advancedMode) loadPlayers();
  renderSettings();
  renderSystem();
}

// ---------------------------------------------------------------------------
// Settings rendering
// ---------------------------------------------------------------------------

let _codecSettings = null;      // null = not fetched, false = fetching, object = loaded

async function loadCodecSettings() {
  if (_codecSettings === false) return;
  _codecSettings = false;
  try {
    _codecSettings = await api('GET', '/api/stream/codecs');
  } catch {
    _codecSettings = null;
  }
  renderSettings();
}

function buildCodecCheckboxes() {
  if (!_codecSettings) return null;
  const { supported, configured } = _codecSettings;
  const wrap = el('div', { class: 'codec-checkboxes' });
  supported.forEach(codec => {
    const isSbc = codec === 'SBC';
    const checked = configured.includes(codec);
    const label = el('label', { class: `codec-checkbox-label${isSbc ? ' codec-checkbox-locked' : ''}` });
    const cb = el('input', { type: 'checkbox' });
    cb.checked = checked;
    cb.disabled = isSbc;
    cb.dataset.codec = codec;
    label.appendChild(cb);
    label.appendChild(document.createTextNode(codec));
    wrap.appendChild(label);
  });
  const btn = el('button', { type: 'button', class: 'btn btn-default btn-sm' }, 'Apply');
  btn.addEventListener('click', async () => {
    const selected = [...wrap.querySelectorAll('input[type=checkbox]')]
      .filter(cb => cb.checked)
      .map(cb => cb.dataset.codec);
    btn.disabled = true;
    btn.textContent = 'Applying…';
    try {
      await api('POST', '/api/settings/codecs', { codecs: selected });
      _codecSettings = null;
      toast('Codecs updated — bluealsa restarted', 'success');
      await loadCodecSettings();
    } catch (e) {
      toast('Failed to update codecs', 'error');
    } finally {
      btn.disabled = false;
      btn.textContent = 'Apply';
    }
  });
  wrap.appendChild(btn);
  return wrap;
}

function renderSettings() {
  const container = $('#settings-container');
  if (container) {
    container.innerHTML = '';
    container.appendChild(settingRow(
      'One device at a time',
      'Disconnects other audio sources when a new A2DP player appears.',
      buildExclusiveSinkToggle()
    ));

    if (_codecSettings === null || _codecSettings === false) loadCodecSettings();
    const codecControl = buildCodecCheckboxes();
    if (codecControl) {
      container.appendChild(settingRow(
        'Bluetooth codecs',
        'Codecs offered to connecting devices. SBC is always enabled.',
        codecControl
      ));
    }

    const defaultOutput = _outputs?.default_pcm || 'no default PCM';
    const outputCount = _outputs?.cards?.length ?? 0;
    container.appendChild(settingRow(
      'Default output',
      `${defaultOutput}${outputCount ? ` · ${outputCount} output${outputCount > 1 ? 's' : ''} detected` : ''}`,
      buildDefaultOutputSelector()
    ));
    container.appendChild(settingRow(
      'Advanced',
      'Shows adapter controls, output routing, players, and live events on this page.',
      buildAdvancedModeToggle()
    ));
  }

  $('#outputs-card')?.classList.toggle('hidden', !state.advancedMode);
  $('#system-card')?.classList.toggle('hidden', !state.advancedMode);
  $('#adapter-advanced-card')?.classList.toggle('hidden', !state.advancedMode);
  $('#players-card')?.classList.toggle('hidden', !state.advancedMode);

  const eventsCard = $('#events-card');
  if (eventsCard) eventsCard.style.display = state.advancedMode ? '' : 'none';
  renderOutputs();
  renderSystem();
}

function settingRow(title, detail, control, mono = false) {
  return el('div', { class: 'settings-row' },
    el('div', { class: 'settings-label' },
      el('div', { class: 'settings-title' }, title),
      detail ? el('div', { class: `settings-detail${mono ? ' mono' : ''}` }, detail) : null
    ),
    control ? el('div', { class: 'settings-control' }, control) : null
  );
}

function buildAdvancedModeToggle() {
  const label = el('label', { class: 'settings-toggle' });
  const checkbox = el('input', { type: 'checkbox' });
  checkbox.checked = state.advancedMode;
  checkbox.addEventListener('change', () => {
    state.advancedMode = checkbox.checked;
    localStorage.setItem('bluezard_advanced', String(state.advancedMode));
    renderSettings();
    renderAdapters();
    if (state.advancedMode) loadPlayers();
  });
  label.appendChild(checkbox);
  return label;
}

// ---------------------------------------------------------------------------
// Player rendering
// ---------------------------------------------------------------------------

async function loadPlayers() {
  const container = $('#players-container');
  if (container && state.advancedMode) container.innerHTML = '<div class="empty">Loading…</div>';
  try {
    const data = await api('GET', '/api/players');
    state.players = data.players || [];
    renderPlayers();
    renderSystem();
    renderMainDashboard();
  } catch (e) {
    if (container) container.innerHTML = `<div class="empty empty-error">${e.message}</div>`;
  }
}

function renderPlayers() {
  const container = $('#players-container');
  if (!container) return;
  if (!state.advancedMode) {
    container.innerHTML = '';
    return;
  }
  if (state.players.length === 0) {
    container.innerHTML = '<div class="empty">No managed players</div>';
    return;
  }

  container.innerHTML = '';
  for (const player of state.players) {
    const status = player.running ? 'running' : (player.active ? 'waiting' : 'stopped');
    const statusClass = player.running ? 'chip-connected' : (player.active ? 'chip-trusted' : 'chip-rssi');
    const meta = [
      player.pid ? `pid ${player.pid}` : null,
      player.pcm ? `pcm ${player.pcm}` : 'default PCM',
      player.restart_count ? `${player.restart_count} restart${player.restart_count > 1 ? 's' : ''}` : null,
    ].filter(Boolean).join(' · ');

    container.appendChild(el('div', { class: 'player-row' },
      el('div', { class: 'player-main' },
        el('div', { class: 'player-address' }, player.address),
        el('div', { class: 'player-meta' }, meta)
      ),
      el('span', { class: `chip ${statusClass}` }, status)
    ));
  }
  renderMainDashboard();
}

// ---------------------------------------------------------------------------
// Outputs and system summaries
// ---------------------------------------------------------------------------

function renderOutputs() {
  const container = $('#outputs-container');
  if (!container) return;
  if (!state.advancedMode) {
    container.innerHTML = '';
    return;
  }
  if (!_outputs) {
    container.innerHTML = '<div class="empty">Loading…</div>';
    return;
  }

  container.innerHTML = '';
  const assignments = _outputs.assignments || {};
  const cards = _outputs.cards || [];

  container.appendChild(infoRow('Default PCM', _outputs.default_pcm || 'system default', null, true));
  container.appendChild(infoRow('Detected outputs', String(cards.length)));

  if (cards.length > 0) {
    const list = el('div', { class: 'output-card-list' });
    for (const card of cards) {
      list.appendChild(el('div', { class: 'output-card-row' },
        el('div', { class: 'output-card-name' }, card.description || card.pcm),
        el('div', { class: 'output-card-pcm' }, card.pcm)
      ));
    }
    container.appendChild(list);
  }

  const assigned = Object.entries(assignments);
  if (assigned.length === 0) {
    container.appendChild(el('div', { class: 'empty compact-empty' }, 'No per-device output overrides'));
    return;
  }

  const overrides = el('div', { class: 'output-overrides' });
  overrides.appendChild(el('div', { class: 'settings-section-title' }, 'Overrides'));
  for (const [addr, pcm] of assigned) {
    const device = state.devices[addr] || Object.values(state.devices).find(d => d.address === addr);
    overrides.appendChild(el('div', { class: 'output-override-row' },
      el('div', { class: 'settings-label' },
        el('div', { class: 'settings-title' }, device ? deviceLabel(device) : addr),
        el('div', { class: 'settings-detail mono' }, pcm)
      ),
      el('button', {
        class: 'btn btn-default',
        onclick: e => clearDeviceOutput(addr, e.currentTarget),
      }, 'Reset')
    ));
  }
  container.appendChild(overrides);
}

async function clearDeviceOutput(address, btn) {
  const device = state.devices[address] || Object.values(state.devices).find(d => d.address === address);
  const ok = await confirmAction({
    title: 'Reset output',
    message: `Reset output for ${device ? deviceLabel(device) : address}?`,
    detail: 'This device will use the default audio output.',
    confirmLabel: 'Reset',
    danger: false,
  });
  if (!ok) return;
  await withBtn(btn, api('POST', `/api/devices/${address}/output`, { pcm: '' }));
  await loadOutputs();
}

async function resetOutputRouting() {
  if (!_outputs || !Object.keys(_outputs.assignments || {}).length) {
    toast('No output overrides to reset', 'info');
    return;
  }
  const addresses = Object.keys(_outputs.assignments || {});
  const ok = await confirmAction({
    title: 'Reset output routing',
    message: `Reset ${addresses.length} output override${addresses.length > 1 ? 's' : ''}?`,
    detail: 'All devices will use the default audio output. Active players may restart as needed.',
    confirmLabel: 'Reset routing',
    danger: false,
  });
  if (!ok) return;
  try {
    await Promise.all(addresses.map(addr => api('POST', `/api/devices/${addr}/output`, { pcm: '' })));
    toast('Output routing reset', 'success');
    await loadOutputs();
  } catch (e) {
    toast(e.message, 'error');
  }
}

function renderSystem() {
  const container = $('#system-container');
  if (!container) return;
  if (!state.advancedMode) {
    container.innerHTML = '';
    return;
  }

  const adapters = Object.values(state.adapters);
  const devices = Object.values(state.devices);
  const connected = devices.filter(d => d.connected).length;
  const playersRunning = state.players.filter(p => p.running).length;

  container.innerHTML = '';
  container.appendChild(infoRow('WebSocket', state.wsReady ? 'Live' : 'Reconnecting', state.wsReady ? 'ok' : 'warn'));
  container.appendChild(infoRow('Bluetooth', serviceLabel(state.serviceHealth.bluetooth_active), state.serviceHealth.bluetooth_active ? 'ok' : 'warn'));
  container.appendChild(infoRow('BlueALSA', serviceLabel(state.serviceHealth.bluealsa_active), state.serviceHealth.bluealsa_active ? 'ok' : 'warn'));
  container.appendChild(infoRow('Adapters', String(adapters.length)));
  container.appendChild(infoRow('Devices', `${connected} connected · ${devices.length} known`));
  container.appendChild(infoRow('Players', `${playersRunning} running · ${state.players.length} managed`));
  container.appendChild(infoRow('Output overrides', String(Object.keys(_outputs?.assignments || {}).length)));
  if (state.settings.state_path) {
    container.appendChild(infoRow('Runtime state', state.settings.state_path, null, true));
  }
}

function serviceLabel(active) {
  if (active === true) return 'active';
  if (active === false) return 'inactive';
  return 'unknown';
}

function infoRow(title, detail, status = null, mono = false) {
  return el('div', { class: 'info-row' },
    el('div', { class: 'settings-label' },
      el('div', { class: 'settings-title' }, title),
      el('div', { class: `settings-detail${mono ? ' mono' : ''}` }, detail)
    ),
    status ? el('span', { class: `status-dot status-${status}` }) : null
  );
}

// ---------------------------------------------------------------------------
// Pair mode
// ---------------------------------------------------------------------------

async function startPairMode(hci) {
  if (state.pairMode) await stopPairMode();
  const knownAddresses = new Set(Object.keys(state.devices));
  const knownPairedAddresses = new Set(
    Object.values(state.devices)
      .filter(d => d.paired || d.trusted)
      .map(d => d.address)
  );
  try {
    await Promise.all([
      api('POST', `/api/adapters/${hci}/discoverable`, { enabled: true, timeout: 180 }),
      api('POST', `/api/adapters/${hci}/pairable`,     { enabled: true, timeout: 180 }),
    ]);
  } catch (e) {
    toast(e.message, 'error');
    return;
  }
  const intervalId = setInterval(() => {
    if (!state.pairMode || Date.now() >= state.pairMode.expiresAt) {
      stopPairMode();
    } else {
      renderAdapters();
      renderDevicesControls();
    }
  }, 1000);
  state.pairMode = { hci, expiresAt: Date.now() + 180_000, intervalId, knownAddresses, knownPairedAddresses };
  renderAdapters();
  renderDevicesControls();
  toast('Pairing mode active — open Bluetooth settings on your device', 'info');
}

async function stopPairMode() {
  if (!state.pairMode) return;
  const { hci, intervalId } = state.pairMode;
  clearInterval(intervalId);
  state.pairMode = null;
  try {
    await Promise.all([
      api('POST', `/api/adapters/${hci}/discoverable`, { enabled: false }),
      api('POST', `/api/adapters/${hci}/pairable`,     { enabled: false }),
    ]);
  } catch {}
  renderAdapters();
  renderDevicesControls();
}

// ---------------------------------------------------------------------------
// Adapter actions
// ---------------------------------------------------------------------------

async function togglePower(hci, powered) {
  if (!powered) {
    const ok = await confirmAction({
      title: 'Power off adapter',
      message: `Power off ${hci}?`,
      detail: 'All Bluetooth connections on this adapter will be interrupted.',
      confirmLabel: 'Power off',
    });
    if (!ok) return;
  }
  try {
    await api('POST', `/api/adapters/${hci}/power`, { powered });
    toast(`Adapter ${powered ? 'powered on' : 'powered off'}`, 'success');
  } catch (e) { toast(e.message, 'error'); }
}

async function toggleScan(hci, scanning) {
  try {
    await api('POST', `/api/adapters/${hci}/scan`, { scanning });
    toast(scanning ? 'Scanning started' : 'Scanning stopped', 'info');
  } catch (e) { toast(e.message, 'error'); }
}

async function toggleDiscoverable(hci, enabled) {
  try {
    await api('POST', `/api/adapters/${hci}/discoverable`, { enabled, timeout: 180 });
    toast(`Discoverable ${enabled ? 'on (3 min)' : 'off'}`, 'info');
  } catch (e) { toast(e.message, 'error'); }
}

async function togglePairable(hci, enabled) {
  try {
    await api('POST', `/api/adapters/${hci}/pairable`, { enabled, timeout: 180 });
    toast(`Pairable ${enabled ? 'on (3 min)' : 'off'}`, 'info');
  } catch (e) { toast(e.message, 'error'); }
}

// ---------------------------------------------------------------------------
// Event log
// ---------------------------------------------------------------------------

const MAX_LOG_ENTRIES = 200;

function addLogEntry(type, data, timestamp) {
  const logEl = $('#events-body');
  if (!logEl) return;

  const t = timestamp ? new Date(timestamp * 1000) : new Date();
  const timeStr = t.toLocaleTimeString([], { hour12: false, hour: '2-digit', minute: '2-digit', second: '2-digit' });

  const msg = eventSummary(type, data);
  const row = el('div', { class: `event-row ev-${type}` },
    el('span', { class: 'event-time' }, timeStr),
    el('span', { class: 'event-type' }, type.replace(/_/g, ' ')),
    el('span', { class: 'event-msg' }, msg)
  );

  logEl.insertBefore(row, logEl.firstChild);

  // Trim old entries
  while (logEl.children.length > MAX_LOG_ENTRIES) logEl.lastChild.remove();
}

async function clearEvents() {
  const ok = await confirmAction({
    title: 'Clear event log',
    message: 'Clear the visible live event log?',
    detail: 'This only clears the browser view. It does not delete server logs.',
    confirmLabel: 'Clear',
    danger: false,
  });
  if (ok) $('#events-body').innerHTML = '';
}

function eventSummary(type, data) {
  if (!data) return '';
  switch (type) {
    case 'device_added':    return `${data.alias || data.name || data.address} appeared`;
    case 'device_removed':  return `${data.address} removed`;
    case 'device_changed': {
      const name = data.alias || data.name || data.address;
      if (data.connected === true)  return `${name} connected`;
      if (data.connected === false) return `${name} disconnected`;
      if (data.paired === true)     return `${name} paired`;
      if (data.trusted === true)    return `${name} trusted`;
      return name;
    }
    case 'adapter_changed':
      if (data.removed) return `${data.path || data.hci} removed`;
      if (data.discovering === true)  return `${data.hci} scanning started`;
      if (data.discovering === false) return `${data.hci} scanning stopped`;
      if (data.powered === false)     return `${data.hci} powered off`;
      if (data.powered === true)      return `${data.hci} powered on`;
      return data.hci || '';
    case 'status': return 'State synchronised';
    default: return JSON.stringify(data).slice(0, 80);
  }
}

// ---------------------------------------------------------------------------
// Diagnostics modal
// ---------------------------------------------------------------------------

async function openDiagnostics() {
  const modal = $('#diag-modal');
  modal.classList.add('open');
  const body = $('#diag-modal-body');
  body.innerHTML = '<div class="empty">Loading…</div>';

  try {
    const data = await api('GET', '/api/diagnostics');

    body.innerHTML = '';

    // ALSA section
    body.appendChild(diagSection('ALSA Devices', data.alsa?.devices || ''));
    body.appendChild(diagSection('ALSA PCM', data.alsa?.pcm || ''));
    if (data.players) {
      body.appendChild(diagSection('Players', JSON.stringify(data.players, null, 2)));
    }
    if (data.state?.path) {
      body.appendChild(diagSection('Runtime State', data.state.path));
    }

    // Services
    for (const [svc, info] of Object.entries(data.services || {})) {
      const status = el('span', {
        class: info.active ? 'diag-status diag-status-active' : 'diag-status diag-status-inactive',
      }, info.active ? '● active' : '● inactive');
      const titleWrap = el('div', { class: 'diag-title' }, svc, ' ', status);
      const sec = el('div', { class: 'diag-section' }, titleWrap);
      if (info.status) sec.appendChild(el('pre', { class: 'pre-wrap' }, info.status));
      body.appendChild(sec);
    }
  } catch (e) {
    body.innerHTML = `<div class="empty empty-error">${e.message}</div>`;
  }
}

function diagSection(title, content) {
  return diagSectionHTML(title, '', content);
}

function diagSectionHTML(title, headerHtml, content) {
  const sec = el('div', { class: 'diag-section' });
  const titleEl = el('div', { class: 'diag-title' });
  titleEl.textContent = title;
  if (headerHtml) {
    const badge = el('span');
    badge.innerHTML = headerHtml;
    titleEl.appendChild(badge);
  }
  sec.appendChild(titleEl);
  if (content) sec.appendChild(el('pre', { class: 'pre-wrap' }, content));
  return sec;
}

// ---------------------------------------------------------------------------
// Volume polling (per connected A2DP device)
// ---------------------------------------------------------------------------

const _volumeCache   = {}; // address → last known volume (avoids flash on re-render)
const _volumePollers = {}; // address → intervalId
const _volumeTargets = {}; // address → [{ sliderEl, labelEl }]

function startVolumePoller(address, sliderEl, labelEl) {
  if (!address || !sliderEl || !labelEl) return;

  _volumeTargets[address] = _volumeTargets[address] || [];
  const list = _volumeTargets[address];
  if (!list.some(t => t.sliderEl === sliderEl && t.labelEl === labelEl)) {
    list.push({ sliderEl, labelEl });
  }

  if (_volumePollers[address]) return;

  _volumePollers[address] = setInterval(async () => {
    try {
      const { volume } = await api('GET', `/api/devices/${address}/volume`);
      const targets = (_volumeTargets[address] || []).filter(t => t.sliderEl?.isConnected && t.labelEl?.isConnected);
      _volumeTargets[address] = targets;
      if (volume != null) {
        _volumeCache[address] = volume;
        for (const t of targets) {
          if (parseInt(t.sliderEl.value) !== volume) t.sliderEl.value = volume;
          t.labelEl.textContent = volume + '%';
        }
      }
    } catch {}
  }, 5000);
}

function stopVolumePoller(address) {
  if (_volumePollers[address]) {
    clearInterval(_volumePollers[address]);
    delete _volumePollers[address];
  }
  delete _volumeTargets[address];
}

function syncVolumePollers(activeAddresses) {
  for (const addr of Object.keys(_volumePollers)) {
    if (!activeAddresses.has(addr)) stopVolumePoller(addr);
  }
}

// ---------------------------------------------------------------------------
// Multi-output
// ---------------------------------------------------------------------------

let _outputs = null; // cached { default_pcm, cards, assignments }

async function loadOutputs() {
  try {
    _outputs = await api('GET', '/api/outputs');
    renderSettings();
    renderOutputs();
    renderSystem();
    renderMainDashboard();
    renderDevices();
  } catch {}
}

function buildOutputSelector(d) {
  if (!_outputs || !_outputs.cards.length) return null;
  let current = (_outputs.assignments || {})[d.address] || '';
  const select = el('select', { class: 'output-select', title: 'ALSA output' });
  select.appendChild(el('option', { value: '' }, `Default (${_outputs.default_pcm || 'none'})`));
  for (const card of _outputs.cards) {
    const opt = el('option', { value: card.pcm }, `${card.description} (${card.pcm})`);
    if (card.pcm === current) opt.selected = true;
    select.appendChild(opt);
  }
  select.addEventListener('change', async () => {
    const previous = current;
    if (d.connected) {
      const ok = await confirmAction({
        title: 'Change audio output',
        message: `Change output for ${deviceLabel(d)}?`,
        detail: 'The player process for this device will restart to apply the new output.',
        confirmLabel: 'Change output',
        danger: false,
      });
      if (!ok) {
        select.value = previous;
        return;
      }
    }
    try {
      const r = await api('POST', `/api/devices/${d.address}/output`, { pcm: select.value });
      _outputs.assignments = _outputs.assignments || {};
      if (select.value) _outputs.assignments[d.address] = select.value;
      else delete _outputs.assignments[d.address];
      current = select.value;
      toast(r.message, 'info');
    } catch (e) {
      select.value = previous;
      toast(e.message, 'error');
    }
  });
  return select;
}

function buildDefaultOutputSelector() {
  if (!_outputs) return null;

  const cards = _outputs.cards || [];
  const current = _outputs.default_pcm || '';
  const select = el('select', { class: 'output-select output-select-wide', title: 'Default ALSA output' });
  select.appendChild(el('option', { value: '' }, 'No default PCM'));

  let hasCurrent = current === '';
  for (const card of cards) {
    const opt = el('option', { value: card.pcm }, `${card.description} (${card.pcm})`);
    if (card.pcm === current) {
      opt.selected = true;
      hasCurrent = true;
    }
    select.appendChild(opt);
  }
  if (!hasCurrent) {
    const opt = el('option', { value: current }, `Current (${current})`);
    opt.selected = true;
    select.appendChild(opt);
  }
  if (current === '') select.value = '';

  select.addEventListener('change', async () => {
    const previous = current;
    const pcm = select.value;
    const activeDefaultPlayers = state.players.filter(p => (p.active || p.running) && !p.override_pcm).length;
    if (activeDefaultPlayers > 0) {
      const ok = await confirmAction({
        title: 'Change default output',
        message: `Change default output for ${activeDefaultPlayers} managed player${activeDefaultPlayers > 1 ? 's' : ''}?`,
        detail: 'Players using the default output will restart to apply the new PCM.',
        confirmLabel: 'Change output',
        danger: false,
      });
      if (!ok) {
        select.value = previous;
        return;
      }
    }

    select.disabled = true;
    try {
      const r = await api('POST', '/api/settings', { default_pcm: pcm });
      _outputs.default_pcm = pcm;
      state.settings.default_pcm = pcm;
      toast(r.message, 'success');
      await loadOutputs();
      await loadPlayers();
      renderDevices();
    } catch (e) {
      select.value = previous;
      toast(e.message, 'error');
    } finally {
      select.disabled = false;
    }
  });

  return select;
}

// ---------------------------------------------------------------------------
// Exclusive sink
// ---------------------------------------------------------------------------

let _exclusiveSink = false;

async function loadExclusiveSink() {
  try {
    state.settings = await api('GET', '/api/settings');
    _exclusiveSink = state.settings.exclusive_sink;
    renderSettings();
    renderSystem();
  } catch {}
}

function buildExclusiveSinkToggle() {
  const label = el('label', { class: 'settings-toggle' });
  const checkbox = el('input', { type: 'checkbox' });
  checkbox.checked = _exclusiveSink;
  checkbox.addEventListener('change', async () => {
    _exclusiveSink = checkbox.checked;
    state.settings.exclusive_sink = _exclusiveSink;
    try {
      await api('POST', '/api/settings', { exclusive_sink: _exclusiveSink });
    } catch (e) {
      toast(e.message, 'error');
      checkbox.checked = !_exclusiveSink;
      _exclusiveSink = !_exclusiveSink;
      state.settings.exclusive_sink = _exclusiveSink;
    } finally {
      renderSettings();
      renderDevicesControls();
    }
  });
  label.appendChild(checkbox);
  label.appendChild(el('span', {}, _exclusiveSink ? 'On' : 'Off'));
  return label;
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

function formatRelativeTime(ts) {
  const diff = Math.floor((Date.now() / 1000) - ts);
  if (diff < 60)   return 'just now';
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}

// ---------------------------------------------------------------------------
// Init
// ---------------------------------------------------------------------------

document.addEventListener('DOMContentLoaded', () => {
  // Persist token from URL query param into a cookie, then clean the URL
  const urlToken = new URLSearchParams(location.search).get('bluezard_token');
  if (urlToken) {
    persistToken(urlToken);
    const clean = location.pathname + location.hash;
    history.replaceState(null, '', clean);
  } else {
    restoreTokenCookie();
  }

  initDeviceSortHeaders();
  connectWS();
  loadOutputs();
  loadExclusiveSink();
  loadPlayers();
  renderPlayerBar();
  updateSidebarStatus();

  $('#diag-modal-close')?.addEventListener('click', () => $('#diag-modal').classList.remove('open'));
  $('#diag-modal')?.addEventListener('click', e => {
    if (e.target === e.currentTarget) e.currentTarget.classList.remove('open');
  });
  $('#device-detail-sheet-close')?.addEventListener('click', closeDeviceDetailSheet);
  $('#device-detail-sheet')?.addEventListener('click', e => {
    if (e.target === e.currentTarget) closeDeviceDetailSheet();
  });
  $('#sidebar-toggle')?.addEventListener('click', toggleSidebar);
  $('#sidebar-backdrop')?.addEventListener('click', closeSidebar);
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    if (_confirmCancel) {
      _confirmCancel();
    } else if (_renameCancel) {
      _renameCancel();
    } else if ($('#device-detail-sheet')?.classList.contains('open')) {
      closeDeviceDetailSheet();
    } else if (document.body.classList.contains('sidebar-open')) {
      closeSidebar();
    } else {
      $('#diag-modal')?.classList.remove('open');
    }
  });
});
