// SPDX-License-Identifier: AGPL-3.0-only
'use strict';
const $ = s => document.querySelector(s);
const main = $('#main'), dlg = $('#dlg');
let tab = 'now', timer = 0, typed = '', seq = 0;

// Everything from the server goes in as text, never as HTML.
function el(tag, props = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (k in e && k !== 'list') e[k] = v; else e.setAttribute(k, v);
  }
  e.append(...kids.flat(Infinity).filter(k => k != null && k !== false));
  return e;
}
const btn = (text, onclick, cls) => el('button', { type: 'button', className: cls || '', onclick }, text);
const link = (text, href) => el('a', { href, target: '_blank', rel: 'noopener noreferrer' }, text);
function toast(t) { const x = $('#toast'); x.textContent = t; x.className = 'on'; clearTimeout(toast.t); toast.t = setTimeout(() => x.className = '', 5000); }

// In the phone app with no server, requests go straight to the app instead of over the network.
const phone = window.RatrunPhone, waiting = {};
let calls = 0;
window.ratrunReply = (id, reply) => { waiting[id](reply); delete waiting[id]; };
function viaPhone(method, path, body) {
  const u = new URL(path, location.origin), id = ++calls;
  return new Promise(done => { waiting[id] = done; phone.call(id, method, u.pathname.replace('/api/cloud/', ''), JSON.stringify(Object.fromEntries(u.searchParams)), body ? JSON.stringify(body) : ''); });
}
async function api(method, path, body) {
  if (phone) {
    const { status, body: data } = await viaPhone(method, path, body);
    if (status >= 400) throw new Error(data.detail || 'Something went wrong');
    return data;
  }
  const r = await fetch(path, { method, headers: body ? { 'Content-Type': 'application/json' } : {}, body: body && JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (r.status === 401 && path !== '/login') { login(); throw new Error('Sign in first'); }
  if (!r.ok) throw new Error(typeof data.detail === 'string' ? data.detail
    : (data.detail || []).map(d => `${d.loc.at(-1)}: ${d.msg}`).join('. ') || 'Something went wrong');
  return data;
}
async function act(b, fn) {   // run a button's job, showing errors and blocking double taps
  b.disabled = true;
  dlg.querySelector('.err')?.remove();
  try { await fn(); } catch (e) {     // a message behind the pop-up would be easy to miss
    if (dlg.open) { const p = el('p', { className: 'failed err', role: 'alert' }, e.message); b.parentElement.before(p); p.scrollIntoView({ block: 'nearest' }); } else toast(e.message);
  } finally { b.disabled = false; }
}

const share = s => s == null ? '–' : s === 0 ? 'free' : s < 0.001 ? '<0.1%' : (s * 100).toFixed(1) + '%';
function when(ts) {
  const d = new Date(ts * 1000), now = new Date(), time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  const n = Math.round((new Date(now).setHours(0, 0, 0, 0) - new Date(d).setHours(0, 0, 0, 0)) / 864e5);
  return n === 0 ? 'Today ' + time : n === 1 ? 'Yesterday' : n < 7 && n > 0 ? d.toLocaleDateString([], { weekday: 'long' }) : d.toLocaleDateString();
}
const inDays = ts => { const h = (ts - Date.now() / 1000) / 3600; return h >= 36 ? Math.round(h / 24) + ' days' : Math.max(1, Math.round(h)) + ' hours'; };
function state(j) {
  if (j.status === 'done') return ['✓ Done', 'done'];
  if (j.status === 'failed') return ['✗ Failed', 'failed'];
  if (j.status === 'cancelled') return ['Cancelled', 'soft'];
  if (j.cancelling) return ['Stopping', ''];
  if (j.status === 'queued') return ['Waiting', 'soft'];
  return [j.percent == null ? 'Running' : j.percent + '%', ''];
}
function jobRow(j, history) {
  const [t, cls] = state(j);
  return el('button', { type: 'button', className: 'job', onclick: () => openJob(j) },
    el('b', {}, j.name), el('span', { className: 'r ' + cls }, t),
    el('span', { className: 'soft' }, [j.provider || 'Not placed yet', j.external && 'external', history && when(j.finished)].filter(Boolean).join(' · ')),
    el('span', { className: 'r soft' }, j.share == null ? '' : j.share === 0 ? 'free' : share(j.share) + ' used'));
}

function alertCard(a) {
  const answer = yes => async e => act(e.target, async () => { await api('POST', '/api/cloud/alerts/' + a.id, { yes }); show(); });
  const x = a.action;
  return el('div', { className: 'card' }, el('h3', {}, a.title), a.body && el('p', {}, a.body),
    (a.old || a.new) && el('details', {}, el('summary', {}, 'See the wording'),
      a.old && [el('p', { className: 'soft' }, 'Before'), el('pre', {}, a.old)],
      a.new && [el('p', { className: 'soft' }, 'Now'), el('pre', {}, a.new)]),
    a.url && el('p', {}, link('Open the page', a.url)),
    el('div', { className: 'row' }, x.resume || x.limit
      ? [btn('Approve', answer(true), 'primary'), btn(x.resume ? 'Keep off' : 'No', answer(false))]
      : btn('OK', answer(true))));
}

const pages = {
  async now() {
    const d = await api('GET', '/api/cloud/now');
    return [d.alerts.map(alertCard), d.jobs.map(j => jobRow(j)),
      !d.jobs.length && el('p', { className: 'empty' }, d.connected ? 'Nothing running or waiting.' : 'Connect a provider to start running jobs.'),
      !d.connected && btn('Connect a provider', () => go('providers'), 'primary')];
  },
  async history() {
    const d = await api('GET', '/api/cloud/history?q=' + encodeURIComponent(typed));
    const list = el('div', {}, d.jobs.map(j => jobRow(j, true)));
    if (!d.jobs.length) list.append(el('p', { className: 'empty' }, typed ? 'Nothing matches that.' : 'Finished jobs show up here.'));
    const more = jobs => btn('Show older', e => act(e.target, async () => {
      const n = await api('GET', `/api/cloud/history?q=${encodeURIComponent(typed)}&before=${jobs.at(-1).finished}`);
      e.target.remove(); list.append(...n.jobs.map(j => jobRow(j, true))); if (n.more) list.append(more(n.jobs));
    }));
    if (d.more) list.append(more(d.jobs));
    const box = el('input', { type: 'search', placeholder: 'Search, like failed or GitHub', ariaLabel: 'Search history', value: typed });
    box.addEventListener('input', () => { typed = box.value; clearTimeout(box.t); box.t = setTimeout(async () => { await show(); const n = main.querySelector('input'); n.focus(); n.setSelectionRange(typed.length, typed.length); }, 300); });
    return [box, list];
  },
  async repos() {
    const d = await api('GET', '/api/cloud/repos');
    if (!d.repos.length) return [el('p', { className: 'empty' }, 'Repos show up here after their first job.')];
    return d.repos.map(r => el('button', { type: 'button', className: 'job', onclick: () => openRepo(r) },
      el('b', {}, r.repo.split('/')[1] || r.repo), el('span', { className: 'r' }, r.public ? 'Free' : Math.round(r.minutes) + ' min'),
      el('span', { className: 'soft' }, [r.public == null ? 'Not checked yet' : r.public ? 'Public, runs on GitHub' : 'Private', r.autos.length && 'builds on push'].filter(Boolean).join(' · ')),
      el('span', { className: 'r ' + (r.autos.some(a => a.error) ? 'failed' : 'soft') }, r.autos.some(a => a.error) ? 'Needs a look' : r.public ? '' : 'this month')));
  },
  async providers() {
    const d = await api('GET', '/api/cloud/providers');
    return [guide(d.guide), d.providers.map(card), aiCard(d.ai), settingsCard(d)];
  },
};

const STATE = { ready: ['Ready', 'done'], full: ['Used up', 'warn'], paused: ['Paused', 'warn'], off: ['Off', 'soft'], 'no usage figure': ['Checking usage', 'soft'] };
function guide(rows) {
  const mark = r => el('td', { className: ['soft', '', 'done'][r.rating] }, ['No', 'OK', 'Best'][r.rating]);
  const notes = rows.flatMap(r => r.on.filter(o => o.note).map(o => [r.use, o]));
  return el('details', { className: 'card' }, el('summary', {}, 'Which provider is best for what?'),
    el('table', {}, el('thead', {}, el('tr', {}, el('td'), rows[0].on.map(o => el('th', { scope: 'col' }, o.name)))),
      el('tbody', {}, rows.map(r => el('tr', {}, el('th', { scope: 'row' }, r.use), r.on.map(mark))))),
    el('ul', { className: 'soft' }, notes.map(([use, o]) => el('li', {}, `${o.name}, ${use.toLowerCase().replace('apk', 'APK').replace('esp32', 'ESP32')}: ${o.note}.`))),
    el('p', { className: 'soft' }, 'You don\'t have to choose. Ratrun picks one that suits the job and has room.'));
}
function card(p) {
  if (!p.connected) return el('div', { className: 'card' }, el('div', { className: 'between' }, el('h3', {}, p.name), btn('Connect', () => connect(p), 'primary')),
    el('p', { className: 'soft' }, `Best for: ${p.best}.${p.needs_card ? ' Needs a credit or debit card.' : ''}`));
  const [t, cls] = STATE[p.state], s = p.stats, na = v => v == null ? 'not offered' : v;
  const edit = body => e => act(e.target, async () => { await api('PATCH', '/api/cloud/providers/' + p.id, body); show(); });
  const mins = v => v == null ? 'none yet' : v < 90 ? Math.round(v) + ' s' : Math.round(v / 60) + ' min';
  return el('div', { className: 'card' },
    el('div', { className: 'between' }, el('h3', {}, p.name), el('span', { className: cls }, t)),
    p.note && el('p', { className: 'warn' }, p.note),
    p.error && el('p', { className: 'failed' }, p.error),
    p.used_min != null && el('progress', { max: p.limit_min || 1, value: p.used_min, ariaLabel: p.name + ' minutes used' }),
    el('p', {}, p.used_min == null ? 'Getting your usage. This can take a few minutes.'
      : `${Math.round(p.used_min).toLocaleString()} of ${p.limit_min.toLocaleString()} minutes used`),
    el('p', { className: 'soft' }, `Resets in ${inDays(p.resets)}` + (p.runs_out ? `. Runs out in about ${inDays(p.runs_out)} at this pace` : '')),
    el('details', {}, el('summary', {}, 'Details'),
      el('ul', {},
        el('li', {}, `Best for: ${p.best}`),
        el('li', {}, `Account: ${p.account}`),
        el('li', {}, `Usage from: ${p.source}` + (p.checked ? `, checked ${when(p.checked)}` : '')),
        el('li', {}, `Charged this month: ${p.charged_usd == null ? 'not offered' : '$' + p.charged_usd.toFixed(2)}`),
        el('li', {}, `Ratrun jobs this month: ${s.runs}, ${s.failed || 0} failed, ${Math.round((s.wasted || 0) / (p.max_units / p.limit_min || 1))} minutes wasted`),
        el('li', {}, `Usual wait: ${mins(s.wait_s)}. Usual run: ${mins(s.run_s)}`),
        el('li', {}, `Most memory used: ${s.mem_mb ? Math.round(s.mem_mb) + ' MB' : 'none yet'}`),
        el('li', {}, `Docs read: ${p.pages} pages${p.scan ? `, ${p.scan}` : ''}`)),
      p.rules.length > 0 && el('details', {}, el('summary', {}, `Rules found (${p.rules.length})`), el('ul', {}, p.rules.map(r => el('li', {}, r.rule + ' ', link('source', r.url))))),
      el('div', { className: 'row' }, p.state === 'off' || p.state === 'paused' ? btn('Turn on', edit({ on: true })) : btn('Turn off', edit({ on: false })),
        btn('Limit and reset day', () => limits(p)), btn('Reconnect', () => connect(p)),
        btn('Disconnect', e => confirm(`Disconnect ${p.name}? This deletes its saved key from Ratrun.`) && act(e.target, async () => { await api('DELETE', '/api/cloud/providers/' + p.id); show(); })))));
}

function form(title, fields, submit, label, before) {
  const f = el('form', { onsubmit: e => { e.preventDefault(); act(f.querySelector('.primary'), async () => {
    const v = {}; for (const x of f.elements) if (x.name) v[x.name] = x.type === 'checkbox' ? x.checked : x.value;
    await submit(v); dlg.close(); show(); }); } },
    el('h3', {}, title), before, fields.map(x => {
      const id = 'f-' + x.name;
      if (x.type === 'checkbox') return el('label', { className: 'check' }, el('input', { type: 'checkbox', name: x.name }), x.label);
      const i = x.options ? el('select', { id, name: x.name }, x.options.map(([v, t]) => el('option', { value: v }, t)))
        : el(x.multiline ? 'textarea' : 'input', { id, name: x.name, rows: x.multiline && 4, type: x.multiline ? null : x.secret ? 'password' : x.type || 'text', autocomplete: 'off', required: !x.optional, value: x.value ?? '', placeholder: x.hint || '', autocapitalize: 'off', spellcheck: false, min: x.min, max: x.max, maxLength: x.maxLength || 100000, step: x.type === 'number' ? 'any' : null });
      return [el('label', { htmlFor: id }, x.label + (x.optional && !x.options ? ' (optional)' : '')), i];
    }),
    el('div', { className: 'row' }, el('button', { type: 'submit', className: 'primary' }, label), btn('Close', () => dlg.close())));
  dlg.replaceChildren(f); if (!dlg.open) dlg.showModal(); return f;
}
const connect = p => form('Connect ' + p.name, p.fields, async v => { await api('POST', `/api/cloud/providers/${p.id}/connect`, v); phone?.askNotify(); }, 'Connect',
  [el('p', {}, link('Open the token page', p.token_url)), el('ol', {}, p.steps.map(s => el('li', {}, s)))]);
const limits = p => form(p.name + ' limit', [
  { name: 'max_units', label: `Free ${p.unit} a month`, type: 'number', value: p.max_units, min: 0 },
  { name: 'reset_day', label: 'Day of the month it resets', type: 'number', value: p.reset_day, min: 1, max: 31 }],
  v => api('PATCH', '/api/cloud/providers/' + p.id, { max_units: +v.max_units, reset_day: +v.reset_day }), 'Save');

function aiCard(ai) {
  const setup = () => {
    const f = form('Connect your AI', [
      { name: 'kind', label: 'AI', options: Object.entries(ai.kinds).map(([k, v]) => [k, v.name]) },
      { name: 'key', label: 'API key', secret: true, optional: true },
      { name: 'base', label: 'Web address', optional: true, hint: 'http://localhost:11434/v1' },
      { name: 'fast', label: 'Cheap model, for first checks' }, { name: 'strong', label: 'Stronger model, for second checks', optional: true }],
      v => api('PUT', '/api/cloud/ai', v), 'Connect',
      el('p', { className: 'soft' }, 'Your key is stored encrypted on this server. The AI service charges you directly.'));
    const e = f.elements, sync = () => { const k = ai.kinds[e.kind.value]; e.fast.value = k.fast; e.strong.value = k.strong; const c = e.kind.value === 'compatible'; e.base.hidden = !c; e.base.previousSibling.hidden = !c; };
    e.kind.addEventListener('change', sync); sync();
  };
  return el('div', { className: 'card' }, el('div', { className: 'between' }, el('h3', {}, 'AI rule checker'), el('span', { className: ai.using ? 'done' : 'soft' }, ai.using ? 'On' : 'Off')),
    el('p', {}, ai.using ? `${ai.kinds[ai.using.kind].name}, about $${ai.spent.toFixed(2)} of $${ai.cap.toFixed(2)} this month` : 'Without it, Ratrun pauses a provider and asks you when its rules change.'),
    el('div', { className: 'row' }, btn(ai.using ? 'Change' : 'Connect your AI', setup, ai.using ? '' : 'primary'),
      btn('Monthly budget', () => form('Monthly AI budget', [{ name: 'ai_cap', label: 'US dollars', type: 'number', value: ai.cap, min: 0, max: 1000 }], v => api('PATCH', '/api/cloud/settings', { ai_cap: +v.ai_cap }), 'Save')),
      ai.using && btn('Turn off', e => act(e.target, async () => { await api('DELETE', '/api/cloud/ai'); show(); }))));
}
const phoneCard = () => el('div', { className: 'card' }, el('h3', {}, 'Running on this phone'),
  el('p', {}, 'New pushes are noticed within about a minute while Ratrun is open, and about every 15 minutes when it\'s closed.'),
  el('p', { className: 'soft' }, 'If builds start late, let Ratrun run in the background in your battery settings.'),
  el('div', { className: 'row' }, btn('Battery settings', () => phone.battery()), btn('Check an email', checkEmail), btn('Use a server instead', () => phone.server())));
const checkEmail = () => form('Check a provider email', [{ name: 'text', label: 'Paste it, including the From line', multiline: true }], async v => toast((await api('POST', '/api/cloud/paste-email', v)).result), 'Check');
const settingsCard = d => phone ? phoneCard() : el('div', { className: 'card' }, el('h3', {}, 'Alerts and emails'),
  el('p', {}, d.ntfy ? 'Phone alerts are on.' : 'Get a phone alert when a job fails or a provider changes its rules.'),
  el('div', { className: 'row' },
    btn('Phone alerts', () => form('Phone alerts', [{ name: 'ntfy', label: 'ntfy topic address', value: d.ntfy, optional: true, hint: 'https://ntfy.sh/a-long-secret-name' }, { name: 'public_url', label: "Ratrun's address, to open from an alert", value: d.public_url, optional: true }], v => api('PATCH', '/api/cloud/settings', v), 'Save')),
    btn('Check an email', checkEmail)),
  el('p', {}, el('a', { href: '/fleet' }, 'My machines')),
  navigator.userAgent.includes('RatrunApp') && el('p', {}, el('a', { href: 'ratrun:switch' }, 'Use a different server, or none')));

// Lists the files a repo needs before providers can build it, each one tap away on GitHub.
function setup(job, files) {
  const start = check => async e => act(e.target, async () => {
    const r = await api('POST', '/api/cloud/jobs', { ...job, check });
    if (r.missing) { setup(job, r.missing); toast('Not there yet'); throw new Error('Still missing: ' + r.missing.map(f => f.path).join(', ')); }
    dlg.close(); go('now');
  });
  dlg.replaceChildren(el('div', {}, el('h3', {}, 'One-time setup for this repo'),
    el('p', {}, 'Providers need a small file in the repo. Tap to open it on GitHub, then tap Commit changes.'),
    files.map(f => el('div', { className: 'card' }, el('b', {}, f.provider), el('p', { className: 'soft' }, f.path),
      f.merge && el('p', { className: 'warn' }, 'This repo already has this file, so you\'ll need to merge the two.'),
      el('p', {}, link(f.merge ? 'Edit it on GitHub' : 'Add it on GitHub', f.url)),
      el('details', {}, el('summary', {}, 'If the page opens empty, copy this in'), el('pre', {}, f.text)))),
    el('div', { className: 'row' }, btn("I've added it, run the job", start(true), 'primary'), btn('Run anyway', start(false)), btn('Close', () => dlg.close()))));
  if (!dlg.open) dlg.showModal();
}

// Each one saves what it makes to $RATRUN_OUT, or there'd be nothing to download.
const KINDS = {
  android: { name: 'Android app (APK)', image: 'ghcr.io/cirruslabs/android-sdk:34', cmd: 'chmod +x gradlew && ./gradlew assembleDebug && find . -path "*/outputs/apk/*" -name "*.apk" -exec cp {} "$RATRUN_OUT" \\;' },
  web: { name: 'Website (npm)', image: 'node:22', cmd: 'npm ci && npm run build && for d in dist build out; do if [ -d $d ]; then cp -r $d "$RATRUN_OUT"; fi; done' },
  firmware: { name: 'ESP32 firmware (PlatformIO)', image: 'python:3.12', cmd: 'pip install -q platformio && pio run && cd .pio/build && find . -name "firmware.bin" -exec cp --parents {} "$RATRUN_OUT" \\;' },
  tests: { name: 'Tests (npm)', image: 'node:22', cmd: 'npm ci && npm test' },
  data: { name: 'Data crunching (Python)', image: 'python:3.12', cmd: 'pip install -q -r requirements.txt && python main.py', batch: true },
  other: { name: 'Something else', image: 'ubuntu:24.04', cmd: '' },
};
let repoNames = null;
async function newJob() {
  const f = form('New job', [
    { name: 'repo', label: 'Repo', hint: 'owner/name' },
    { name: 'kind', label: 'What are you building?', options: Object.entries(KINDS).map(([k, v]) => [k, v.name]) },
    { name: 'cmd', label: 'Command', multiline: true, maxLength: 500 },
    { name: 'name', label: 'Name', optional: true }, { name: 'image', label: 'Docker image', value: 'ubuntu:24.04' },
    { name: 'ref', label: 'Branch', optional: true }, { name: 'max_minutes', label: 'Longest it can run, in minutes', type: 'number', value: 30, min: 1, max: 360 },
    { name: 'provider', label: 'Provider', options: [['', 'Pick for me'], ['github', 'GitHub'], ['circleci', 'CircleCI'], ['google', 'Google']] },
    { name: 'on_push', type: 'checkbox', label: 'Build on every push' },
    { name: 'batch', type: 'checkbox', label: "This isn't building or testing the repo (for example, crunching data). GitHub doesn't allow that, so it goes elsewhere." }],
    async v => {
      const { kind, ...rest } = v, job = { ...rest, max_minutes: +v.max_minutes }, r = await api('POST', '/api/cloud/jobs', { ...job, check: true });
      tab = 'now';
      if (r.missing) { setTimeout(() => setup(job, r.missing)); }
    }, 'Run');
  const fill = () => { const k = KINDS[f.elements.kind.value]; f.elements.cmd.value = k.cmd; f.elements.image.value = k.image; f.elements.batch.checked = !!k.batch; };
  f.elements.kind.addEventListener('change', fill); fill();
  const pick = (name, id, values) => { const i = f.elements[name]; f.querySelector('#' + id)?.remove(); f.append(el('datalist', { id }, values.map(value => el('option', { value })))); i.setAttribute('list', id); };
  pick('image', 'images', ['ubuntu:24.04', 'node:22', 'python:3.12', 'ghcr.io/cirruslabs/android-sdk:34']);
  repoNames ??= (await api('GET', '/api/cloud/repo-names').catch(() => ({ names: [] }))).names;
  if (repoNames.length) pick('repo', 'repos', repoNames); else repoNames = null;
}

function openRepo(r) {
  dlg.replaceChildren(el('div', {}, el('h3', {}, r.repo),
    r.public ? el('p', {}, 'Public, so it runs free on GitHub.')
      : r.by.length ? [el('p', {}, 'Free minutes used this month:'), el('ul', {}, r.by.map(b => el('li', {}, `${b.provider}: ${Math.round(b.minutes)} min, ${share(b.share)} of its allowance`)))]
        : el('p', {}, 'No free minutes used this month.'),
    r.autos.map(a => el('div', { className: 'card' }, el('b', {}, a.name), el('p', { className: 'soft' }, `Builds every push to ${a.branch}`), el('pre', {}, a.cmd),
      a.error && el('p', { className: 'failed' }, a.error),
      btn('Stop building on push', e => act(e.target, async () => { await api('DELETE', '/api/cloud/on-push/' + a.id); dlg.close(); show(); })))),
    el('div', { className: 'row' }, btn('New job for this repo', () => { newJob(); dlg.querySelector('[name=repo]').value = r.repo; }), btn('Close', () => dlg.close()))));
  dlg.showModal();
}

async function openJob(j) {
  const [t, cls] = state(j), log = el('pre', { hidden: true }), cloud = j.kind === 'cloud', live = ['queued', 'starting', 'running'].includes(j.status);
  dlg.replaceChildren(el('div', {}, el('h3', {}, j.name), el('p', { className: cls }, t),
    el('p', { className: 'soft' }, [j.provider, j.repo, j.commit, live && j.status !== 'queued' && j.step].filter(Boolean).join(' · ')),
    j.status === 'queued' && el('p', {}, j.reason || 'Starting soon.'), j.error && el('p', { className: 'failed' }, j.error),
    log, j.url && el('p', {}, link('Open on ' + j.provider, j.url)),
    el('div', { className: 'row' },
      cloud && !j.external && j.status !== 'queued' && btn('Log', e => act(e.target, async () => { const r = await api('GET', `/api/cloud/jobs/${j.id}/log`); log.hidden = false; log.textContent = r.log || (live ? 'No log yet. Some providers only share it at the end.' : 'The log is empty or has been deleted.'); log.scrollTop = log.scrollHeight; })),
      live && !j.external && btn('Cancel job', e => act(e.target, async () => { await api('POST', cloud ? `/api/cloud/jobs/${j.id}/cancel` : `/api/jobs/${j.id}/cancel`); dlg.close(); show(); })),
      cloud && !live && !j.external && btn('Run again', e => act(e.target, async () => { await api('POST', `/api/cloud/jobs/${j.id}/again`); dlg.close(); go('now'); }), 'primary'),
      btn('Close', () => dlg.close()))));
  dlg.showModal();
}

function login() {
  clearTimeout(timer); $('#tabs').hidden = $('#new').hidden = true; if (dlg.open) dlg.close();
  const i = el('input', { id: 'tok', autocomplete: 'off', inputMode: 'numeric', required: true });
  const lab = el('label', { htmlFor: 'tok' }, 'Code'), help = el('p', { className: 'soft' }, 'To get a code, run this on the Linux machine: sudo ratrun pair');
  const swap = btn('Use the admin token', () => { i.type = 'password'; i.inputMode = 'text'; i.value = ''; lab.textContent = 'Admin token'; help.hidden = swap.hidden = true; i.focus(); });
  main.replaceChildren(el('form', { onsubmit: e => { e.preventDefault(); act(e.target.querySelector('button'), async () => { await api('POST', '/login', { token: i.value }); location.reload(); }); } },
    lab, i, help, el('div', { className: 'row' }, el('button', { type: 'submit', className: 'primary' }, 'Sign in'), swap)));
}
// The Android back button asks this first. True means it was dealt with here.
window.ratrunBack = () => { if (dlg.open) { dlg.close(); return true; } if (tab !== 'now') { go('now'); return true; } return false; };
function go(t) { tab = t; show(); }
async function show() {
  clearTimeout(timer); const mine = ++seq;
  try {
    const kids = (await pages[tab]()).flat(3).filter(Boolean);
    if (mine !== seq) return;
    $('#tabs').hidden = $('#new').hidden = false;
    for (const b of document.querySelectorAll('nav button')) b.dataset.tab === tab ? b.setAttribute('aria-current', 'page') : b.removeAttribute('aria-current');
    main.replaceChildren(...kids);
  } catch (e) { if (e.message !== 'Sign in first') toast(e.message); else return; }
  if (tab === 'now') timer = setTimeout(tickle, 5000);
}
// Don't redraw while someone is reading or typing.
function tickle() { if (dlg.open || document.hidden || main.querySelector('details[open]')) timer = setTimeout(tickle, 5000); else show(); }
$('#new').onclick = () => newJob();
$('#tabs').onclick = e => e.target.dataset.tab && go(e.target.dataset.tab);
show();
