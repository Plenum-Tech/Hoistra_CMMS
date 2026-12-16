/* The CMMS server: the session, one read of every record, writes through the API, files, and the sign-in screen.
   The access token lives in memory only and the refresh token in localStorage, as Hoistra's own front end keeps them:
   a reload signs back in with the refresh token, and a 401 is refreshed once before the sign-in screen shows. */
const RT_KEY = 'hoistra.cmms.refresh';
const SCOPE_KEY = 'hoistra.cmms.scope';
const API = { on: false, token: '', msg: '', ro: false, authMode: '', teamsEditable: false, verifySources: [], blds: [], imports: null, writing: false, refreshing: null, loaded: false, urls: {},
  role: {}, company: {}, companies: [], pages: null, places: {}, scopeOptions: { countries: [], portfolios: [] }, poLimit: null, cache: {}, loading: {}, scope: (() => { try { return JSON.parse(localStorage.getItem(SCOPE_KEY) || '{}') || {}; } catch (e) { return {}; } })() };
class ApiError extends Error { constructor(status, message, body) { super(message); this.status = status; this.errors = (body && body.errors) || {}; this.refs = (body && body.refs) || []; } }
/* The server's own words: the CMMS answers {message}, Hoistra's sign-in {detail: {error}}. */
function errText(b, status) { const d = b && b.detail; if (b && typeof b.message === 'string' && b.message) return b.message; if (typeof d === 'string') return d; if (d && (d.error || d.message)) return d.error || d.message; if (Array.isArray(d) && d[0] && d[0].msg) return d.map(x => x.msg).join(' '); return 'The server answered ' + status + '. Nothing was changed.'; }
const isUuid = v => /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(String(v || ''));

async function apiFetch(path, o) {
  o = o || {}; const h = {}; let body = o.body; if (API.token && !o.open) h.Authorization = 'Bearer ' + API.token; const sc = API.scope || {}; if (sc.company) h['X-Acting-Organization-Id'] = sc.company; if (sc.country) h['X-Scope-Country'] = sc.country; if (sc.portfolio) h['X-Scope-Portfolio'] = sc.portfolio; if (sc.building) h['X-Scope-Building'] = sc.building;
  if (body !== undefined && !(body instanceof FormData)) { h['Content-Type'] = 'application/json'; body = JSON.stringify(body); }
  let res; try { res = await fetch(path, { method: o.method || (body !== undefined ? 'POST' : 'GET'), headers: h, body, signal: o.signal }); } catch (e) { throw new ApiError(0, 'The CMMS server cannot be reached. Check the connection and try again.'); }
  if (res.status === 401 && !o.open) { if (!o.retried && await refreshSession()) return apiFetch(path, Object.assign({}, o, { retried: true })); signedOut('Your session has ended. Sign in again.'); throw new ApiError(401, 'Your session has ended. Sign in again.'); }
  if (o.raw && res.ok) return res;
  let data = null; try { data = await res.json(); } catch (e) { data = null; }
  if (!res.ok) throw new ApiError(res.status, errText(data, res.status), data);
  return data;
}
/* One refresh at a time, across tabs too: the refresh token rotates, so it is read again once the lock is held. */
function refreshSession() {
  if (API.refreshing) return API.refreshing;
  const go = async () => { const rt = localStorage.getItem(RT_KEY); if (!rt) return false; try { const r = await apiFetch('/api/auth/refresh', { body: { refresh_token: rt }, open: true }); const t = (r && r.tokens) || r || {}; if (!t.access_token) return false; API.token = t.access_token; if (t.refresh_token) localStorage.setItem(RT_KEY, t.refresh_token); return true; } catch (e) { if (e.status && e.status < 500 && localStorage.getItem(RT_KEY) === rt) localStorage.removeItem(RT_KEY); return false; } };
  let p; try { p = navigator.locks && navigator.locks.request ? navigator.locks.request('hoistra.cmms.refresh', go) : go(); } catch (e) { p = go(); }
  API.refreshing = Promise.resolve(p).finally(() => { API.refreshing = null; }); return API.refreshing;
}

