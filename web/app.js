/* WC3 Save Backup - web interface */
'use strict';
(() => {
  const TOKEN = document.querySelector('meta[name="wc3-token"]').content;
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

  const state = {
    tab: 'dashboard', status: null, generation: null, backups: [], thisPc: null,
    recent: [], log: [], logPcs: [], settings: null, stopped: false,
    bkFilter: { q: '', kind: '', pc: '' }, logFilter: { action: '', pc: '', q: '' },
    openLog: new Set(),
  };
  const KINDS = { manual: 'Manual', auto: 'Automatic', 'pre-restore': 'Safety copy', imported: 'Imported', unknown: 'Unknown' };
  const ACTIONS = { backup: 'Backup', restore: 'Restore', delete: 'Delete', prune: 'Clean-up', import: 'Import',
    verify: 'Verify', settings: 'Settings', edit: 'Edit', startup: 'Startup', app: 'App', game: 'Game',
    play: 'Play time', export: 'Export' };
  const RESULTS = { ok: 'OK', failed: 'Failed', partial: 'Partial', warning: 'Warning', skipped: 'Skipped' };

  // ------------------------------------------------------------------ helpers
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const serial = n => '#' + String(n ?? 0).padStart(4, '0');
  const plural = (n, word, many) => `${n} ${n === 1 ? word : (many || word + 's')}`;
  const basename = p => String(p || '').split('/').pop();

  function bytes(n) {
    n = Number(n) || 0;
    const u = ['B', 'KB', 'MB', 'GB', 'TB'];
    let i = 0;
    while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
    return (i === 0 ? n : n.toFixed(n < 100 ? 1 : 0)) + ' ' + u[i];
  }
  const toDate = v => (v == null || v === '') ? null : new Date(typeof v === 'number' ? v * 1000 : v);
  function fmtDate(v) {
    const d = toDate(v);
    if (!d || isNaN(d)) return '—';
    return d.toLocaleString(undefined, { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  }
  function fmtLong(v) {
    const d = toDate(v);
    if (!d || isNaN(d)) return '—';
    return d.toLocaleString(undefined, { weekday: 'short', year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }
  function fmtSmart(v) {
    const d = toDate(v);
    if (!d || isNaN(d)) return '—';
    const t = d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
    const day = new Date(); day.setHours(0, 0, 0, 0);
    if (d >= day) return `Today ${t}`;
    const y = new Date(day); y.setDate(y.getDate() - 1);
    if (d >= y) return `Yesterday ${t}`;
    return fmtDate(v);
  }
  function rel(v) {
    const d = toDate(v);
    if (!d || isNaN(d)) return '';
    const s = (Date.now() - d.getTime()) / 1000;
    if (s < 45) return 'just now';
    const m = s / 60;
    if (m < 60) return `${Math.round(m)} min ago`;
    const h = m / 60;
    if (h < 24) return `${Math.round(h)} h ago`;
    const days = Math.round(h / 24);
    if (days < 45) return `${plural(days, 'day')} ago`;
    return fmtDate(v);
  }
  function duration(sec) {
    sec = Math.max(0, Math.round(sec));
    if (sec < 60) return `${sec} s`;
    const m = Math.round(sec / 60);
    return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
  }
  // Only touch the DOM when content really changed (keeps hover/focus and clicks stable while polling).
  const setHTML = (el, html) => { if (el && el._html !== html) { el.innerHTML = html; el._html = html; } };
  const kindBadge = k =>`<span class="badge k-${esc(k)}">${esc(KINDS[k] || k)}</span>`;
  const debounce = (fn, ms = 300) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

  // ------------------------------------------------------------------ API
  async function api(path, { method = 'GET', body, raw, headers = {} } = {}) {
    const opts = { method, headers: { 'X-Auth-Token': TOKEN, ...headers } };
    if (raw !== undefined) { opts.body = raw; opts.headers['Content-Type'] = 'application/octet-stream'; }
    else if (body !== undefined) { opts.body = JSON.stringify(body); opts.headers['Content-Type'] = 'application/json'; }
    let res;
    try { res = await fetch(path, opts); }
    catch (e) { setOffline(true); const err = new Error('The app is not running.'); err.offline = true; throw err; }
    setOffline(false);
    let data = null;
    try { data = await res.json(); } catch (e) { /* not JSON */ }
    if (!res.ok || !data || data.ok === false) {
      const err = new Error((data && data.error) || `Request failed (HTTP ${res.status})`);
      err.code = data && data.code; err.status = res.status;
      throw err;
    }
    return data;
  }
  function setOffline(on) {
    if (state.stopped) return;
    $('#offline').hidden = !on;
  }

  // ------------------------------------------------------------------ UI primitives
  function toast(html, type = 'info', ms = 5500) {
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    el.innerHTML = html;
    $('#toasts').append(el);
    setTimeout(() => el.remove(), ms);
  }
  const busyDlg = $('#busy');
  busyDlg.addEventListener('cancel', e => e.preventDefault());
  let busyCount = 0;
  async function busy(label, fn) {
    busyCount++;
    $('#busy-text').textContent = label;
    if (!busyDlg.open) busyDlg.showModal();
    try { return await fn(); }
    finally { if (--busyCount === 0 && busyDlg.open) busyDlg.close(); }
  }
  const modal = $('#modal');
  modal.addEventListener('click', e => { if (e.target === modal) modal.close(); });
  function openModal(html, wide = false) {
    const body = $('#modal-body');
    body.onchange = null;
    body._update = null;
    body.innerHTML = html;
    modal.classList.toggle('wide', wide);
    if (!modal.open) modal.showModal();
    const first = $('.modal-content', modal);
    if (first) first.scrollTop = 0;
  }
  const closeModal = () => { if (modal.open) modal.close(); };
  const head = (title, extra = '') => `<div class="modal-head"><h2 id="modal-title">${title}</h2>${extra}<button class="icon-btn" data-action="close-modal" aria-label="Close">×</button></div>`;

  function confirmBox(title, bodyHtml, okLabel = 'Confirm', danger = false) {
    return new Promise(resolve => {
      openModal(`${head(esc(title))}<div class="modal-content">${bodyHtml}</div>
        <div class="modal-foot"><button class="btn" data-confirm="no">Cancel</button>
        <button class="btn ${danger ? 'danger-solid' : 'primary'}" data-confirm="yes">${esc(okLabel)}</button></div>`);
      const done = v => { modal.removeEventListener('close', onClose); closeModal(); resolve(v); };
      const onClose = () => resolve(false);
      modal.addEventListener('close', onClose, { once: true });
      $$('[data-confirm]', modal).forEach(b => b.addEventListener('click', () => done(b.dataset.confirm === 'yes')));
    });
  }

  // ------------------------------------------------------------------ tabs
  const TABS = ['dashboard', 'backups', 'playtime', 'activity', 'settings'];
  function setTab(tab) {
    if (!TABS.includes(tab)) tab = 'dashboard';
    state.tab = tab;
    $$('.tabs a').forEach(a => {
      const on = a.dataset.tab === tab;
      a.classList.toggle('active', on);
      if (on) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
    });
    $$('.view').forEach(v => { v.hidden = v.id !== 'view-' + tab; });
    if (tab === 'backups') loadBackups();
    if (tab === 'activity') loadLog();
    if (tab === 'playtime') loadPlaytime();
    if (tab === 'settings') loadSettings();
    if (tab === 'dashboard') renderDashboard();
  }
  window.addEventListener('hashchange', () => setTab(location.hash.slice(1)));

  // ------------------------------------------------------------------ data loading
  async function refreshStatus() {
    if (state.stopped) return;
    try {
      const s = await api('/api/status');
      const changed = state.generation !== s.generation;
      state.status = s;
      state.generation = s.generation;
      if (changed) {
        await Promise.all([loadBackups(true), loadRecent()]);
        if (state.tab === 'activity') loadLog();
        if (state.tab === 'playtime') loadPlaytime();
      }
      renderChips();
      renderDashboard();
      $('#tab-count-backups').textContent = s.storage.count ? s.storage.count : '';
      $('#footer-info').textContent = `${s.app.name} v${s.app.version} · running on this PC at 127.0.0.1:${s.server.port}`;
    } catch (e) { if (!e.offline) console.warn(e); }
  }
  async function refreshAll() {
    state.generation = null;
    await refreshStatus();
    if (state.tab === 'settings') loadSettings();
  }
  async function loadBackups(quiet = false) {
    try {
      const r = await api('/api/backups');
      state.backups = r.backups;
      state.thisPc = r.this_pc;
      renderBackups();
    } catch (e) { if (!quiet && !e.offline) toast(esc(e.message), 'error'); }
  }
  async function loadRecent() {
    try { state.recent = (await api('/api/log?limit=7')).entries; renderRecent(); } catch (e) { /* ignore */ }
  }
  async function loadLog() {
    const f = state.logFilter;
    const qs = new URLSearchParams({ limit: '500', action: f.action, pc: f.pc, q: f.q });
    try {
      const r = await api('/api/log?' + qs);
      state.log = r.entries; state.logPcs = r.pcs; state.thisPc = r.this_pc;
      renderLog();
    } catch (e) { if (!e.offline) toast(esc(e.message), 'error'); }
  }
  async function loadSettings() {
    try { state.settings = await api('/api/settings'); renderSettings(); }
    catch (e) { if (!e.offline) toast(esc(e.message), 'error'); }
  }

  // ------------------------------------------------------------------ header chips
  function renderChips() {
    const s = state.status;
    if (!s) return;
    const chips = [];
    if (s.busy) chips.push(`<span class="chip info pulse"><span class="dot"></span>${esc(s.busy)}…</span>`);
    const playStart = playStartOf(s);
    if (s.game.running && s.game.running.length) {
      chips.push(`<span class="chip warn pulse"><span class="dot"></span>Playing${playStart ? ` <span class="live-timer mono" data-start="${playStart}"></span>` : ''}</span>`);
    } else chips.push('<span class="chip"><span class="dot"></span>Game closed</span>');
    if (s.auto && s.auto.enabled) chips.push('<span class="chip ok"><span class="dot"></span>Auto-backup on</span>');
    else chips.push('<span class="chip"><span class="dot"></span>Auto-backup off</span>');
    if (!s.wc3.exists) chips.push('<span class="chip danger"><span class="dot"></span>Save folder not found</span>');
    else if (s.sync.backed_up) chips.push('<span class="chip ok"><span class="dot"></span>Saves backed up</span>');
    else chips.push('<span class="chip warn"><span class="dot"></span>Not backed up yet</span>');
    setHTML($('#chips'), chips.join(''));
  }

  // ------------------------------------------------------------------ dashboard
  function latestSaveOf(accounts) {
    let best = null;
    for (const a of accounts || []) {
      if (a.latest_save && (!best || a.latest_save.mtime > best.mtime)) best = { ...a.latest_save, account: a.id };
    }
    return best;
  }
  function renderDashboard() {
    const s = state.status;
    if (!s || state.tab !== 'dashboard') return;
    const latest = s.latest_backup;
    const save = latestSaveOf(s.wc3.accounts);
    const totalSaves = s.wc3.accounts.reduce((n, a) => n + a.save_count, 0);

    // hero
    let cls, icon, title, sub, extra = '';
    if (!s.wc3.exists) {
      cls = 'danger'; icon = '!'; title = 'Warcraft III save folder not found';
      sub = `Looked in <code>${esc(s.wc3.dir)}</code>. Start the game once, or set the folder in <a href="#settings">Settings</a>.`;
    } else if (s.sync.backed_up) {
      cls = 'ok'; icon = '✓'; title = 'Your saves are backed up';
      sub = `Everything matches backup <b>${serial(s.sync.matching.serial)}</b> from ${esc(rel(s.sync.matching.created_at))}.`;
    } else if (!latest) {
      cls = 'warn'; icon = '!'; title = 'No backups yet';
      sub = 'Make your first backup now - it takes a few seconds.';
    } else {
      cls = 'warn'; icon = '●'; title = 'You have progress that isn\'t backed up';
      sub = `The last backup, <b>${serial(latest.serial)}</b>, was made ${esc(rel(latest.created_at))}.`;
      const c = s.sync.changes_vs_latest;
      if (c) {
        const parts = [];
        if (c.changed) parts.push(`${plural(c.changed, 'file')} changed`);
        if (c.new) parts.push(`${c.new} new`);
        if (c.removed) parts.push(`${c.removed} removed`);
        const names = c.paths.slice(0, 4).map(p => `<code>${esc(basename(p))}</code>`).join(', ');
        if (parts.length) extra = `<div class="changes">Since then: ${parts.join(', ')}${names ? ' — ' + names + (c.paths.length > 4 ? ', …' : '') : ''}</div>`;
      }
    }
    const saveLine = s.wc3.exists ? `<div class="save-line">
        <div><span class="k">Latest save</span><span class="v">${save ? esc(save.name) : '—'}</span></div>
        <div><span class="k">Campaign folder</span><span class="v">${save ? esc(save.folder) : '—'}</span></div>
        <div><span class="k">Saved</span><span class="v">${save ? esc(fmtSmart(save.mtime)) : '—'}</span></div>
        <div><span class="k">Saved games</span><span class="v">${totalSaves}</span></div>
        <div><span class="k">Battle.net account${s.wc3.accounts.length === 1 ? '' : 's'}</span><span class="v mono">${esc(s.wc3.accounts.map(a => a.id).join(', ') || '—')}</span></div>
      </div>` : '';
    setHTML($('#hero-status'), `<div class="state ${cls}"><span class="icon">${icon}</span><span>${title}</span></div>
      <div class="hero-sub">${sub}</div>${saveLine}${extra}`);
    setHTML($('#hero-hint'), s.game.running.length
      ? 'Warcraft III is running. Save in-game first - a backup copies what is on disk right now.'
      : (s.sync.backed_up ? 'Nothing new to back up, but you can still make a backup with a note.' : ''));
    $('#backup-btn').disabled = !s.wc3.exists || !!s.busy;
    renderGameCard(s);

    // last backup
    setHTML($('#card-last'), latest ? `<h3>Last backup</h3>
        <div class="big-number serial">${serial(latest.serial)}</div>
        <div class="muted">${esc(fmtSmart(latest.created_at))} · ${esc(rel(latest.created_at))}</div>
        <dl class="kv" style="margin-top:10px">
          <dt>Type</dt><dd>${kindBadge(latest.kind)}${latest.reason ? ` <span class="muted">${esc(latest.reason)}</span>` : ''}</dd>
          <dt>Made on</dt><dd>${esc(latest.pc?.name || '?')}${latest.pc?.id === s.pc.id ? ' <span class="badge this-pc">this PC</span>' : ''}</dd>
          <dt>Contents</dt><dd>${plural(latest.file_count, 'file')} · ${bytes(latest.zip_size)}</dd>
          ${latest.note ? `<dt>Note</dt><dd>${esc(latest.note)}</dd>` : ''}
        </dl>
        <div class="card-actions"><button class="btn small" data-action="details" data-id="${esc(latest.id)}">Details</button>
        <button class="btn small" data-action="restore" data-id="${esc(latest.id)}">Restore…</button></div>`
      : `<h3>Last backup</h3><div class="big-number">—</div><p class="muted">No backups yet.</p>`);

    // auto
    const a = s.auto || {};
    const rules = [];
    if (a.on_change) rules.push('when save files change');
    if (a.on_game_exit) rules.push('when Warcraft III closes');
    if (a.interval_minutes) rules.push(`every ${a.interval_minutes} min`);
    let autoState;
    if (!a.enabled) autoState = '<span class="muted">Turned off in Settings.</span>';
    else if (a.last_error) autoState = `<span style="color:var(--danger)">Problem: ${esc(a.last_error)}</span>`;
    else if (a.pending) {
      autoState = a.next_eta != null
        ? `Changes detected — backing up in about <b>${duration(a.next_eta)}</b>.`
        : 'Changes detected — will back up when Warcraft III closes.';
    } else autoState = 'Watching your saves. Nothing waiting.';
    setHTML($('#card-auto'), `<h3>Automatic backups</h3>
      <div class="big-number" style="color:${a.enabled ? 'var(--ok)' : 'var(--faint)'}">${a.enabled ? 'On' : 'Off'}</div>
      <div class="muted">${a.enabled ? 'Backs up ' + rules.join(', ') : 'Only manual backups'}</div>
      <p style="margin:10px 0 4px">${autoState}</p>
      <div class="muted" style="font-size:12.5px">${a.last_auto ? `Last automatic backup: ${esc(rel(a.last_auto))}. ` : ''}${s.server.startup ? 'Starts with Windows.' : 'Runs while this app is open.'}</div>
      <div class="card-actions"><a class="btn small" href="#settings">Change…</a></div>`);

    // storage
    const st = s.storage;
    setHTML($('#card-storage'), `<h3>Backup storage</h3>
      <div class="big-number">${plural(st.count, 'backup')}${st.max ? ` <span class="muted" style="font-size:14px;font-weight:500">of ${st.max} max</span>` : ''}</div>
      <div class="muted">${bytes(st.total_size)} used${st.free != null ? ` · ${bytes(st.free)} free on that drive` : ''}</div>
      <p class="mono" style="margin:10px 0 0;overflow-wrap:anywhere;font-size:12px">${esc(st.dir)}</p>
      ${st.pcs.length > 1 ? `<div class="muted" style="font-size:12.5px;margin-top:4px">Backups from: ${esc(st.pcs.join(', '))}</div>` : ''}
      ${st.broken ? `<div style="color:var(--danger);margin-top:6px">${plural(st.broken, 'damaged archive')} in this folder — see Backups.</div>` : ''}
      <div class="card-actions"><button class="btn small" data-action="open-folder" data-which="backups">Open folder</button>
      <a class="btn small ghost" href="#backups">All backups</a></div>`);

    // this PC
    setHTML($('#card-pc'), `<h3>This PC</h3>
      <dl class="kv">
        <dt>Computer</dt><dd><b>${esc(s.pc.name)}</b></dd>
        <dt>Windows user</dt><dd>${esc(s.pc.user)}</dd>
        <dt>PC ID</dt><dd class="mono">${esc(s.pc.id)}</dd>
        <dt>System</dt><dd>${esc(s.pc.os)}</dd>
        <dt>Game version</dt><dd>${esc(s.game.version || 'unknown')}</dd>
        <dt>Game install</dt><dd class="mono" style="font-size:12px">${esc(s.game.install_dir || 'not found')}</dd>
        <dt>Save folder</dt><dd class="mono" style="font-size:12px">${esc(s.wc3.dir)}</dd>
      </dl>
      <div class="card-actions"><button class="btn small" data-action="open-folder" data-which="wc3" ${s.wc3.exists ? '' : 'disabled'}>Open save folder</button></div>`);
    renderRecent();
  }
  function renderRecent() {
    const el = $('#card-recent');
    if (!el) return;
    const items = state.recent.map(e => `<li><span class="when" title="${esc(fmtLong(e.ts))}">${esc(rel(e.ts))}</span>
      <span class="msg">${resultDot(e)} ${esc(e.message)}${e.pc?.id && e.pc.id !== state.status?.pc.id ? ` <span class="muted">· ${esc(e.pc.name)}</span>` : ''}</span></li>`).join('');
    setHTML(el, `<h3>Recent activity</h3>${items ? `<ul class="recent">${items}</ul>` : '<p class="muted">Nothing yet.</p>'}
      <div class="card-actions"><a class="btn small ghost" href="#activity">Full activity log →</a></div>`);
  }
  const resultDot = e => {
    const color = e.result === 'ok' ? 'var(--ok)' : (e.result === 'failed' ? 'var(--danger)' : 'var(--warn)');
    return `<span aria-hidden="true" style="color:${color}">●</span>`;
  };

  // ------------------------------------------------------------------ backups list
  function renderBackups() {
    const sel = $('#bk-pc');
    const pcs = new Map();
    state.backups.forEach(b => { if (b.pc && b.pc.id) pcs.set(b.pc.id, b.pc.name); });
    const cur = state.bkFilter.pc;
    sel.innerHTML = '<option value="">All PCs</option>' + [...pcs].map(([id, name]) =>
      `<option value="${esc(id)}" ${id === cur ? 'selected' : ''}>${esc(name)}${id === state.thisPc ? ' (this PC)' : ''}</option>`).join('');
    $('#tab-count-backups').textContent = state.backups.filter(b => !b.broken).length || '';

    const f = state.bkFilter, q = f.q.trim().toLowerCase();
    const list = state.backups.filter(b => {
      if (f.kind && b.kind !== f.kind) return false;
      if (f.pc && (b.pc || {}).id !== f.pc) return false;
      if (q) {
        const hay = [serial(b.serial), b.id, b.note, b.reason, b.file, b.pc?.name, b.pc?.user, b.latest_save?.name, KINDS[b.kind]].join(' ').toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
    const box = $('#backups-list');
    if (!state.backups.length) {
      box.innerHTML = `<div class="card empty"><b>No backups yet</b>Your first backup takes a few seconds.<div class="card-actions" style="justify-content:center">
        <button class="btn primary" data-action="backup-now">Back up now</button></div></div>`;
      return;
    }
    if (!list.length) { box.innerHTML = '<div class="card empty"><b>No matches</b>Try a different search or filter.</div>'; return; }
    box.innerHTML = `<div class="table-wrap"><table class="table">
      <thead><tr><th>Backup</th><th>Created</th><th>Type</th><th>PC</th><th>Note / latest save</th><th class="num">Size</th><th></th></tr></thead>
      <tbody>${list.map(rowHtml).join('')}</tbody></table></div>`;
  }
  function rowHtml(b) {
    if (b.broken) {
      return `<tr class="row-broken"><td><span class="serial">?</span></td><td class="nowrap">${esc(fmtSmart(b.created_at))}</td>
        <td colspan="4"><b>Damaged or unknown archive:</b> <span class="mono">${esc(b.file)}</span><span class="sub">${esc(b.error)}</span></td>
        <td class="actions"><button class="btn small danger" data-action="delete" data-id="${esc(b.id)}">Delete</button></td></tr>`;
    }
    const mine = b.pc?.id === state.thisPc;
    return `<tr class="clickable" data-action="details" data-id="${esc(b.id)}">
      <td><span class="serial">${serial(b.serial)}</span>${b.pinned ? ' <span class="pin" title="Pinned - never removed automatically">★</span>' : ''}<span class="sub mono">${esc(b.id)}</span></td>
      <td class="nowrap">${esc(fmtSmart(b.created_at))}<span class="sub">${esc(rel(b.created_at))}</span></td>
      <td>${kindBadge(b.kind)}${b.reason ? `<span class="sub">${esc(b.reason)}</span>` : ''}</td>
      <td class="nowrap">${esc(b.pc?.name || '?')}${mine ? ' <span class="badge this-pc">this PC</span>' : ''}<span class="sub">${esc(b.pc?.user || '')}</span></td>
      <td class="note-cell">${b.note ? esc(b.note) : ''}<span class="sub">${b.latest_save ? `Latest save: ${esc(b.latest_save.name)}` : plural(b.save_count || 0, 'saved game')}</span></td>
      <td class="num">${bytes(b.zip_size)}<span class="sub">${plural(b.file_count, 'file')}</span></td>
      <td class="actions"><button class="btn small" data-action="restore" data-id="${esc(b.id)}">Restore…</button></td></tr>`;
  }

  // ------------------------------------------------------------------ file lists
  function groupFiles(files) {
    const groups = new Map();
    for (const f of files) {
      const i = f.path.lastIndexOf('/');
      const dir = i >= 0 ? f.path.slice(0, i) : '';
      if (!groups.has(dir)) groups.set(dir, []);
      groups.get(dir).push(f);
    }
    return [...groups.entries()].sort((a, b) => a[0].localeCompare(b[0]));
  }
  const TAGS = { same: ['same', 'identical'], changed: ['changed', 'differs'], missing: ['missing', 'missing now'] };
  function fileListHtml(files, { checkable = false, status = null } = {}) {
    return `<div class="file-list">${groupFiles(files).map(([dir, list]) => `
      <div class="file-group" data-dir="${esc(dir)}">
        <div class="file-group-head">${checkable ? '<input type="checkbox" class="pick-group" checked aria-label="Select whole folder">' : ''}
          <span class="mono">${esc(dir || 'Warcraft III (top folder)')}</span><span class="faint">${list.length}</span></div>
        ${list.map(f => {
          const st = status ? status.get(f.path.toLowerCase()) : null;
          const tag = st && TAGS[st] ? `<span class="tag ${TAGS[st][0]}">${TAGS[st][1]}</span>` : '';
          return `<label class="file-row">${checkable ? `<input type="checkbox" class="pick-file" value="${esc(f.path)}" checked>` : ''}
            <span class="name">${esc(basename(f.path))}</span>${tag}<span class="meta">${bytes(f.size)} · ${esc(fmtDate(f.mtime))}</span></label>`;
        }).join('')}
      </div>`).join('')}</div>`;
  }

  // ------------------------------------------------------------------ backup details
  const metaItem = (k, v) => `<div><div class="k">${esc(k)}</div><div class="v">${v}</div></div>`;
  async function showDetails(id) {
    let d;
    try { d = await api(`/api/backups/${encodeURIComponent(id)}`); }
    catch (e) { toast(esc(e.message), 'error'); return; }
    const b = d.backup;
    if (b.broken) { return; }
    const pc = b.pc || {};
    const accounts = (b.accounts || []).join(', ') || '—';
    const ls = b.latest_save;
    const warn = (b.warnings || []).length
      ? `<div class="callout warn"><b>Notes from when this backup was made:</b><ul>${b.warnings.map(w => `<li>${esc(w)}</li>`).join('')}</ul></div>` : '';
    openModal(`${head(`Backup ${serial(b.serial)}${b.pinned ? ' <span class="pin" title="Pinned">★</span>' : ''}`, kindBadge(b.kind))}
      <div class="modal-content">${warn}
        <div class="meta-grid">
          ${metaItem('Created', `${esc(fmtLong(b.created_at))} <span class="muted">(${esc(rel(b.created_at))})</span>`)}
          ${metaItem('Made on PC', `${esc(pc.name || '?')} <span class="muted">— Windows user ${esc(pc.user || '?')}</span>${pc.id === state.thisPc ? ' <span class="badge this-pc">this PC</span>' : ''}`)}
          ${metaItem('PC ID', `<span class="mono">${esc(pc.id || '—')}</span>`)}
          ${metaItem('Backup ID', `<span class="mono">${esc(b.id)}</span>`)}
          ${metaItem('Game version', esc(b.game?.version || 'unknown'))}
          ${metaItem('Battle.net account folder', `<span class="mono">${esc(accounts)}</span>`)}
          ${metaItem('Contents', `${plural(b.file_count, 'file')} · ${bytes(b.total_size)} <span class="muted">(zip ${bytes(b.zip_size)})</span>`)}
          ${metaItem('Latest save', ls ? `${esc(ls.name)} <span class="muted">· ${esc(ls.folder)} · ${esc(fmtDate(ls.mtime))}</span>` : '—')}
          ${metaItem('Why', esc(b.reason || (b.kind === 'manual' ? 'Made by you' : '—')))}
          ${metaItem('Archive file', `<span class="mono">${esc(b.file)}</span>`)}
          ${b.imported_by ? metaItem('Imported', `${esc(fmtDate(b.imported_at))} on ${esc(b.imported_by.name)}`) : ''}
          ${b.source_dir ? metaItem('Copied from', `<span class="mono">${esc(b.source_dir)}</span>`) : ''}
        </div>
        <div class="section"><h3>Note</h3>
          <textarea id="d-note" rows="2" maxlength="500" placeholder="Add a note, e.g. 'Before the final Undead mission'">${esc(b.note || '')}</textarea>
          <div class="setting-row"><button class="btn small" data-action="save-note" data-id="${esc(b.id)}">Save note</button></div>
          <label class="check"><input type="checkbox" id="d-pin" data-id="${esc(b.id)}" ${b.pinned ? 'checked' : ''}>
            <span>Pinned <small>Pinned backups are never removed by automatic clean-up and can't be deleted by accident.</small></span></label>
        </div>
        <div class="section btn-row">
          <button class="btn primary" data-action="restore" data-id="${esc(b.id)}">Restore…</button>
          <button class="btn" data-action="compare" data-id="${esc(b.id)}">Compare with current saves</button>
          <button class="btn" data-action="verify" data-id="${esc(b.id)}">Verify</button>
          <a class="btn" href="/api/backups/${encodeURIComponent(b.id)}/download?token=${encodeURIComponent(TOKEN)}" download>Download</a>
          <button class="btn" data-action="reveal" data-id="${esc(b.id)}">Show in folder</button>
          <span class="spacer"></span>
          <button class="btn danger" data-action="delete" data-id="${esc(b.id)}">Delete</button>
        </div>
        <div id="d-extra"></div>
        <div class="section"><h3>Files in this backup (${d.files.length})</h3>${fileListHtml(d.files)}</div>
      </div>`, true);
  }

  async function compare(id) {
    const box = $('#d-extra');
    if (!box) return;
    box.innerHTML = '<div class="section skeleton">Comparing with your current saves…</div>';
    try {
      const df = (await api(`/api/backups/${encodeURIComponent(id)}/diff`)).diff;
      const n = df.changed.length + df.only_in_backup.length + df.only_in_current.length;
      if (!n) { box.innerHTML = `<div class="section callout ok"><b>Identical.</b> Your current saves match this backup exactly (${plural(df.same.length, 'file')}).</div>`; return; }
      const li = (arr, cls, label, fn) => arr.map(x => `<div class="file-row"><span class="tag ${cls}">${label}</span><span class="name mono">${esc(x.path)}</span><span class="meta">${fn(x)}</span></div>`).join('');
      box.innerHTML = `<div class="section"><h3>Compared with your current saves</h3>
        <div class="callout info">${plural(df.same.length, 'file')} identical · <b>${df.changed.length}</b> different · <b>${df.only_in_backup.length}</b> only in the backup · <b>${df.only_in_current.length}</b> only in your current folder</div>
        <div class="file-list">
          ${li(df.changed, 'changed', 'differs', x => `backup ${esc(fmtDate(x.backup_mtime))} · now ${esc(fmtDate(x.current_mtime))}`)}
          ${li(df.only_in_backup, 'missing', 'only in backup', x => `${bytes(x.size)} · ${esc(fmtDate(x.mtime))}`)}
          ${li(df.only_in_current, 'extra', 'only in current', x => `${bytes(x.size)} · ${esc(fmtDate(x.mtime))}`)}
        </div></div>`;
    } catch (e) { box.innerHTML = `<div class="section callout danger">${esc(e.message)}</div>`; }
  }

  async function verify(id) {
    const box = $('#d-extra');
    try {
      const r = (await busy('Checking every file in the backup…', () => api(`/api/backups/${encodeURIComponent(id)}/verify`, { method: 'POST' }))).result;
      const html = r.valid
        ? `<div class="section callout ok"><b>Backup is intact.</b> All ${r.checked} files match their checksums.</div>`
        : `<div class="section callout danger"><b>This backup is damaged.</b><ul>${r.problems.map(p => `<li>${esc(p)}</li>`).join('')}</ul></div>`;
      if (box) box.innerHTML = html;
      toast(r.valid ? 'Backup verified — all files intact.' : 'Verification failed — see details.', r.valid ? 'ok' : 'error');
    } catch (e) { toast(esc(e.message), 'error'); }
  }

  // ------------------------------------------------------------------ restore
  async function showRestore(id) {
    openModal(`${head('Restore backup')}<div class="modal-content"><div class="skeleton">Comparing this backup with your current saves…</div></div>`, true);
    let d, df = null;
    try {
      [d, df] = await Promise.all([
        api(`/api/backups/${encodeURIComponent(id)}`),
        api(`/api/backups/${encodeURIComponent(id)}/diff`).then(r => r.diff).catch(() => null),
      ]);
    } catch (e) { closeModal(); toast(esc(e.message), 'error'); return; }
    const b = d.backup, s = state.status || { wc3: { accounts: [] }, game: { running: [] } };
    const status = new Map();
    if (df) {
      df.same.forEach(p => status.set(p.toLowerCase(), 'same'));
      df.changed.forEach(x => status.set(x.path.toLowerCase(), 'changed'));
      df.only_in_backup.forEach(x => status.set(x.path.toLowerCase(), 'missing'));
    }
    const curAcc = s.wc3.accounts.map(a => a.id);
    const bAcc = b.accounts || [];
    const foreign = bAcc.filter(a => !curAcc.includes(a));
    const accHtml = foreign.length && curAcc.length ? `<fieldset><legend>Battle.net account</legend>
        <p class="muted" style="margin:0 0 6px">This backup belongs to a different Battle.net account folder than the one on this PC. Choose where its saves should go:</p>
        ${foreign.map(a => `<div class="setting-row"><span>Saves of account <b class="mono">${esc(a)}</b> →</span>
          <select class="acc-map" data-from="${esc(a)}">
            ${curAcc.map(c => `<option value="${esc(c)}" ${curAcc.length === 1 ? 'selected' : ''}>account ${esc(c)} (on this PC)</option>`).join('')}
            <option value="${esc(a)}" ${curAcc.length === 1 ? '' : 'selected'}>keep as ${esc(a)} (separate folder)</option>
          </select></div>`).join('')}</fieldset>` : '';
    const running = s.game.running && s.game.running.length;
    const ls = b.latest_save;
    openModal(`${head(`Restore backup ${serial(b.serial)}`, kindBadge(b.kind))}
      <div class="modal-content">
        <p class="muted" style="margin-top:0">Made ${esc(fmtLong(b.created_at))} on <b>${esc(b.pc?.name || '?')}</b> · ${plural(b.file_count, 'file')}${ls ? ` · latest save “${esc(ls.name)}”` : ''}${b.note ? ` · “${esc(b.note)}”` : ''}</p>
        ${running ? `<div class="callout warn"><b>Warcraft III is running.</b> Close the game before restoring — otherwise it may overwrite the restored files when it saves or exits.
          <label class="check"><input type="checkbox" id="rs-force"><span>Restore anyway</span></label></div>` : ''}
        <fieldset><legend>What to restore</legend>
          <label class="choice"><input type="radio" name="rs-what" value="all" checked><span><b>Everything in this backup</b><span>${plural(b.file_count, 'file')}</span></span></label>
          <label class="choice"><input type="radio" name="rs-what" value="pick"><span><b>Let me choose files</b><span>For example just one campaign's saves.</span></span></label>
          <div id="rs-picker" hidden>
            <div class="setting-row" style="margin:6px 0"><button type="button" class="btn small" data-action="pick-all">Select all</button><button type="button" class="btn small" data-action="pick-none">Select none</button>
            <button type="button" class="btn small" data-action="pick-saves">Saved games only</button></div>
            ${fileListHtml(d.files, { checkable: true, status })}
          </div>
        </fieldset>
        <fieldset><legend>How to restore</legend>
          <label class="choice"><input type="radio" name="rs-mode" value="merge" checked><span><b>Merge (recommended)</b><span>Put the backup's files back and overwrite files with the same name. Newer saves that aren't in the backup are kept.</span></span></label>
          <label class="choice"><input type="radio" name="rs-mode" value="exact"><span><b>Exact copy</b><span>Make the folder look exactly like it did at backup time. Files that aren't in the backup are removed (other Battle.net accounts and excluded folders like Logs are never touched).</span></span></label>
        </fieldset>
        ${accHtml}
        <label class="check"><input type="checkbox" id="rs-safety" ${state.settings ? (state.settings.config.safety_backup_before_restore ? 'checked' : '') : 'checked'}>
          <span>First save my current files as a safety copy <small>So you can undo this restore. Strongly recommended.</small></span></label>
        <div class="callout info preview" id="rs-preview"></div>
      </div>
      <div class="modal-foot"><button class="btn" data-action="close-modal">Cancel</button>
        <button class="btn primary" id="rs-go" data-action="do-restore" data-id="${esc(b.id)}">Restore</button></div>`, true);

    const box = $('#modal-body');
    const update = () => {
      const picking = $('input[name="rs-what"]:checked', box).value === 'pick';
      $('#rs-picker', box).hidden = !picking;
      $$('.file-group', box).forEach(g => {
        const files = $$('.pick-file', g), on = files.filter(x => x.checked).length;
        const gb = $('.pick-group', g);
        gb.checked = on === files.length; gb.indeterminate = on > 0 && on < files.length;
      });
      const sel = picking ? selection(box) : null;
      const chosen = picking ? new Set($$('.pick-file', box).filter(x => x.checked).map(x => x.value.toLowerCase())) : null;
      const isSel = p => !chosen || chosen.has(p.toLowerCase());
      const mode = $('input[name="rs-mode"]:checked', box).value;
      const files = d.files.filter(f => isSel(f.path));
      const force = $('#rs-force', box);
      $('#rs-go', box).disabled = !files.length || (running && force && !force.checked);
      $('#rs-go', box).textContent = mode === 'exact' ? 'Restore exact copy' : 'Restore';
      const pv = $('#rs-preview', box);
      if (!files.length) { pv.innerHTML = 'Nothing selected.'; return; }
      if (!df) { pv.innerHTML = `${plural(files.length, 'file')} will be written.`; return; }
      let same = 0, changed = 0, missing = 0;
      files.forEach(f => { const st = status.get(f.path.toLowerCase()); if (st === 'same') same++; else if (st === 'changed') changed++; else missing++; });
      const accMap = {};
      $$('.acc-map', box).forEach(x => { if (x.value !== x.dataset.from) accMap[x.dataset.from] = x.value; });
      const targetAcc = new Set(bAcc.map(a => accMap[a] || a));
      const extra = df.only_in_current.filter(x => {
        const parts = x.path.split('/');
        if (parts.length > 2 && parts[0].toLowerCase() === 'battlenet' && !targetAcc.has(parts[1])) return false;
        if (!sel) return true;
        return sel.some(p => {
          const pl = p.toLowerCase(), xl = x.path.toLowerCase();
          if (pl.endsWith('/*')) { const pre = pl.slice(0, -1); return xl.startsWith(pre) && !xl.slice(pre.length).includes('/'); }
          return xl === pl;
        });
      });
      let html = `<b>${plural(files.length, 'file')} will be written:</b> ${changed} differ from your current files, ${missing} are missing now and will come back, ${same} are already identical.`;
      if (Object.keys(accMap).length) html += '<br><span class="muted">Moving saves into another account folder — the comparison above is approximate.</span>';
      if (mode === 'exact' && extra.length) {
        html += `<br><b style="color:var(--danger)">${plural(extra.length, 'file')} not in this backup will be removed:</b><ul>${extra.slice(0, 8).map(x => `<li class="mono">${esc(x.path)}</li>`).join('')}${extra.length > 8 ? `<li>…and ${extra.length - 8} more</li>` : ''}</ul>`;
      } else if (extra.length) {
        html += `<br><span class="muted">${plural(extra.length, 'newer file')} that ${extra.length === 1 ? 'isn\'t' : 'aren\'t'} in this backup will be kept.</span>`;
      }
      if (!$('#rs-safety', box).checked) html += '<br><b style="color:var(--warn)">No safety copy — this restore can\'t be undone.</b>';
      pv.innerHTML = html;
    };
    box.onchange = e => {
      if (e.target.classList.contains('pick-group')) {
        $$('.pick-file', e.target.closest('.file-group')).forEach(x => { x.checked = e.target.checked; });
      }
      update();
    };
    box._update = update;
    update();
  }

  // Selected paths: whole folders become 'dir/*' (only that folder's own files).
  function selection(root) {
    const out = [];
    let all = true;
    $$('.file-group', root).forEach(g => {
      const files = $$('.pick-file', g), on = files.filter(x => x.checked);
      if (on.length !== files.length) all = false;
      if (g.dataset.dir && on.length === files.length && files.length) out.push(g.dataset.dir + '/*');
      else on.forEach(x => out.push(x.value));
    });
    return all ? null : out;
  }

  async function doRestore(id) {
    const box = $('#modal-body');
    const picking = $('input[name="rs-what"]:checked', box).value === 'pick';
    const paths = picking ? selection(box) : null;
    const mode = $('input[name="rs-mode"]:checked', box).value;
    const safety = $('#rs-safety', box).checked;
    const force = !!($('#rs-force', box) && $('#rs-force', box).checked);
    const account_map = {};
    $$('.acc-map', box).forEach(x => { if (x.value !== x.dataset.from) account_map[x.dataset.from] = x.value; });
    if (picking && paths && !paths.length) { toast('Select at least one file.', 'warn'); return; }
    if (mode === 'exact' && !safety) {
      const ok = await confirmBox('Exact restore without a safety copy?',
        '<p>Files that are not in the backup will be <b>deleted</b>, and without a safety copy you can\'t get them back.</p>', 'Restore anyway', true);
      if (!ok) return;
    }
    try {
      const r = (await busy('Restoring your saves…', () => api(`/api/backups/${encodeURIComponent(id)}/restore`,
        { method: 'POST', body: { mode, paths, account_map, safety_backup: safety, force } }))).result;
      showRestoreResult(r);
      refreshAll();
    } catch (e) {
      if (e.code === 'game_running') toast('<b>Warcraft III is running.</b> Close the game first, or tick “Restore anyway”.', 'warn', 8000);
      else toast(esc(e.message), 'error', 9000);
      refreshAll();
    }
  }

  function showRestoreResult(r) {
    const ok = !r.errors.length;
    const safety = r.safety_backup
      ? `<p>Your previous files were saved first as backup <b>${serial(r.safety_backup.serial)}</b>. Restore that one if you want to undo this.</p>`
      : (r.safety_skipped_duplicate_of
        ? `<p>Your previous files already matched backup <b>${serial(r.safety_skipped_duplicate_of.serial)}</b>, so no extra safety copy was needed.</p>`
        : '<p class="muted">No safety copy was made.</p>');
    openModal(`${head(ok ? 'Restore complete' : 'Restore finished with problems')}
      <div class="modal-content">
        <div class="callout ${ok ? 'ok' : 'warn'}"><b>Restored ${plural(r.restored, 'file')}</b> from backup ${serial(r.backup.serial)} into <span class="mono">${esc(r.target)}</span>${r.deleted.length ? `, and removed ${plural(r.deleted.length, 'file')} that weren't in the backup` : ''}.</div>
        ${safety}
        ${r.forced_while_running ? '<div class="callout warn">The game was running during the restore. If your progress looks wrong, close the game and restore again.</div>' : ''}
        ${r.errors.length ? `<div class="callout danger"><b>Problems:</b><ul>${r.errors.map(x => `<li><span class="mono">${esc(x.path)}</span>: ${esc(x.error)}</li>`).join('')}</ul></div>` : ''}
        ${r.deleted.length ? `<details><summary>Removed files (${r.deleted.length})</summary><ul>${r.deleted.map(p => `<li class="mono">${esc(p)}</li>`).join('')}</ul></details>` : ''}
        <p class="muted">Start Warcraft III and load your campaign or saved game to continue.</p>
      </div>
      <div class="modal-foot"><button class="btn primary" data-action="close-modal">Done</button></div>`);
  }

  // ------------------------------------------------------------------ actions
  async function backupNow(note = '') {
    try {
      const r = await busy('Backing up your saves…', () => api('/api/backups', { method: 'POST', body: { note } }));
      const b = r.backup;
      toast(`<b>Backup ${serial(b.serial)} created</b> — ${plural(b.file_count, 'file')}, ${bytes(b.zip_size)}.`, 'ok');
      if (b.pruned && b.pruned.length) toast(`Removed ${plural(b.pruned.length, 'old backup')} (clean-up settings).`, 'info');
      if (b.warnings && b.warnings.length) toast(`${plural(b.warnings.length, 'file')} couldn't be read and ${b.warnings.length === 1 ? 'was' : 'were'} skipped — see the backup's details.`, 'warn', 9000);
      $('#note').value = '';
      refreshAll();
    } catch (e) { toast(esc(e.message), 'error', 9000); }
  }

  async function deleteBackup(id) {
    const b = state.backups.find(x => x.id === id);
    const label = b && !b.broken ? `backup ${serial(b.serial)}` : 'this archive';
    if (b && b.pinned) { toast('This backup is pinned. Unpin it first if you really want to delete it.', 'warn'); return; }
    const ok = await confirmBox(`Delete ${label}?`,
      `<p>The backup file will be permanently deleted from your backup folder. This can't be undone.</p>${b && !b.broken ? `<p class="muted">${esc(fmtLong(b.created_at))} · ${esc(b.pc?.name || '')} · ${bytes(b.zip_size)}${b.note ? ` · “${esc(b.note)}”` : ''}</p>` : ''}`,
      'Delete permanently', true);
    if (!ok) return;
    try {
      await api(`/api/backups/${encodeURIComponent(id)}/delete`, { method: 'POST' });
      toast(`Deleted ${esc(label)}.`, 'ok');
      refreshAll();
    } catch (e) { toast(esc(e.message), 'error'); }
  }

  async function importFile(file) {
    if (!file) return;
    try {
      const r = await busy(`Importing ${file.name}…`, () => api('/api/import',
        { method: 'POST', raw: file, headers: { 'X-Filename': encodeURIComponent(file.name) } }));
      if (r.bundle) showBundleResult(r.bundle);
      else toast(`<b>Imported as backup ${serial(r.backup.serial)}</b> (made on ${esc(r.backup.pc?.name || 'unknown PC')}).`, 'ok', 7000);
      refreshAll();
    } catch (e) { toast(esc(e.message), e.code === 'duplicate' ? 'warn' : 'error', 8000); }
  }

  async function quitApp() {
    const ok = await confirmBox('Quit WC3 Save Backup?',
      '<p>The app stops running and <b>automatic backups pause</b> until you start it again with <b>Start WC3 Backup</b>.</p>', 'Quit app');
    if (!ok) return;
    try { await api('/api/shutdown', { method: 'POST' }); } catch (e) { /* already gone */ }
    state.stopped = true;
    $('#chips').innerHTML = '<span class="chip"><span class="dot"></span>Stopped</span>';
    $('#footer-info').textContent = 'WC3 Save Backup — stopped';
    $$('.view').forEach(v => { v.hidden = true; });
    const main = $('main');
    const note = document.createElement('div');
    note.className = 'card empty';
    note.innerHTML = '<b>WC3 Save Backup has stopped.</b>Automatic backups are paused. Start it again with “Start WC3 Backup”. You can close this tab.';
    main.append(note);
  }

  // ------------------------------------------------------------------ game: timer, start, close
  const playStartOf = s => (s.play && s.play.current && s.play.current.start) || (s.game && s.game.started) || null;
  function clock(sec) {
    sec = Math.max(0, Math.floor(sec));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), x = sec % 60;
    return (h ? `${h}:${String(m).padStart(2, '0')}` : String(m)) + ':' + String(x).padStart(2, '0');
  }
  function tickTimers() {
    const now = Date.now() / 1000;
    $$('.live-timer').forEach(el => { const st = +el.dataset.start; if (st) el.textContent = clock(now - st); });
  }
  const hours = sec => duration(sec || 0);

  function renderGameCard(s) {
    const running = s.game.running && s.game.running.length;
    const start = playStartOf(s);
    const p = s.play || {};
    const busyNow = !!s.busy;
    const stats = `<div class="game-stats">
        <div><span class="k">Today</span><span class="v">${esc(hours(p.today_seconds))}</span></div>
        <div><span class="k">All PCs, all time</span><span class="v">${esc(hours(p.total_seconds))}</span></div>
        <div><span class="k">Sessions</span><span class="v">${p.sessions || 0}</span></div>
      </div>`;
    let main;
    if (running) {
      main = `<div class="game-state playing"><span class="game-dot"></span><div>
          <div class="game-title">Playing Warcraft III</div>
          <div class="timer live-timer" data-start="${start || ''}">${start ? '' : '—'}</div>
          <div class="muted">${start ? `Started ${esc(fmtSmart(start))}` : 'Timer starts in a moment…'}</div></div></div>`;
    } else {
      main = `<div class="game-state"><span class="game-dot off"></span><div>
          <div class="game-title">Warcraft III is not running</div>
          <div class="muted">${s.game.can_launch ? `Starts ${s.game.launch_method === 'direct' ? 'directly' : 'through Battle.net'}${s.wc3.exists && !s.sync.backed_up && (state.settings ? state.settings.config.backup_before_launch : true) ? ' — your saves are backed up first' : ''}.` : 'Warcraft III / Battle.net was not found on this PC.'}</div></div></div>`;
    }
    const action = running
      ? `<button class="btn danger big" data-action="close-game" ${busyNow ? 'disabled' : ''}>Close game</button>`
      : `<button class="btn primary big" data-action="start-game" ${(!s.game.can_launch || busyNow) ? 'disabled' : ''}>▶ Start Warcraft III</button>`;
    setHTML($('#card-game'), `${main}${stats}<div class="game-actions">${action}<a class="btn ghost small" href="#playtime">Play time →</a></div>`);
    tickTimers();
  }

  async function startGame() {
    try {
      const r = (await busy('Starting Warcraft III…', () => api('/api/game/start', { method: 'POST' }))).result;
      let msg = `<b>Starting Warcraft III</b> ${esc(r.how)}.`;
      if (r.backup) msg += ` Your saves were backed up first as <b>${serial(r.backup.serial)}</b>.`;
      toast(msg + ' The play timer starts when the game is up.', 'ok', 8000);
      refreshAll();
    } catch (e) { toast(esc(e.message), e.code === 'already_running' ? 'warn' : 'error', 8000); }
  }

  async function closeGame() {
    const ok = await confirmBox('Close Warcraft III?',
      '<p>The game is asked to close normally — the same as clicking its close button. <b>Save your game first</b>: anything not saved in-game is lost.</p>', 'Close game');
    if (!ok) return;
    let r;
    try { r = (await busy('Asking Warcraft III to close…', () => api('/api/game/close', { method: 'POST' }))).result; }
    catch (e) { toast(esc(e.message), 'error'); return; }
    if (r.closed) { toast(r.was_running ? 'Warcraft III closed.' : 'Warcraft III was not running.', 'ok'); refreshAll(); return; }
    const why = r.windows_signalled
      ? `It is still running after ${r.waited} seconds. It may be showing a question on screen (have a look first), or it may be stuck.`
      : 'No game window was found to send the close request to, so the game may be stuck or running in the background.';
    const kill = await confirmBox('Warcraft III didn\'t close',
      `<p>${why}</p><p><b>Force it to close?</b> Anything not saved in-game is lost. If the game is writing a save at that exact moment, that one save could be damaged — your backups are not affected.</p>`,
      'Force close', true);
    if (!kill) return;
    try {
      const k = (await busy('Force-closing Warcraft III…', () => api('/api/game/kill', { method: 'POST' }))).result;
      toast(k.was_running ? 'Warcraft III was force-closed.' : 'Warcraft III had already closed.', k.was_running ? 'warn' : 'ok');
    } catch (e) { toast(esc(e.message), 'error', 9000); }
    refreshAll();
  }

  // ------------------------------------------------------------------ export / import everything
  async function exportAll() {
    const list = state.backups.filter(b => !b.broken);
    if (!list.length) { toast('There are no backups to export yet.', 'warn'); return; }
    const total = list.reduce((n, b) => n + (b.zip_size || 0), 0);
    const ok = await confirmBox('Export all backups',
      `<p>All <b>${plural(list.length, 'backup')}</b> (${bytes(total)}), the activity log and your play time are saved as <b>one .zip file</b>.</p>
       <p>On the other PC, click <b>Import…</b> in this app and choose that file. It is merged in: backups that are already there are skipped, and nothing on that PC is deleted.</p>
       <p class="muted">Next, choose where to save it — for example a USB stick.</p>`, 'Choose folder…');
    if (!ok) return;
    let folder;
    try { folder = (await api('/api/pick-folder', { method: 'POST', body: { title: 'Where should the export be saved?' } })).path; }
    catch (e) { toast(esc(e.message), 'error'); return; }
    if (!folder) return;
    try {
      const r = (await busy(`Exporting ${plural(list.length, 'backup')}…`, () => api('/api/export', { method: 'POST', body: { folder } }))).result;
      openModal(`${head('Export complete')}<div class="modal-content">
          <div class="callout ok"><b>Saved ${plural(r.backups, 'backup')}</b> (${bytes(r.size)}) plus the activity log and play time to:<br><span class="mono">${esc(r.path)}</span></div>
          <p>On the other PC: start WC3 Save Backup → <b>Backups</b> → <b>Import…</b> → choose this file.</p></div>
        <div class="modal-foot"><button class="btn" data-action="reveal-file" data-path="${esc(r.path)}">Show in folder</button>
          <button class="btn primary" data-action="close-modal">Done</button></div>`);
      refreshAll();
    } catch (e) { toast(esc(e.message), 'error', 9000); }
  }

  function showBundleResult(b) {
    const ok = !b.failed.length;
    openModal(`${head(ok ? 'Import complete' : 'Import finished with problems')}<div class="modal-content">
        <div class="callout ${ok ? 'ok' : 'warn'}"><b>${plural(b.imported.length, 'new backup')}</b> added from the export made on <b>${esc(b.exported_on)}</b>${b.exported_at ? ` (${esc(fmtLong(b.exported_at))})` : ''}.
          ${b.skipped.length ? `<br>${plural(b.skipped.length, 'backup')} ${b.skipped.length === 1 ? 'was' : 'were'} already here and skipped.` : ''}</div>
        <p>Activity log: ${plural(b.log_entries, 'entry', 'entries')} added · Play time: ${plural(b.play_sessions, 'session')} added.</p>
        ${b.renumbered.length ? `<p class="muted">Some serial numbers were already used here, so these got new ones: ${b.renumbered.map(x => `${serial(x.from)} → ${serial(x.to)}`).join(', ')}.</p>` : ''}
        ${b.over_limit ? `<div class="callout warn">You now have ${b.total_now} backups. With your roll-over limit of ${b.limit}, the ${plural(b.over_limit, 'oldest unpinned backup')} will be removed at the next backup. Pin the ones you want to keep, or raise the limit in Settings.</div>` : ''}
        ${b.failed.length ? `<div class="callout danger"><b>Could not import:</b><ul>${b.failed.map(f => `<li><span class="mono">${esc(f.file)}</span>: ${esc(f.error)}</li>`).join('')}</ul></div>` : ''}
      </div><div class="modal-foot"><button class="btn primary" data-action="close-modal">Done</button></div>`);
  }

  // ------------------------------------------------------------------ play time page
  async function loadPlaytime() {
    try { state.playtime = (await api('/api/playtime')).playtime; renderPlaytime(); }
    catch (e) { if (!e.offline) toast(esc(e.message), 'error'); }
  }
  function renderPlaytime() {
    const p = state.playtime;
    if (!p) return;
    const tile = (k, v, sub = '') => `<div class="card stat"><div class="k">${esc(k)}</div><div class="v">${v}</div>${sub ? `<div class="muted">${sub}</div>` : ''}</div>`;
    const cur = p.current;
    const dayName = iso => { const d = new Date(iso + 'T00:00:00'); const t = new Date(); t.setHours(0, 0, 0, 0);
      const diff = Math.round((t - d) / 86400000);
      return diff === 0 ? 'Today' : diff === 1 ? 'Yesterday' : d.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' }); };
    const maxDay = Math.max(1, ...p.by_day.map(d => d.seconds));
    const endedLabel = { closed: 'Game closed', recovered: 'App/PC stopped' };
    setHTML($('#playtime-body'), `
      ${cur ? `<div class="callout warn"><b>Playing now</b> on this PC — <span class="live-timer mono" data-start="${cur.start}"></span> (started ${esc(fmtSmart(cur.start))}). It's added to the totals when the game closes.</div>` : ''}
      ${p.others_playing.length ? `<div class="callout info">${p.others_playing.map(o => `Playing now on <b>${esc(o.pc)}</b>`).join(' · ')}</div>` : ''}
      ${!p.tracking ? '<div class="callout warn">Play time is only measured while this app is running.</div>' : ''}
      <div class="stat-row">
        ${tile('All PCs, all time', esc(hours(p.total_seconds)), plural(p.sessions, 'session'))}
        ${tile('Last 7 days', esc(hours(p.week_seconds)))}
        ${tile('Today', esc(hours(p.today_seconds)))}
        ${tile('Longest session', p.longest ? esc(hours(p.longest.seconds)) : '—', p.longest ? esc(fmtDate(p.longest.start)) : '')}
      </div>
      <div class="grid2">
        <div class="card"><h3>By PC</h3>${p.by_pc.length ? `<table class="table plain"><thead><tr><th>PC</th><th class="num">Play time</th><th class="num">Sessions</th><th>Last played</th></tr></thead><tbody>
          ${p.by_pc.map(x => `<tr><td>${esc(x.name)}${x.this_pc ? ' <span class="badge this-pc">this PC</span>' : ''}</td><td class="num">${esc(hours(x.seconds))}</td><td class="num">${x.sessions}</td><td class="nowrap">${esc(rel(x.last_played))}</td></tr>`).join('')}
          </tbody></table>` : '<p class="muted">No play sessions recorded yet.</p>'}</div>
        <div class="card"><h3>Last 14 days</h3><table class="table plain days"><tbody>
          ${p.by_day.map(d => `<tr><td class="nowrap">${esc(dayName(d.date))}</td>
            <td class="bar-cell"><span class="day-bar" style="width:${d.seconds ? Math.max(3, Math.round(d.seconds / maxDay * 100)) : 0}%"></span></td>
            <td class="num">${d.seconds ? esc(hours(d.seconds)) : '<span class="faint">—</span>'}</td></tr>`).join('')}
          </tbody></table></div>
      </div>
      <div class="card" style="margin-top:16px"><h3>Recent sessions</h3>${p.recent.length ? `<div class="table-wrap" style="border:0"><table class="table plain">
        <thead><tr><th>Started</th><th class="num">Played</th><th>PC</th><th>Saved games written</th><th>Ended by</th></tr></thead><tbody>
        ${p.recent.map(x => `<tr><td class="nowrap">${esc(fmtSmart(x.start))}<span class="sub">until ${esc(new Date(x.end).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' }))}</span></td>
          <td class="num">${esc(hours(x.seconds))}</td><td class="nowrap">${esc(x.pc?.name || '?')}${x.pc?.id === p.this_pc ? ' <span class="badge this-pc">this PC</span>' : ''}</td>
          <td>${x.saves && x.saves.length ? esc(x.saves.slice(0, 4).join(', ')) + (x.saves.length > 4 ? ` +${x.saves.length - 4}` : '') : '<span class="faint">—</span>'}</td>
          <td class="nowrap">${esc(endedLabel[x.ended] || x.ended || '')}</td></tr>`).join('')}
        </tbody></table></div>` : '<p class="muted">Start Warcraft III — your sessions show up here when the game closes.</p>'}</div>
      <p class="faint" style="font-size:12px">Play time is measured while this app is running (the Warcraft III process from start to exit), separately for each PC, and added up across every PC whose backups are in this folder or merged in with Import.</p>`);
    tickTimers();
  }

  // ------------------------------------------------------------------ activity log
  function renderLog() {
    const sel = $('#log-pc'), cur = state.logFilter.pc;
    sel.innerHTML = '<option value="">All PCs</option>' + state.logPcs.map(p =>
      `<option value="${esc(p.id)}" ${p.id === cur ? 'selected' : ''}>${esc(p.name)}${p.this_pc ? ' (this PC)' : ''}</option>`).join('');
    $('#log-csv').href = `/api/log.csv?token=${encodeURIComponent(TOKEN)}`;
    const box = $('#log-list');
    if (!state.log.length) { box.innerHTML = '<div class="card empty"><b>No activity found</b>Backups, restores and other actions will be listed here.</div>'; return; }
    box.innerHTML = `<div class="table-wrap"><table class="table">
      <thead><tr><th>When</th><th>Action</th><th>Result</th><th>Backup</th><th>PC</th><th>What happened</th></tr></thead>
      <tbody>${state.log.map(e => {
        const open = state.openLog.has(e.id);
        return `<tr class="clickable" data-action="toggle-log" data-id="${esc(e.id)}" aria-expanded="${open}">
          <td class="nowrap">${esc(fmtSmart(e.ts))}<span class="sub">${esc(rel(e.ts))}</span></td>
          <td class="nowrap"><b>${esc(ACTIONS[e.action] || e.action)}</b></td>
          <td><span class="badge ${esc(e.result)}">${esc(RESULTS[e.result] || e.result)}</span></td>
          <td class="nowrap">${e.backup && e.backup.serial ? `<span class="serial">${serial(e.backup.serial)}</span>` : '<span class="faint">—</span>'}</td>
          <td class="nowrap">${esc(e.pc?.name || '?')}<span class="sub">${esc(e.pc?.user || '')}</span></td>
          <td>${esc(e.message)}</td></tr>
          ${open ? `<tr class="log-details"><td colspan="6">${logDetails(e)}</td></tr>` : ''}`;
      }).join('')}</tbody></table></div>
      <p class="faint" style="font-size:12px">Showing up to 500 entries. Click a row for details. Export CSV to get everything.</p>`;
  }
  const SIZE_KEYS = new Set(['size', 'zip_size']);
  function logDetails(e) {
    const rows = [
      ['Time', `${esc(fmtLong(e.ts))} <span class="muted">(UTC ${esc(e.ts_utc || '')})</span>`],
      ['PC', `${esc(e.pc?.name)} · user ${esc(e.pc?.user)} · PC ID <span class="mono">${esc(e.pc?.id)}</span>`],
    ];
    if (e.backup) rows.push(['Backup', `${serial(e.backup.serial)} · ID <span class="mono">${esc(e.backup.id)}</span>`]);
    for (const [k, v] of Object.entries(e.details || {})) {
      if (v === null || v === '' || (Array.isArray(v) && !v.length) || (typeof v === 'object' && !Array.isArray(v) && !Object.keys(v).length)) continue;
      let val;
      if (SIZE_KEYS.has(k)) val = bytes(v);
      else if (k === 'duration_ms') val = `${(v / 1000).toFixed(1)} s`;
      else if (k.endsWith('_at') && typeof v === 'string') val = esc(fmtLong(v));
      else if (Array.isArray(v)) val = v.map(x => esc(typeof x === 'object' ? JSON.stringify(x) : x)).join('<br>');
      else if (typeof v === 'object') val = `<span class="mono">${esc(JSON.stringify(v))}</span>`;
      else val = esc(v);
      rows.push([k.replace(/_/g, ' ').replace(/^./, c => c.toUpperCase()), val]);
    }
    return `<dl class="kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join('')}</dl>`;
  }

  // ------------------------------------------------------------------ settings
  function renderSettings() {
    const s = state.settings;
    if (!s) return;
    const c = s.config;
    const size = k => { const x = s.current[k]; return x ? `${plural(x.count, 'file')} · ${bytes(x.size)}` : 'none right now'; };
    $('#settings-form').innerHTML = `<div class="settings-grid">
      <div class="card"><h3>Folders</h3>
        <label class="setting-label" for="st-wc3">Warcraft III save folder</label>
        <div class="setting-row"><input type="text" id="st-wc3" value="${esc(c.wc3_dir)}" placeholder="${esc(s.detected.wc3_dir)}">
          <button type="button" class="btn" data-action="pick" data-target="st-wc3">Browse…</button>
          <button type="button" class="btn ghost" data-action="clear-field" data-target="st-wc3">Auto-detect</button></div>
        <div class="hint">Leave empty to detect it automatically. In use now: <span class="mono">${esc(s.effective.wc3_dir)}</span>${s.effective.wc3_exists ? '' : ' — <b style="color:var(--danger)">not found</b>'}</div>
        <label class="setting-label" for="st-bdir">Backup folder</label>
        <div class="setting-row"><input type="text" id="st-bdir" value="${esc(c.backup_dir)}" placeholder="${esc(s.detected.backup_dir)}">
          <button type="button" class="btn" data-action="pick" data-target="st-bdir">Browse…</button>
          <button type="button" class="btn ghost" data-action="clear-field" data-target="st-bdir">Default</button></div>
        <div class="hint">Leave empty to keep backups in the <b>Backups</b> folder inside the program folder. In use now: <span class="mono">${esc(s.effective.backup_dir)}</span></div>
        <div class="callout info" style="margin-top:10px"><b>Taking your saves to another PC:</b> with the default setting, everything — the program, its settings and all backups — lives in <span class="mono">${esc(s.app_dir)}</span>. Copy that whole folder to a USB stick or the other PC, start it there with “Start WC3 Backup”, and restore. Every backup shows which PC made it.<br>
        You can also pick a folder on another drive or a Google Drive / OneDrive / Dropbox folder. Existing backups are not moved when you change this.</div>
      </div>
      <div class="card"><h3>What to back up</h3>
        <div class="cat-list">${s.categories.map(cat => `<label><input type="checkbox" name="cat" value="${esc(cat.key)}" ${c.categories[cat.key] ? 'checked' : ''} ${cat.locked ? 'checked disabled' : ''}>
          <span><b>${esc(cat.label)}</b> <span class="cat-size">${size(cat.key)}</span><span class="cat-hint">${esc(cat.hint || '')}${cat.locked ? ' Always included.' : ''}</span></span></label>`).join('')}</div>
        <label class="setting-label" for="st-excl" style="margin-top:12px">Extra exclusions <span class="muted">— one pattern per line, relative to the Warcraft III folder, e.g. <code>Maps/Test</code> or <code>*.bak</code></span></label>
        <textarea id="st-excl" rows="3">${esc((c.extra_excludes || []).join('\n'))}</textarea>
      </div>
      <div class="card"><h3>Automatic backups</h3>
        <label class="check"><input type="checkbox" id="st-onchange" ${c.auto_on_change ? 'checked' : ''}><span>When save files change
          <small>Waits until the files stop changing, so a save that is still being written is never copied half-way.</small></span></label>
        <div class="inline-num" style="padding-left:26px">Wait for <input type="number" id="st-quiet" min="10" max="3600" value="${c.auto_quiet_seconds}"> seconds without changes, and make at most one backup every <input type="number" id="st-gap" min="0" max="1440" value="${c.auto_min_gap_minutes}"> minutes</div>
        <label class="check"><input type="checkbox" id="st-onexit" ${c.auto_on_game_exit ? 'checked' : ''}><span>When Warcraft III closes</span></label>
        <div class="inline-num">Also every <input type="number" id="st-interval" min="0" max="10080" value="${c.auto_interval_minutes}"> minutes while there are changes <span class="muted">(0 = off)</span></div>
        <div class="callout info" style="margin-top:8px">Automatic backups run while this app is running. Nothing is backed up twice — if your saves already match an existing backup, it is skipped.</div>
        <label class="check"><input type="checkbox" id="st-startup" ${s.startup ? 'checked' : ''}><span>Start with Windows
          <small>Runs quietly in the background after you sign in, so automatic backups always happen. Open this page any time with “Start WC3 Backup”. Applies right away.</small></span></label>
      </div>
      <div class="card"><h3>Game</h3>
        <span class="setting-label">Start Warcraft III</span>
        <label class="check"><input type="radio" name="st-launch" value="battlenet" ${c.launch_method !== 'direct' ? 'checked' : ''}><span>Through the Battle.net app (recommended)
          <small>Battle.net signs you in and installs updates first. ${s.launch.battlenet_exe ? `Found: <span class="mono">${esc(s.launch.battlenet_exe)}</span>` : '<b>Battle.net was not found on this PC.</b>'}</small></span></label>
        <label class="check"><input type="radio" name="st-launch" value="direct" ${c.launch_method === 'direct' ? 'checked' : ''}><span>Directly (Warcraft III.exe)
          <small>A bit faster, but Battle.net must already be running and signed in. ${s.launch.game_exe ? `Found: <span class="mono">${esc(s.launch.game_exe)}</span>` : '<b>Warcraft III was not found on this PC.</b>'}</small></span></label>
        <label class="check"><input type="checkbox" id="st-prelaunch" ${c.backup_before_launch ? 'checked' : ''}><span>Back up before starting the game
          <small>Only if something changed since the last backup, so it's usually instant.</small></span></label>
        <div class="inline-num">When closing the game, wait <input type="number" id="st-close-wait" min="5" max="120" value="${c.close_timeout_seconds}"> seconds for it to close by itself before offering to force it closed</div>
        <div class="hint">Play time is measured while this app is running, for every PC separately, and added up across all PCs whose backups are in this folder.</div>
      </div>
      <div class="card"><h3>Clean-up</h3>
        <div class="inline-num"><b>Roll-over:</b> keep at most <input type="number" id="st-max" min="0" max="100000" value="${c.max_backups}"> backups in total</div>
        <div class="hint" style="margin-bottom:8px">When a new backup goes over this limit, the oldest backups are removed first — of any type and from any PC. Pinned backups are never removed. 0 = no limit.</div>
        <div class="inline-num">Keep the newest <input type="number" id="st-keep-auto" min="0" max="1000" value="${c.keep_auto}"> automatic backups</div>
        <div class="inline-num">Keep the newest <input type="number" id="st-keep-pre" min="0" max="1000" value="${c.keep_pre_restore}"> safety copies</div>
        <div class="inline-num">Keep the newest <input type="number" id="st-keep-manual" min="0" max="100000" value="${c.keep_manual}"> manual backups</div>
        <div class="hint">0 = keep all of them. These three per-type limits only clean up backups made on this PC.</div>
      </div>
      <div class="card"><h3>Safety &amp; app</h3>
        <label class="check"><input type="checkbox" id="st-safety" ${c.safety_backup_before_restore ? 'checked' : ''}><span>Make a safety copy before every restore <small>Lets you undo a restore. You can still untick it for a single restore.</small></span></label>
        <label class="check"><input type="checkbox" id="st-verify" ${c.verify_after_backup ? 'checked' : ''}><span>Check every new backup right after it's written</span></label>
        <label class="check"><input type="checkbox" id="st-browser" ${c.open_browser ? 'checked' : ''}><span>Open this page in the browser when the app starts</span></label>
        <div class="inline-num">Web page port <input type="number" id="st-port" min="1024" max="65535" value="${c.port}"> <span class="muted">(used next time the app starts)</span></div>
        <div class="hint">Settings file: <span class="mono">${esc(s.config_path)}</span></div>
      </div>
    </div>
    <div class="save-bar"><span class="hint" id="st-dirty"></span>
      <button type="button" class="btn ghost" data-action="settings-reset">Discard changes</button>
      <button type="submit" class="btn primary">Save settings</button></div>`;
  }

  function readSettingsForm() {
    const v = id => $('#' + id).value;
    const chk = id => $('#' + id).checked;
    const categories = {};
    $$('input[name="cat"]').forEach(x => { categories[x.value] = x.checked; });
    return {
      wc3_dir: v('st-wc3').trim(), backup_dir: v('st-bdir').trim(), categories,
      extra_excludes: v('st-excl').split('\n').map(x => x.trim()).filter(Boolean),
      auto_on_change: chk('st-onchange'), auto_on_game_exit: chk('st-onexit'),
      auto_quiet_seconds: +v('st-quiet'), auto_min_gap_minutes: +v('st-gap'), auto_interval_minutes: +v('st-interval'),
      keep_auto: +v('st-keep-auto'), keep_pre_restore: +v('st-keep-pre'), keep_manual: +v('st-keep-manual'),
      safety_backup_before_restore: chk('st-safety'), verify_after_backup: chk('st-verify'),
      open_browser: chk('st-browser'), port: +v('st-port'),
      max_backups: +v('st-max'), backup_before_launch: chk('st-prelaunch'), close_timeout_seconds: +v('st-close-wait'),
      launch_method: ($('input[name="st-launch"]:checked') || { value: 'battlenet' }).value,
    };
  }
  async function saveSettings(ev) {
    ev.preventDefault();
    try {
      state.settings = await busy('Saving settings…', () => api('/api/settings', { method: 'POST', body: { config: readSettingsForm() } }));
      renderSettings();
      toast('Settings saved.', 'ok');
      refreshAll();
    } catch (e) { toast(esc(e.message), 'error', 9000); }
  }

  // ------------------------------------------------------------------ events
  document.addEventListener('click', async ev => {
    const el = ev.target.closest('[data-action]');
    if (!el || el.tagName === 'INPUT') return;
    const a = el.dataset.action, id = el.dataset.id;
    if (el.tagName === 'A' && a !== 'none') ev.preventDefault();
    switch (a) {
      case 'close-modal': closeModal(); break;
      case 'backup-now': backupNow(''); break;
      case 'details': showDetails(id); break;
      case 'restore': showRestore(id); break;
      case 'do-restore': doRestore(id); break;
      case 'compare': compare(id); break;
      case 'verify': verify(id); break;
      case 'delete': deleteBackup(id); break;
      case 'reveal':
        try { await api('/api/open', { method: 'POST', body: { which: 'backup', id } }); } catch (e) { toast(esc(e.message), 'error'); }
        break;
      case 'open-folder':
        try { await api('/api/open', { method: 'POST', body: { which: el.dataset.which } }); } catch (e) { toast(esc(e.message), 'error'); }
        break;
      case 'save-note':
        try {
          await api(`/api/backups/${encodeURIComponent(id)}/update`, { method: 'POST', body: { note: $('#d-note').value } });
          toast('Note saved.', 'ok'); loadBackups(true);
        } catch (e) { toast(esc(e.message), 'error'); }
        break;
      case 'import': $('#import-file').click(); break;
      case 'export-all': exportAll(); break;
      case 'start-game': startGame(); break;
      case 'close-game': closeGame(); break;
      case 'reveal-file':
        try { await api('/api/open', { method: 'POST', body: { which: 'file', path: el.dataset.path } }); } catch (e) { toast(esc(e.message), 'error'); }
        break;
      case 'quit': quitApp(); break;
      case 'toggle-log':
        if (state.openLog.has(id)) state.openLog.delete(id); else state.openLog.add(id);
        renderLog();
        break;
      case 'pick-all': case 'pick-none': case 'pick-saves': {
        const box = $('#modal-body');
        $$('.pick-file', box).forEach(x => {
          x.checked = a === 'pick-all' || (a === 'pick-saves' && x.value.toLowerCase().endsWith('.w3z'));
        });
        if (box._update) box._update();
        break;
      }
      case 'pick': {
        const input = $('#' + el.dataset.target);
        try {
          const r = await api('/api/pick-folder', { method: 'POST', body: { initial: input.value || input.placeholder, title: 'Choose a folder' } });
          if (r.path) { input.value = r.path; $('#st-dirty').textContent = 'Unsaved changes'; }
        } catch (e) { toast(esc(e.message), 'error'); }
        break;
      }
      case 'clear-field':
        $('#' + el.dataset.target).value = '';
        $('#st-dirty').textContent = 'Unsaved changes';
        break;
      case 'settings-reset': renderSettings(); break;
      default: break;
    }
  });

  document.addEventListener('change', async ev => {
    const t = ev.target;
    if (t.id === 'd-pin') {
      try {
        await api(`/api/backups/${encodeURIComponent(t.dataset.id)}/update`, { method: 'POST', body: { pinned: t.checked } });
        toast(t.checked ? 'Pinned — this backup will never be removed automatically.' : 'Unpinned.', 'ok');
        loadBackups(true);
      } catch (e) { t.checked = !t.checked; toast(esc(e.message), 'error'); }
    } else if (t.id === 'st-startup') {
      try {
        const r = await busy(t.checked ? 'Adding to Windows startup…' : 'Removing from Windows startup…',
          () => api('/api/startup', { method: 'POST', body: { enabled: t.checked } }));
        t.checked = r.startup;
        toast(r.startup ? 'WC3 Save Backup will start with Windows.' : 'Removed from Windows startup.', 'ok');
      } catch (e) { t.checked = !t.checked; toast(esc(e.message), 'error', 9000); }
    } else if (t.closest('#settings-form')) {
      $('#st-dirty').textContent = 'Unsaved changes';
    } else if (t.id === 'import-file') {
      const f = t.files && t.files[0];
      t.value = '';
      importFile(f);
    }
  });
  document.addEventListener('input', ev => {
    if (ev.target.closest && ev.target.closest('#settings-form') && $('#st-dirty')) $('#st-dirty').textContent = 'Unsaved changes';
  });

  $('#backup-form').addEventListener('submit', ev => { ev.preventDefault(); backupNow($('#note').value); });
  $('#settings-form').addEventListener('submit', saveSettings);
  $('#bk-q').addEventListener('input', debounce(e => { state.bkFilter.q = e.target.value; renderBackups(); }, 150));
  $('#bk-kind').addEventListener('change', e => { state.bkFilter.kind = e.target.value; renderBackups(); });
  $('#bk-pc').addEventListener('change', e => { state.bkFilter.pc = e.target.value; renderBackups(); });
  $('#log-action').addEventListener('change', e => { state.logFilter.action = e.target.value; loadLog(); });
  $('#log-pc').addEventListener('change', e => { state.logFilter.pc = e.target.value; loadLog(); });
  $('#log-q').addEventListener('input', debounce(e => { state.logFilter.q = e.target.value; loadLog(); }, 300));

  // ------------------------------------------------------------------ start
  setTab(location.hash.slice(1) || 'dashboard');
  refreshStatus();
  api('/api/settings').then(s => { state.settings = s; }).catch(() => {});
  setInterval(() => { if (document.visibilityState === 'visible') refreshStatus(); }, 5000);
  setInterval(tickTimers, 1000);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') refreshStatus(); });
})();
