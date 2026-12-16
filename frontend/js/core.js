/* Model helpers, the states derived across links, the linked-records index, link health, and the rules that connect modules. */
const DAY = 864e5;
const days = d => Math.round((new Date(d) - new Date(TODAY)) / DAY);
const addDays = (d, n) => { const x = new Date(d); x.setUTCDate(x.getUTCDate() + n); return x.toISOString().slice(0, 10); };
const addMonths = (d, n) => { const x = new Date(d); x.setUTCMonth(x.getUTCMonth() + n); return x.toISOString().slice(0, 10); };
const fmtD = d => d ? new Date(d).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric', timeZone: 'UTC' }) : '—';
/* A date and time, such as when a ticket was raised or closed. */
const fmtDT = d => d ? new Date(d).toLocaleString('en-GB', { day: '2-digit', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' }) : '—';
const fmtS = d => d ? new Date(d).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', timeZone: 'UTC' }) : '—';
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
/* The company's own currency: the country chosen in the scope bar, or the one all its buildings are in. */
const homeC = () => (API.scope || {}).country || once('building', 'homeC', () => { const s = new Set(D.buildings.map(b => b.country).filter(Boolean)); return s.size === 1 ? [...s][0] : ''; });
const money = n => moneyIn(n, '');
/* A total over several countries is never one number: each currency keeps its own sum. */
const moneyBy = rows => { const m = new Map(); rows.forEach(([c, n]) => { if (Number(n)) { const k = curOf(c)[0]; const x = m.get(k) || [c, 0]; x[1] += Number(n); m.set(k, x); } }); return m.size ? [...m.values()].map(([c, n]) => moneyIn(Math.round(n * 100) / 100, c)).join(' + ') : money(0); };
const partC = p => countryOf(bldOf('part', p || {})); const vendorC = v => ((v || {}).buildings || []).map(countryOf).find(Boolean) || ({ GB: 'UK', UK: 'UK', US: 'US', USA: 'US', AE: 'AE', UAE: 'AE', SG: 'SG' })[String((v || {}).country || '').toUpperCase()] || '';
/* An amount in the currency of the building it belongs to. */
const moneyIn = (n, country) => n == null || n === '' ? '—' : curOf(country)[1] + Number(n).toLocaleString('en-GB', { maximumFractionDigits: 4 });
const norm = s => String(s || '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();
/* How long ago or how late, in the unit a person would use. */
const span = n => n < 60 ? plural(n, 'day') : n < 730 ? plural(Math.round(n / 30.4), 'month') : plural(Math.floor(n / 365.25), 'year');
const plural = (n, one, many) => n + ' ' + (n === 1 ? one : (many || one + 's'));

const UI = { pg: {}, bld: 'all', drawer: null, stack: [], modal: null, orch: { open: false, thread: [] }, imp: null, gap: null, linksAll: false, calMonth: '', anTab: 'Work orders', setTab: 'General', attnAll: false };
const list = e => D[ENT[e].key];
/* Each list is indexed once, by id and by every link asked for, so a page of thousands of records looks things up instead of
   searching for them. reload() replaces the lists, which drops the old index with them. */
const IDX = new WeakMap();
function index(L) { let x = IDX.get(L); if (!x || x.n !== L.length) { x = { n: L.length, id: new Map(L.map(r => [r.id, r])), by: {}, memo: {} }; IDX.set(L, x); } return x; }
const get = (e, id) => id ? index(list(e)).id.get(id) || null : null;
/* The records of one type that point at another: linked('wo', 'asset', id) is the asset's work orders. */
const NONE = Object.freeze([]);
/* A certificate type is stored as Hoistra's code (US_ELEVATOR_A17); people read its name. A code Hoistra's packs do not know is shown as words. */
const certName = t => { const x = (API.certTypes || {})[t]; return x ? x.name : /^[A-Z0-9_]+$/.test(t || '') && /_/.test(t) ? cap1(t.replace(/^US_/, 'US ').replace(/_/g, ' ').toLowerCase()) : t || ''; };
function linked(e, field, id) { const x = index(list(e)); let m = x.by[field]; if (!m) { m = x.by[field] = new Map(); list(e).forEach(r => { const k = r[field]; if (!k) return; const a = m.get(k); if (a) a.push(r); else m.set(k, [r]); }); } return m.get(id) || NONE; }
/* Worked out once per read of the records. */
const once = (e, key, fn) => { const m = index(list(e)).memo; const k = key + '|' + TODAY; return k in m ? m[k] : (m[k] = fn()); };
const label = r => r ? (r.name || r.title || (r.type ? certName(r.type) : '') || r.ref || '') : '';
const nameOf = (e, id) => label(get(e, id));
/* The short code people read (WO-000123, AST-1A2B3C). Links and the address use the UUID in id. */
const refOf = (e, id) => (get(e, id) || {}).ref || '';
const bldOf = (e, r) => { if (!r) return ''; if (e === 'building') return r.id; if (r.building) return r.building; if (r.asset) return (get('asset', r.asset) || {}).building || ''; if (e === 'po' && r.part) return bldOf('part', get('part', r.part)); return ''; };
const inBld = (e, r) => UI.bld === 'all' || e === 'vendor' || e === 'person' || e === 'team' || (e === 'cert' && r.holder === 'Vendor') || bldOf(e, r) === UI.bld;
const rows = e => list(e).filter(r => inBld(e, r));
const fieldsOf = e => F[e];
const linkFields = e => F[e].filter(f => f[2].startsWith('link:'));

/* ---------- states derived across links ---------- */
const liveCerts = () => once('cert', 'live', () => D.certs.filter(c => !c.superseded));
const certInfo = c => (API.certTypes || {})[c && c.type] || null;
const VER = { confirmed: ['Verified', 'ok'], not_found: ['Not found on register', 'risk'], mismatch: ['Details differ', 'risk'] };
const verState = c => { const v = c.verification; if (v && VER[v.status]) return VER[v.status]; const i = certInfo(c); return i && (i.selfHeld || !i.url) ? ['Held on file, no register', 'neutral'] : !i ? ['No register known', 'neutral'] : ['Not verified yet', 'warn']; };
const verFailed = c => !!(c.verification && (c.verification.status === 'not_found' || c.verification.status === 'mismatch'));
function certState(c) { if (c.superseded) return ['Replaced by ' + (refOf('cert', c.superseded) || 'a newer certificate'), 'neutral']; if (verFailed(c)) return ['Failed verification', 'risk']; if (!c.expires) return ['No expiry date', 'warn']; const d = days(c.expires); if (d < 0) return ['Expired ' + span(-d) + ' ago', 'risk']; if (d <= 30) return ['Expires in ' + plural(d, 'day'), 'warn']; return ['Valid', 'ok']; }
function vendorState(v) { if (!v) return ['No vendor', 'neutral']; return once('cert', 'vendor:' + v.id, () => vendorStateNow(v)); }
const vendorCerts = id => linked('cert', 'vendor', id).filter(c => c.holder === 'Vendor' && !c.superseded);
function vendorStateNow(v) { const cs = vendorCerts(v.id); const bad = cs.filter(c => days(c.expires) < 0 || verFailed(c)); if (bad.length) return ['Blocked: ' + bad.map(c => certName(c.type) + (verFailed(c) ? ' failed verification' : ' expired')).join(', '), 'risk']; if (!cs.length) return ['Not approved yet', 'warn']; return ['Approved', 'ok']; }
const blocked = id => { const v = get('vendor', id); return !!v && vendorState(v)[1] === 'risk'; };
const approved = id => { const v = get('vendor', id); return !!v && vendorState(v)[1] === 'ok'; };
const altVendors = id => { const v = get('vendor', id); return v ? D.vendors.filter(x => x.trade === v.trade && x.id !== v.id && approved(x.id)) : []; };
/* The vendor a new job should go to: the usual one, or an approved one for the same trade when the usual one is blocked. */
function pickVendor(usual) { if (!usual || !blocked(usual)) return { vendor: usual || '', swapped: '' }; const alt = altVendors(usual); return { vendor: alt.length ? alt[0].id : '', swapped: usual }; }
/* A work order is active until it is complete or cancelled. */
/* Awaiting approval → Approved (or Rejected) → In progress → Completed. A work order is active until it is completed or rejected. */
const woActive = w => !!w && ['Awaiting approval', 'Approved', 'In progress'].includes(w.status);
const overridden = w => !!(w.override && w.override.vendor === w.vendor);
const woBlocked = w => woActive(w) && blocked(w.vendor) && !overridden(w);
function partState(p) { return Number(p.quantity) <= 0 ? ['Out of stock', 'risk'] : Number(p.quantity) < Number(p.minQuantity) ? ['Below reorder level', 'warn'] : ['In stock', 'ok']; }
const poValue = o => Number(o.quantity || 0) * Number((get('part', o.part) || {}).unitCost || 0);
const openPo = pid => D.pos.find(o => o.part === pid && !['Received', 'Rejected'].includes(o.status));
function woState(w) { const m = { 'Awaiting approval': 'warn', Approved: 'neutral', 'In progress': 'hold', Completed: 'ok', Rejected: 'neutral' }; const late = woActive(w) && w.due && days(w.due) < 0; return [w.status + (late ? ', overdue' : ''), late ? 'risk' : m[w.status] || 'neutral']; }
const waitingParts = w => (w.parts || []).filter(x => !x.used && Number((get('part', x.part) || {}).quantity) < Number(x.qty));
function woFlags(w) { const f = []; /* A blocked vendor is a reason, said inside the work order; it is not shown next to the status. */ if (woActive(w) && waitingParts(w).length) f.push(['Waiting for part', 'hold']); return f; }
const ppmWo = p => linked('wo', 'ppm', p.id).find(woActive);
const ppmEnded = p => !!p.endsOn && days(p.endsOn) < 0;
function ppmState(p) { if (ppmWo(p)) return ['Work order raised', 'hold']; if (ppmEnded(p)) return ['Ended ' + fmtS(p.endsOn), 'neutral']; const d = days(p.nextDue); return d < 0 ? ['Overdue ' + plural(-d, 'day'), 'risk'] : d <= 14 ? ['Due in ' + plural(d, 'day'), 'warn'] : ['Scheduled', 'ok']; }
function meterBase(m) { const r = m.readings || []; if (r.length < 6) return null; return r.slice(0, -3).reduce((a, b) => a + b, 0) / (r.length - 3); }
/* One alert level per meter: the figure typed on the meter, or 20% above its normal level. */
function meterAlert(m) { if (m.triggerAbove !== '' && m.triggerAbove != null && !isNaN(Number(m.triggerAbove))) return Number(m.triggerAbove); const b = meterBase(m); return b == null ? null : b * 1.2; }
const meterWo = m => linked('wo', 'meter', m.id).find(woActive);
function meterState(m) { const r = m.readings || []; const al = meterAlert(m); if (al == null || !r.length) return ['Not enough readings yet', 'neutral']; const last = r[r.length - 1]; if (last <= al) return ['Normal', 'ok']; const b = meterBase(m); const t = b ? '+' + Math.round((last / b - 1) * 100) + '% above normal' : 'Above its alert level'; return meterChecked(m) ? [t + ', checked', 'hold'] : [t, 'risk']; }
/* A high reading already looked at: a work order raised from this meter was completed on or after the day of its last reading. */
function meterChecked(m) { const at = (m.readAt || []).slice(-1)[0]; if (!at) return null; return linked('wo', 'meter', m.id).filter(w => w.status === 'Completed' && w.completed && w.completed >= at).sort((x, y) => String(y.completed).localeCompare(String(x.completed)))[0] || null; }
function assetFacts(a) { return { wos: linked('wo', 'asset', a.id).filter(woActive), ppm: linked('ppm', 'asset', a.id).slice().sort((x, y) => String(x.nextDue).localeCompare(String(y.nextDue))), certs: linked('cert', 'asset', a.id).filter(c => !c.superseded), meters: linked('meter', 'asset', a.id), parts: linked('part', 'asset', a.id) }; }
function assetState(a) { if (a.status === 'Out of service') return ['Out of service', 'risk']; if (a.status === 'Inactive') return ['Inactive', 'neutral']; const f = assetFacts(a); if (f.certs.some(c => days(c.expires) < 0)) return ['Certificate expired', 'risk']; if (blocked(a.vendor)) return ['Vendor blocked', 'risk']; if (f.meters.some(m => meterState(m)[1] === 'risk')) return ['Energy above normal', 'warn']; if (f.certs.some(c => days(c.expires) <= 30)) return ['Certificate expiring', 'warn']; return [a.status || 'Active', 'ok']; }
function buildingState(b) { const cs = linked('cert', 'building', b.id).filter(c => c.holder === 'Building' && !c.superseded); if (cs.some(c => days(c.expires) < 0)) return ['Certificate expired', 'risk']; if (cs.some(c => days(c.expires) <= 30)) return ['Certificate expiring', 'warn']; return ['Compliant', 'ok']; }
/* A ticket has a decision (Pending, Approved, Rejected) and, separately, a status (Open, Closed). */
const reqState = r => ({ Pending: ['Pending', 'warn'], Approved: ['Approved', 'ok'], Rejected: ['Rejected', 'neutral'] }[r.decision || 'Pending']);
const ticketState = r => r.status === 'Closed' ? ['Closed', 'neutral'] : ['Open', 'hold'];
const poState = o => ({ Draft: ['Draft', 'neutral'], 'Awaiting approval': ['Awaiting approval', 'warn'], Approved: ['Approved, awaiting delivery', 'hold'], Received: ['Received', 'ok'], Rejected: ['Rejected', 'neutral'] }[o.status || 'Draft']);
function stateOf(e, r) { const m = { building: buildingState, asset: assetState, part: partState, meter: meterState, ppm: ppmState, wo: woState, request: reqState, vendor: vendorState, cert: certState, po: poState }[e]; return m && r ? m(r) : null; }
/* Two or three facts about a record, shown when you hover its chip. */
function factsOf(e, r) {
  if (e === 'asset') { const f = assetFacts(r); return [nameOf('building', r.building) || 'No building', plural(f.wos.length, 'open work order'), f.ppm[0] ? 'Next PPM ' + fmtS(f.ppm[0].nextDue) : 'No PPM']; }
  if (e === 'vendor') return [r.trade || 'No trade', plural(linked('asset', 'vendor', r.id).length, 'asset'), plural(linked('wo', 'vendor', r.id).filter(woActive).length, 'open work order')];
  if (e === 'building') return [r.code || '', plural(linked('asset', 'building', r.id).length, 'asset')];
  if (e === 'wo') return [nameOf('asset', r.asset) || 'No asset', 'Due ' + fmtS(r.due), nameOf('vendor', r.vendor) || 'No vendor'];
  if (e === 'ppm') return [nameOf('asset', r.asset) || 'No asset', r.frequency || '', 'Next ' + fmtS(r.nextDue)];
  if (e === 'part') return [r.quantity + ' in stock, reorder at ' + r.minQuantity, nameOf('asset', r.asset) || 'No asset'];
  if (e === 'meter') return [(r.utility || '') + ' ' + (r.unit || ''), r.asset ? nameOf('asset', r.asset) : 'Whole building'];
  if (e === 'cert') return [r.holder === 'Vendor' ? nameOf('vendor', r.vendor) : nameOf('building', r.building) + (r.asset ? ', ' + (get('asset', r.asset) || {}).tag : ''), 'Expires ' + fmtD(r.expires)];
  if (e === 'request') return [r.raisedBy || '', fmtDT(r.raised), (r.decision || 'Pending') + ', ' + (r.status || 'Open').toLowerCase()];
  if (e === 'po') return [nameOf('vendor', r.vendor) || 'No supplier'];
  if (e === 'person') return [r.role || '', nameOf('team', r.team) || 'No team'];
  if (e === 'team') return [plural(teamMembers(r).length, 'member'), plural(teamWos(r).length, 'open work order')];
  return [];
}

/* ---------- links: forward from the schema, backward by scanning every record ---------- */
/* A team is its people. Its work is whatever is assigned to the team or to anyone in it. */
const teamMembers = t => D.people.filter(p => p.team === t.id);
const teamWos = t => { const m = new Set(teamMembers(t).map(p => p.id)); return D.wos.filter(w => woActive(w) && (w.team === t.id || m.has(w.assignee))); };
function linksOf(e, r) {
  const out = [];
  linkFields(e).filter(f => r[f[0]]).forEach(f => out.push({ t: f[1], items: [[f[2].slice(5), r[f[0]]]] }));
  if (e === 'wo' && (r.parts || []).length) out.push({ t: 'Parts used', items: r.parts.map(x => ['part', x.part]) });
  Object.keys(ENT).forEach(oe => {
    if (oe === e && e !== 'asset') return;
    const lf = F[oe].filter(f => f[2] === 'link:' + e && !(oe === 'wo' && f[0] === 'part'));
    lf.forEach(f => { const hits = linked(oe, f[0], r.id).filter(x => x.id !== r.id); out.push({ t: ENT[oe].plural + (lf.length > 1 ? ' (' + f[1].toLowerCase() + ')' : ''), items: hits.map(h => [oe, h.id]), add: { e: oe, field: f[0] } }); });
  });
  if (e === 'part') { const hits = D.wos.filter(w => (w.parts || []).some(x => x.part === r.id)); out.push({ t: 'Work orders (used on)', items: hits.map(w => ['wo', w.id]) }); }
  if (e === 'team') { const m = new Set(teamMembers(r).map(p => p.id)); const h = D.wos.filter(w => m.has(w.assignee) && w.team !== r.id); if (h.length) out.push({ t: 'Work orders (through its people)', items: h.map(w => ['wo', w.id]) }); }
  if (e === 'building') { const a = new Set(D.assets.filter(x => x.building === r.id).map(x => x.id)); [['ppm', 'PPM'], ['wo', 'Work orders'], ['part', 'Parts & inventory']].forEach(([oe, t]) => { const h = list(oe).filter(x => a.has(x.asset)); if (h.length) out.push({ t: t + ' (through its assets)', items: h.map(x => [oe, x.id]) }); }); }
  return out;
}
/* The chain a record hangs from: building, then asset. */
function pathOf(e, r) { const p = []; const a = e !== 'asset' && r.asset ? get('asset', r.asset) : null; const b = bldOf(e, r); if (b && e !== 'building') p.push(['building', b]); if (a) p.push(['asset', a.id]); if (e === 'asset' && r.parent) p.push(['asset', r.parent]); return p; }

/* ---------- link health: every place a record should point at another and does not ---------- */
const GAPS = [
  { row: 'has no building', id: 'asset-building', e: 'asset', core: 1, t: 'Assets with no building', test: r => !r.building },
  { row: 'has no vendor to maintain it', id: 'asset-vendor', e: 'asset', core: 1, t: 'Assets with no maintaining vendor', test: r => !r.vendor },
  { row: 'is not tied to an asset', id: 'part-asset', e: 'part', core: 1, t: 'Parts not tied to an asset', test: r => !r.asset },
  { row: 'has no building or asset', id: 'meter-place', e: 'meter', core: 1, t: 'Meters with no building or asset', test: r => !r.building && !r.asset },
  { row: 'has no asset', id: 'ppm-asset', e: 'ppm', core: 1, t: 'PPMs with no asset', test: r => !r.asset },
  { row: 'has no asset', id: 'wo-asset', e: 'wo', core: 1, t: 'Active work orders with no asset', test: r => woActive(r) && !r.asset && !!r.building },
  { row: 'has no building', id: 'wo-building', e: 'wo', core: 1, t: 'Active work orders with no building', test: r => woActive(r) && !bldOf('wo', r) },
  { row: 'is not tied to a building or vendor', id: 'cert-target', e: 'cert', core: 1, t: 'Certificates not tied to a building or vendor', test: r => r.holder === 'Vendor' ? !r.vendor : !r.building },
  { id: 'stat-cert', e: 'ppm', t: 'Statutory PPMs with no certificate on record', test: r => r.statutory === 'Yes' && !!r.certType && !liveCerts().some(c => c.type === r.certType && c.asset === r.asset) },
  { id: 'wo-vendor', e: 'wo', t: 'Open work orders with a blocked vendor', test: r => woBlocked(r) },
  { row: 'was created by an import and needs its details', id: 'stub-vendor', e: 'vendor', t: 'Vendors created by an import that need details', test: r => !!r.stub },
  { row: 'was created by an import and needs its details', id: 'stub-asset', e: 'asset', t: 'Assets created by an import that need details', test: r => !!r.stub },
  { row: 'was created by an import and needs its details', id: 'stub-building', e: 'building', t: 'Buildings created by an import that need details', test: r => !!r.stub },
];
function linkHealth() { let total = 0, miss = 0; const gaps = GAPS.map(g => { const n = list(g.e).filter(g.test).length; total += list(g.e).length; miss += n; return Object.assign({ n }, g); }); let made = 0; Object.keys(ENT).forEach(e => list(e).forEach(r => { made += linkFields(e).filter(f => r[f[0]]).length + (e === 'wo' ? (r.parts || []).length : 0); })); return { score: total ? Math.round(100 * (total - miss) / total) : 100, gaps: gaps.filter(g => g.n), made }; }

/* ---------- helpers the forms and Ask Hoistra share. Every write goes through the CMMS API (api.js); the server applies these same rules. ---------- */
const suggestedTasks = aid => { const a = get('asset', aid); return a && CHECKLISTS[a.category] ? CHECKLISTS[a.category] : []; };
const reorderQty = p => Math.max(1, Number(p.minQuantity) * 2 - Number(p.quantity));
/* Which certificate a work order has to produce before it can close. */
function certDue(w) { if (w.cert) { const c = get('cert', w.cert); if (c) return c.type; } const p = get('ppm', w.ppm); return p && p.statutory === 'Yes' && p.certType ? p.certType : ''; }

/* ---------- what needs a person today, across every module ---------- */
/* What can wait is counted by kind once there are more than a few of it, with a way to the page that lists them all. */
const ROLL = {
  'cert|Verify': ['certificate has', 'certificates have', 'not been checked against the register', { v: 'compliance', f: 'Not verified' }], 'cert|Book renewal': ['building certificate expires', 'building certificates expire', 'in the next 30 days', { v: 'compliance', f: 'Needs attention' }],
  'cert|Record new certificate': ['vendor certificate expires', 'vendor certificates expire', 'in the next 30 days', { v: 'compliance', f: 'Needs attention', t2: 'Vendor certificates' }], 'part|Reorder': ['part is', 'parts are', 'below the reorder level', { v: 'parts', f: 'Below reorder level' }],
  'ppm|Raise work order': ['PPM is', 'PPMs are', 'due in the next 14 days', { v: 'ppm', f: 'Due in 14 days' }], 'vendor|Add certificate': ['vendor has', 'vendors have', 'no certificate on file, so they are not approved', { v: 'vendors', f: 'Not approved yet' }], 'request|Approve': ['ticket is', 'tickets are', 'waiting for a decision', { v: 'tickets', f: 'Pending' }],
};
function rollUp(L) {
  const by = new Map(); L.forEach(a => { const k = a.e + '|' + (a.btn === 'Add the link' || a.btn === 'Add details' ? a.text : a.btn); if (by.has(k)) by.get(k).push(a); else by.set(k, [a]); }); const out = [];
  by.forEach((as, k) => { const R = ROLL[k], g = GAPS.find(x => x.e === as[0].e && x.row === as[0].text); if (as.length <= 3 || as[0].sum || (!R && !g)) return as.forEach(a => out.push(a)); const n = as.length;
    out.push({ sev: as[0].sev, e: as[0].e, id: '', sum: true, n, text: R ? fmtN(n) + ' ' + (n === 1 ? R[0] : R[1]) + ' ' + R[2] : fmtN(n) + ' ' + g.t.toLowerCase().replace(/^ppms/, 'PPMs'), act: R ? 'go-f' : 'gap', btn: 'Review', p: R ? R[3] : { id: g.id } }); });
  return out.sort((a, b) => a.sev - b.sev || (b.n || 0) - (a.n || 0));
}
function attention() {
  const out = [], hand = []; const push = (sev, e, r, text, act, btn, p) => { if (inBld(e, r)) out.push({ sev, e, id: r.id, text, act, btn, p: p || {} }); }; const inHand = (e, r, text, by) => { if (inBld(e, r)) hand.push({ e, id: r.id, text, by }); };
  liveCerts().forEach(c => { if (verFailed(c)) push(0, 'cert', c, 'failed verification: ' + VER[c.verification.status][0].toLowerCase(), 'open', 'Open', { e: 'cert', id: c.id }); else if (verState(c)[1] === 'warn' && !c.stub) push(3, 'cert', c, 'is not verified yet', 'open', 'Verify', { e: 'cert', id: c.id }); });
  liveCerts().forEach(c => { if (verFailed(c) || !c.expires) return; const d = days(c.expires); if (d > 30) return; const w = linked('wo', 'cert', c.id).find(woActive); const when = d < 0 ? 'expired ' + span(-d) + ' ago' : 'expires in ' + plural(d, 'day');
    if (c.holder === 'Vendor') push(d < 0 ? 0 : 2, 'cert', c, d < 0 ? 'expired, so ' + nameOf('vendor', c.vendor) + ' is blocked' : when, 'cert-record', 'Record new certificate', { id: c.id }); else if (w) inHand('cert', c, when, ['wo', w.id]); else push(d < 0 ? 0 : 2, 'cert', c, when, 'cert-renew', 'Book renewal', { id: c.id }); });
  D.wos.filter(woActive).forEach(w => { if (woBlocked(w)) { const alt = altVendors(w.vendor); push(0, 'wo', w, 'is with ' + nameOf('vendor', w.vendor) + ', which is blocked', alt.length ? 'wo-assign' : 'open', alt.length ? 'Reassign to ' + alt[0].name : 'Open', alt.length ? { id: w.id, v: alt[0].id } : { e: 'wo', id: w.id }); } else if (w.due && days(w.due) < 0) push(1, 'wo', w, 'is ' + span(-days(w.due)) + ' overdue', 'open', 'Open', { e: 'wo', id: w.id }); });
  D.meters.forEach(m => { const st = meterState(m); if (st[1] !== 'risk') return; const w = meterWo(m); if (w) inHand('meter', m, 'is ' + st[0], ['wo', w.id]); else push(1, 'meter', m, 'is ' + st[0], 'meter-raise', 'Raise work order', { id: m.id }); });
  D.parts.forEach(p => { if (Number(p.quantity) >= Number(p.minQuantity)) return; const o = openPo(p.id); const t = Number(p.quantity) <= 0 ? 'is out of stock' : 'is below its reorder level'; if (o) inHand('part', p, t, ['po', o.id]); else push(Number(p.quantity) <= 0 ? 1 : 3, 'part', p, t, 'part-reorder', 'Reorder', { id: p.id }); });
  D.pos.forEach(o => { if (o.status === 'Awaiting approval') { if (o.overLimit && !(API.role || {}).canDecide) push(3, 'po', o, 'is over the approval limit: waiting for a facility manager', 'open', 'Open', { e: 'po', id: o.id }); else push(2, 'po', o, 'is waiting for approval' + (o.overLimit ? ' (over the approval limit)' : ''), 'po-status', 'Approve', { id: o.id, s: 'Approved' }); } else if (o.status === 'Approved') push(3, 'po', o, 'is approved and on its way', 'po-receive', 'Mark received', { id: o.id }); });
  D.requests.forEach(r => { if ((r.decision || 'Pending') === 'Pending') push(2, 'request', r, 'is waiting for a decision', 'req-approve', 'Approve', { id: r.id }); });
  const waiting = D.wos.filter(w => w.status === 'Awaiting approval' && inBld('wo', w) && bldOf('wo', w)); if (waiting.length) out.push({ sev: 2, e: 'wo', id: '', sum: true, text: plural(waiting.length, 'work order') + ' awaiting approval', act: 'go-f', btn: 'Review', p: { v: 'work-orders', f: 'Awaiting approval' } });
  D.assets.forEach(a => { if (!a.warranty) return; const d = days(a.warranty); if (d < 0 || d > 30) return; push(3, 'asset', a, 'warranty expires in ' + plural(d, 'day'), 'open', 'Open', { e: 'asset', id: a.id }); });
  D.vendors.forEach(v => (v.contracts || []).forEach(c => { if (!c.end) return; const d = days(c.end); if (d < 0 || d > 30) return; push(3, 'vendor', v, 'contract “' + c.name + '” ends in ' + plural(d, 'day'), 'open', 'Open', { e: 'vendor', id: v.id }); }));
  D.ppm.forEach(p => { if (ppmEnded(p)) return; const d = days(p.nextDue); if (d > 14) return; const w = ppmWo(p); const t = d < 0 ? 'is ' + span(-d) + ' overdue' : 'is due in ' + plural(d, 'day'); if (w) inHand('ppm', p, t, ['wo', w.id]); else push(d < 0 ? 1 : 3, 'ppm', p, t, 'ppm-raise', 'Raise work order', { id: p.id }); });
  D.vendors.forEach(v => { if (!v.stub && vendorState(v)[1] === 'warn') push(3, 'vendor', v, 'has no certificate on file, so it is not approved yet', 'add-for', 'Add certificate', { e: 'cert', field: 'vendor', fe: 'vendor', id: v.id }); });
  GAPS.filter(g => g.row).forEach(g => list(g.e).filter(g.test).forEach(r => push(3, g.e, r, g.row, 'edit', r.stub ? 'Add details' : 'Add the link', { e: g.e, id: r.id })));
  out.sort((a, b) => a.sev - b.sev); out.hand = hand; out.urgent = out.filter(a => a.sev < 2); out.later = rollUp(out.filter(a => a.sev > 1)); return out;
}