/* Every record the signed-in person may see, for every building or the one chosen in the top bar. Replaces D, TODAY and ME. */
async function reload() {
  /* The scope bar (country, portfolio, building) travels as Hoistra's own headers on every call, so the server narrows everything. */
  /* The work order on screen is read again in full alongside the lists, so its updates and files are there when the page is drawn. */
  const openWo = UI.drawer && UI.drawer.e === 'wo' ? UI.drawer.id : ''; const [x, full] = await Promise.all([apiFetch('/api/bootstrap'), openWo ? apiFetch('/api/records/wo/' + encodeURIComponent(openWo)).catch(() => null) : null]); const b = (API.scope || {}).building || '';
  Object.keys(D).forEach(k => { D[k] = (x.records && x.records[k]) || []; });
  TODAY = x.today || TODAY; const me = x.me || {}; Object.assign(ME, { id: me.id || '', name: me.name || me.email || '', email: me.email || '', initials: initials(me.name || me.email || ''), isAdmin: !!me.isAdmin, role: me.role || '' });
  API.ro = !!x.readOnly; API.authMode = x.authMode || ''; API.teamsEditable = !!x.teamsEditable; API.verifySources = x.verifySources || [];
  const sp = x.spec || {}; API.labels = sp.labels || null; Object.assign(REQ, sp.req || {}); Object.assign(CHECKLISTS, sp.checklists || {}); API.certList = sp.certTypes || []; API.certTypes = {}; API.certList.forEach(t => { if (!API.certTypes[t.code]) API.certTypes[t.code] = t; }); API.certCountries = new Set(API.certList.map(t => t.country)).size;
  /* The building menu lists every building, also while the records are narrowed to one. */
  /* The building menu lists the buildings of the chosen country and portfolio, also while one building is chosen. */
  if (!b) API.blds = D.buildings.map(r => ({ id: r.id, name: r.name })); else D.buildings.forEach(r => { const i = API.blds.findIndex(x2 => x2.id === r.id); if (i < 0) API.blds.push({ id: r.id, name: r.name }); else API.blds[i].name = r.name; });
  UI.bld = b && get('building', b) ? b : 'all'; API.role = x.role || {}; API.company = x.company || {}; API.companies = x.companies || []; API.pages = Array.isArray(me.pages) ? me.pages : null; API.places = x.places || {}; API.scopeOptions = x.scopeOptions || { countries: [], portfolios: [] }; API.poLimit = x.poApprovalLimit == null ? null : Number(x.poApprovalLimit); API.was = API.cache; API.cache = {};
  if (full) { const w = get('wo', openWo); if (w) Object.assign(w, full, { light: false }); }
  if (!API.loaded) { UI.calMonth = TODAY.slice(0, 7); API.loaded = true; }
  if (UI.assetPage && !get('asset', UI.assetPage)) UI.assetPage = null; if (UI.personPage && !get('person', UI.personPage)) UI.personPage = null; if (UI.drawer && !get(UI.drawer.e, UI.drawer.id)) UI.drawer = null; UI.stack = UI.stack.filter(s => get(s.e, s.id));
  API.on = true; return x;
}
/* One write: send it, read the records again, and hand back {result, undo}. */
async function write(path, body, method) { const r = await apiFetch(path, { method: method || 'POST', body: body || {} }); await afterWrite(); return r; }
/* After a save the lists are read again, and so is whatever else is on screen (SOPs, the open profile), so "saved" never sits above the old version. */
async function afterWrite() { const ks = Object.keys(API.cache).filter(k => API.urls[k] && (k === 'sops' || k === 'person:' + UI.personPage || (!!UI.drawer && UI.drawer.e === 'building' && (k === 'bdocs:' + UI.drawer.id || k === 'bform:' + UI.drawer.id)))); const [, ...got] = await Promise.all([reload(), ...ks.map(k => apiFetch(API.urls[k]).catch(() => null))]); ks.forEach((k, i) => { if (got[i]) API.cache[k] = got[i]; }); }
const doAction = (name, body) => write('/api/actions/' + name, body);
const saveRec = (e, data, id, extra) => write('/api/records/' + e + (id ? '/' + encodeURIComponent(id) : ''), Object.assign({ data }, extra || {}), id ? 'PATCH' : 'POST');
/* A file goes up first; the record then points at its document_id. A building's document goes up with its type and note (extra) and is filed at once. */
async function fileUp(file, building, priv, extra) { const fd = new FormData(); fd.append('file', file); if (building && isUuid(building)) fd.append('building', building); if (priv) fd.append('private', '1'); Object.entries(extra || {}).forEach(([k, v]) => { if (v) fd.append(k, v); }); return apiFetch('/api/files', { body: fd }); }
async function upload(file, building, priv, extra) { return (await fileUp(file, building, priv, extra)).result; }
/* Files need the bearer token, so they are fetched and shown from a blob URL rather than linked. */
async function openFile(url, name) {
  const w = window.open('', '_blank'); try { const res = await apiFetch(url, { raw: true }); const blob = await res.blob(); const u = URL.createObjectURL(blob); if (w) w.location.href = u; else { const a = document.createElement('a'); a.href = u; a.download = name || 'file'; document.body.appendChild(a); a.click(); a.remove(); } setTimeout(() => URL.revokeObjectURL(u), 60000); } catch (e) { if (w) w.close(); toast(e.message); }
}

/* A read the page needs but the bootstrap does not carry (Home figures, SOPs, a person's profile): fetched once, then the page draws again. */
function need(key, url) {
  API.urls[key] = url;
  if (key in API.cache) return API.cache[key]; if (!API.loading[key]) { API.loading[key] = true; const into = API.cache; apiFetch(url).then(x => { into[key] = x; }).catch(e => { into[key] = { error: e.message || 'Could not read this.' }; }).finally(() => { delete API.loading[key]; if (API.on) keepTyped(render); }); }
  /* While it is read again after a save, what was on screen stays. Changing company or scope empties it first. */
  const w = (API.was || {})[key]; if (w && !w.error) return w;
  return null;
}
/* A page drawn again while a form is open keeps what was typed into it, even before the field was left. */
function keepTyped(fn) {
  /* The small forms on a page or in a record: anything changed since they were drawn is put back, a chosen file included. */
  const kf = f => f.dataset.form + '|' + (f.dataset.id || ''); const kept = []; document.querySelectorAll('form[data-form]:not(.modal)').forEach(f => [...f.elements].forEach(x => { if (!x.name) return; const ch = x.type === 'file' ? x.files.length > 0 : x.type === 'checkbox' || x.type === 'radio' ? x.checked !== x.defaultChecked : x.tagName === 'SELECT' ? x.selectedIndex !== Math.max(0, [...x.options].findIndex(o => o.defaultSelected)) : x.value !== x.defaultValue; if (ch) kept.push([kf(f), x]); }));
  const box = document.querySelector('.modal'); const vals = {}; if (box && box.matches('form[data-form=save]') && F[box.dataset.e] && UI.modal) UI.modal.draft = Object.assign(UI.modal.draft || {}, readForm(box, box.dataset.e), box.elements._why ? { _why: box.elements._why.value } : {});
  /* Rows without a name of their own (a use and its share, a picked file and its note) are kept the way their form keeps them. */
  if (box && UI.modal && box.matches('form[data-form=bld-add]')) keepBld(box); else if (box && UI.modal && box.matches('form[data-form=save], form[data-form=complete]') && (UI.modal.atts || UI.modal.proof)) keepRows(box);
  if (box) box.querySelectorAll('input[name], select[name], textarea[name]').forEach(x => { if (x.tagName === 'SELECT' && !x.value && ((UI.modal || {}).draft || {})[x.name]) return; /* its choices had not arrived yet */ if (!['file', 'radio', 'checkbox', 'hidden'].includes(x.type)) vals[x.name] = x.value; });
  fn(); const nb = document.querySelector('.modal'); if (nb) Object.entries(vals).forEach(([k, v]) => { const x = nb.querySelector(`[name="${k}"]`); if (x && x.type !== 'file') x.value = v; });
  if (!kept.length) return; const now = new Map([...document.querySelectorAll('form[data-form]:not(.modal)')].map(f => [kf(f), f]));
  kept.forEach(([k, old]) => { const f = now.get(k); const x = f && [...f.elements].find(y => y.name === old.name && y.type === old.type && (y.type !== 'radio' && y.type !== 'checkbox' || y.value === old.value)); if (!x || x === old) return; if (x.type === 'file') x.replaceWith(old); else if (x.type === 'radio' || x.type === 'checkbox') x.checked = old.checked; else x.value = old.value; const t = x.type === 'file' ? old : x; if (['pick-show', 'adoc-kind'].includes(t.dataset.change)) t.dispatchEvent(new Event('change', { bubbles: true })); });
}
/* Narrow every page by country, portfolio or building; a Hoistra super admin also chooses the company first. Choosing a level clears the levels under it; "All" clears that level. */
async function setScope(level, value) {
  const sc = Object.assign({}, API.scope); sc[level] = value || ''; if (level === 'company') { UI.imp = null; UI.book = null; chatReset(); sc.country = ''; sc.portfolio = ''; sc.building = ''; API.imports = null; UNDO.id = null; } if (level === 'country') { sc.portfolio = ''; sc.building = ''; } if (level === 'portfolio') sc.building = '';
  Object.keys(sc).forEach(k => { if (!sc[k]) delete sc[k]; }); API.scope = sc; API.cache = {}; localStorage.setItem(SCOPE_KEY, JSON.stringify(sc));
  UI.drawer = null; UI.stack = []; UI.assetPage = null; UI.personPage = null; UI.gap = null; setHash(route()); try { await reload(); } catch (e) { failed(e); } render();
}
/* One write at a time. While one is on its way a second click does nothing, and the control that sent it is disabled. */
async function busy(el, fn, where) {
  if (API.writing) return; if (API.ro) { toast('Connected read-only: changes are switched off.'); return; }
  API.writing = true; const els = el ? (el.tagName === 'FORM' ? Array.from(el.querySelectorAll('button')) : [el]) : [];
  if (el && !UI.focus) UI.focus = focusKey(el.tagName === 'FORM' ? el.querySelector('button:not([type=button])') || el : el); els.forEach(x => { x.disabled = true; }); if (el) el.setAttribute('aria-busy', 'true'); document.documentElement.classList.add('busy');
  try { return await fn(); } catch (e) { failed(e, where); } finally { API.writing = false; document.documentElement.classList.remove('busy'); els.forEach(x => { if (x.isConnected) x.disabled = false; }); if (el && el.isConnected) el.removeAttribute('aria-busy'); }
}
/* What the server said no to: under its field in the open form, as a list of the records in the way, or in a message. */
function failed(e, where) {
  if (!e || e.status === 401) return; if (!(e instanceof ApiError)) { console.warn(e); toast('Something went wrong on this page. Nothing was saved.'); return; }
  if (where === 'modal' && UI.modal) {
    if (e.status === 422 && Object.keys(e.errors).length) { const m = UI.modal; const box = document.querySelector('.modal'); const shown = k => !!(box && box.querySelector(`[name="${k}"], #f_${k}`)); const errs = {}; const rest = []; const alias = { region: 'state' }; Object.entries(e.errors).forEach(([k, t]) => { const k2 = shown(k) ? k : alias[k] && shown(alias[k]) ? alias[k] : ''; if (k2) errs[k2] = t; else rest.push(t); }); m.errs = errs; m.error = rest.map(esc).join(' '); const k = Object.keys(errs)[0]; UI.focus = k ? fieldSel(k) : ''; renderLayer(); return; }
    /* A refusal (409, 403) is said in a toast; the records in the way stay listed in the form so they can be opened. */
    if (e.status === 409 || e.status === 403) { const rs = e.refs.filter(x => get(x.e, x.id)); if (rs.length) { UI.modal.error = 'Still linked: ' + rs.slice(0, 6).map(x => chip(x.e, x.id)).join(' ') + (rs.length > 6 ? ' and more' : ''); renderLayer(); } toast(e.message); return; }
    UI.modal.error = esc(e.message); UI.modal.errs = {}; renderLayer(); return;
  }
  toast(e.message);
}

/* ---------- signing in and out ---------- */
async function signIn(f) {
  const email = f.elements.email.value.trim(), password = f.elements.password.value; if (!email || !password) { API.msg = 'Enter your email and password.'; return showSignIn(); }
  const btn = f.querySelector('button'); if (btn) btn.disabled = true;
  try { const r = await apiFetch('/api/auth/login', { body: { email, password }, open: true }); const t = (r && r.tokens) || {}; if (!t.access_token) throw new ApiError(500, 'Sign-in did not return a session.'); API.token = t.access_token; if (t.refresh_token) localStorage.setItem(RT_KEY, t.refresh_token); else localStorage.removeItem(RT_KEY); API.msg = ''; const go1 = f.querySelector('button[type=submit]'); if (go1) go1.textContent = 'Signing in…'; await reload(); if (API.companies.length > 1) return showCompanies(true); render(); const m = document.getElementById('main'); if (m) m.focus(); }
  catch (e) { API.on = false; API.msg = e.message; showSignIn(); }
}
async function signOut() { const rt = localStorage.getItem(RT_KEY); try { await apiFetch('/api/auth/logout', { body: rt ? { refresh_token: rt } : {} }); } catch (e) { /* signed out here whatever the server says */ } API.scope = {}; localStorage.removeItem(SCOPE_KEY); signedOut(''); /* the next person starts with their own records */ }
function signedOut(msg) {
  UI.picking = null; API.on = false; API.token = ''; API.cache = {}; API.was = {}; API.msg = msg || ''; API.imports = null; localStorage.removeItem(RT_KEY); Object.keys(D).forEach(k => { D[k] = []; });
  Object.assign(ME, { id: '', name: '', email: '', initials: '', isAdmin: false }); Object.assign(UI, { drawer: null, stack: [], modal: null, imp: null, gap: null, nav: false, assetPage: null }); chatReset(); HO.st = null; UI.orch.open = false; UNDO.id = null; showSignIn();
}
function showSignIn() {
  const t = document.getElementById('toast'); if (t) { t.hidden = true; t.innerHTML = ''; } layer.innerHTML = ''; document.documentElement.classList.remove('dockopen', 'modalopen'); document.title = 'Sign in · Hoistra CMMS';
  const local = API.authMode === 'local';
  app.innerHTML = `<main class="gate" id="main" tabindex="-1"><section class="gside"><div class="brand"><span class="mark"><i></i></span><span><strong>Hoistra</strong><small>CMMS</small></span></div><div class="gsay"><h1>The work behind your buildings</h1><p>Jobs, assets, vendors and certificates, kept on the same records as Hoistra. What you change here shows there.</p></div></section>
    <section class="gform"><form data-form="signin" novalidate aria-labelledby="sit"><h2 id="sit">Sign in</h2><p class="note">${local ? 'Local test copy: example data, not Hoistra’s accounts. Sign in as asha.patel@example.com with the password in CMMS_SEED_ADMIN_PASSWORD (Hoistra_CMMS/.env).' : 'Use your Hoistra account.'}</p>${API.msg ? `<div class="banner risk" role="alert">${ic('alert')}<div>${esc(API.msg)}</div></div>` : ''}<div class="fl"><label for="si_email">Email</label><input id="si_email" name="email" type="email" autocomplete="username" inputmode="email" required></div><div class="fl"><label for="si_pw">Password</label><input id="si_pw" name="password" type="password" autocomplete="current-password" required></div><button class="btn ink" type="submit">Continue</button>${local ? '' : '<p class="note">New accounts and forgotten passwords are handled in Hoistra.</p>'}</form></section></main>`;
  const i = document.getElementById('si_email'); if (i) i.focus();
}
/* ---------- which company: a Hoistra super admin belongs to none of them, so they choose one after signing in, as in Hoistra ---------- */
function showCompanies(first) { UI.picking = { first: !!first, q: '' }; UI.drawer = null; UI.modal = null; UI.nav = false; layer.innerHTML = ''; drawCompanies(); const t = document.getElementById(API.companies.length > 6 ? 'coq' : 'cot'); if (t) t.focus(); }
function filterCompanies(q) { UI.picking.q = q; const box = document.getElementById('colist'); if (box) box.innerHTML = companyRows(); const n = document.getElementById('con'); if (n) n.textContent = plural(document.querySelectorAll('#colist .corow').length, 'company', 'companies') + ' shown'; }
function companyRows() {
  const q = norm(UI.picking.q); const L = API.companies.filter(c => !q || norm(c.name + ' ' + (c.country || '')).includes(q)); const last = localStorage.getItem('hoistra.cmms.company'); const on = (API.scope || {}).company;
  const row = c => `<li><button class="corow" data-act="company" data-id="${esc(c.id)}" ${on === c.id ? 'aria-current="true"' : ''}><span class="coi" aria-hidden="true">${esc(initials(c.name))}</span><span class="con"><strong>${esc(c.name)}</strong><small>${[c.country ? esc(String(c.country).trim()) : '', c.buildings ? plural(c.buildings, 'building') : ''].filter(Boolean).join(', ')}</small></span>${on === c.id ? '<span class="pill ok">Open now</span>' : last === c.id ? '<span class="note">Last used</span>' : ''}<span class="cog">${ic('arrow')}</span></button></li>`;
  const full = L.filter(c => c.buildings).sort((a, b) => ((b.id === last) - (a.id === last)) || b.buildings - a.buildings || a.name.localeCompare(b.name)), bare = L.filter(c => !c.buildings);
  return (full.length ? `<ul class="colist">${full.map(row).join('')}</ul>` : '') + (bare.length ? `<h2 class="coh">No buildings yet</h2><ul class="colist bare">${bare.map(row).join('')}</ul>` : '') || `<p class="emptybox">No company matches “${esc(UI.picking.q)}”.</p>`;
}
function drawCompanies() {
  document.title = 'Choose a company · Hoistra CMMS'; document.documentElement.classList.remove('dockopen', 'modalopen');
  app.innerHTML = `<main class="cogate" id="main"><header class="cohead"><div class="brand"><span class="mark"><i></i></span><span><strong>Hoistra</strong><small>CMMS</small></span></div><span class="sp"></span><span class="note">${esc(ME.name)}, super admin</span><button class="btn sm" data-act="signout">Sign out</button></header>
    <div class="cobody"><h1 id="cot" tabindex="-1">Choose a company</h1><p>Every page shows the company you choose, and everything you add or change is saved to it.</p>${API.companies.length > 6 ? `<label class="find wide">${ic('search')}<input id="coq" type="search" data-input="co" placeholder="Search companies" aria-label="Search companies" value="${esc(UI.picking.q)}"></label><p class="vh" id="con" role="status" aria-live="polite"></p>` : ''}<div id="colist">${companyRows()}</div>${UI.picking.first ? '' : `<button class="btn" data-act="company-back">Back to ${esc(API.company.name)}</button>`}</div></main>`;
}
async function enterCompany(id, el) {
  const c = API.companies.find(x => x.id === id); if (!c || UI.picking.busy) return; UI.picking.busy = true; document.querySelectorAll('.corow').forEach(b => { b.disabled = true; }); if (el) { el.classList.add('going'); const s = el.querySelector('small'); if (s) s.textContent = 'Opening…'; }
  const was = Object.assign({}, API.scope); API.scope = { company: id }; UI.imp = null; UI.book = null; chatReset(); API.cache = {}; API.imports = null; UNDO.id = null; UI.pg = {}; UI.gap = null; UI.assetPage = null; UI.personPage = null; UI.stack = [];
  try { await reload(); localStorage.setItem(SCOPE_KEY, JSON.stringify(API.scope)); localStorage.setItem('hoistra.cmms.company', id); UI.picking = null; setHash('home'); render(); window.scrollTo(0, 0); const m = document.getElementById('main'); if (m) m.focus(); toast('Working in ' + c.name + '.'); }
  catch (e) { API.scope = was; if (!UI.picking) return; UI.picking.busy = false; drawCompanies(); toast(e.message); }
}
/* First paint: back in with the refresh token if there is one, else the sign-in screen. */
async function boot() {
  app.innerHTML = '<main class="signin" id="main"><p class="note" role="status">Opening the CMMS…</p></main>';
  /* Which sign-in this server uses decides what the sign-in card says (a local test copy has its own example accounts). */
  try { const h = await apiFetch('/api/health', { open: true }); API.authMode = (h && h.authMode) || ''; } catch (e) { /* the sign-in card still shows */ }
  if (localStorage.getItem(RT_KEY) && await refreshSession()) { try { await reload(); const h = parseHash(); UI.assetPage = h.asset || null; UI.personPage = h.person || null; const e = h.id ? entOf(h.id) : ''; if (e) { UI.drawer = { e, id: h.id }; if (e === 'wo') fillWo(h.id); } if (API.companies.length > 1 && !API.scope.company) return showCompanies(true); return render(); } catch (e) { if (e.status === 401) return; API.msg = e.message; } }
  showSignIn();
}
