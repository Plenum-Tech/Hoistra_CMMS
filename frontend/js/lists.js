/* Lists. Every page of records is the same list: tabs for the state that matters, a search box and filters that count what they would
   leave, one page of rows at a time, and the most urgent first. Only the columns differ. */
const SIZES = [25, 50, 100];
const sizeOf = () => { const n = Number(localStorage.getItem('hoistra.cmms.rows')); return SIZES.includes(n) ? n : 25; };
/* What the search box looks through, worked out once per record: names and words. Dates and amounts are left out, or "12" would find every December. */
const SEARCH = new WeakMap();
function searchText(e, r) { let t = SEARCH.get(r); if (t == null) { t = norm((r.ref || '') + ' ' + (e === 'cert' ? certName(r.type) + ' ' : '') + F[e].map(f => { const v = r[f[0]], t = f[2]; return ['date', 'datetime', 'number', 'section', 'contract', 'grade', 'certtype', 'pdf', 'file'].includes(t) ? '' : t.startsWith('link:') ? nameOf(t.slice(5), v) : t === 'multi:building' ? (v || []).map(x => nameOf('building', x)).join(' ') : v; }).join(' ')); SEARCH.set(r, t); } return t; }
const found = (e, q) => { const ws = norm(q).split(' ').filter(Boolean); return ws.length ? r => { const t = searchText(e, r); return ws.every(w => t.includes(w)); } : () => true; };

/* ---------- cells ---------- */
/* A link inside a row: plain text with a dot only when the record it points at needs attention. */
const cl = (e, id, sub) => { const r = get(e, id); if (!r) return none('—'); const st = stateOf(e, r); const dot = st && st[1] === 'risk' ? `<i class="cd risk" title="${esc(st[0])}"></i><span class="vh">${esc(st[0])}: </span>` : ''; return `<span class="cl"><button class="lk" data-act="open" data-e="${e}" data-id="${esc(id)}">${dot}${esc(label(r))}</button>${sub ? `<small>${sub}</small>` : ''}</span>`; };
const two = (a, b) => `<span class="cl">${a}${b ? `<small>${b}</small>` : ''}</span>`;
/* A date with what it means today. */
function dateCell(d, live) { if (!d) return none('No date'); const n = days(d); const t = !live ? '' : n < 0 ? `<small class="late">${span(-n)} overdue</small>` : n === 0 ? '<small class="soon">Today</small>' : n <= 7 ? `<small class="soon">in ${plural(n, 'day')}</small>` : ''; return `<span class="cl nowrap">${fmtD(d)}${t}</span>`; }

/* ---------- the list ---------- */
const FIRST_TAB = { 'work-orders': 'Active' };
const pg = r => { r = r || route(); if (!UI.pg[r]) UI.pg[r] = { q: '', f: FIRST_TAB[r] || '', sort: null, dir: 1, view: 'list', tab: '', page: 1, flt: {} }; return UI.pg[r]; };
const resetList = (st, keepTab) => { st.q = ''; st.flt = {}; st.page = 1; if (!keepTab) st.f = ''; };

/* Narrow the rows by every filter except one, so each filter can say how many rows each of its choices would leave. */
/* What a record counts under in a filter. A vendor working at two buildings counts under both. */
const under = (x, r) => { const v = x.of(r); return Array.isArray(v) ? (v.length ? v.map(String) : ['-']) : [String(v || '-')]; };
const passes = (o, st, r, skip) => (o.by || []).every(x => x.k === skip || !st.flt[x.k] || under(x, r).includes(st.flt[x.k]));
function listData(rt, e, o) {
  const st = pg(rt); const all = o.rows || rows(e); const gap = UI.gap && UI.gap.e === e && !o.noGap ? UI.gap : null; const hit = found(e, st.q);
  const base = (gap ? all.filter(gap.test) : all).filter(hit); const tabs = o.tabs || []; const tab = tabs.find(t => t[0] === st.f) || null; const inTab = tab ? r => tab[1](r) : o.all || (() => true);
  const rs = base.filter(r => passes(o, st, r) && inTab(r)); let sorted = rs; const c = st.sort != null ? o.cols[st.sort] : null;
  if (c && c.sort) { const key = new Map(rs.map(r => [r, c.sort(r)])); sorted = rs.slice().sort((a, b) => { const x = key.get(a), y = key.get(b); const nx = x === '' || x == null, ny = y === '' || y == null; if (nx || ny) return nx === ny ? 0 : nx ? 1 : -1; return (x > y ? 1 : x < y ? -1 : 0) * st.dir; }); }
  else if (o.order) { const key = new Map(rs.map(r => [r, o.order(r)])); sorted = rs.slice().sort((a, b) => { const x = key.get(a), y = key.get(b); for (let i = 0; i < x.length; i++) if (x[i] !== y[i]) return x[i] > y[i] ? 1 : -1; return 0; }); }
  return { st, all, gap, base, tabs, tab, inTab, rs: sorted, narrowed: !!(st.q || Object.values(st.flt).some(Boolean) || gap) };
}
const tabBar = (o, d, names) => names.length || o.pre ? `<div class="ltop"><div class="ltabs" role="group" aria-label="Show">${(o.noAll ? [] : [['', o.all || (() => true)]]).concat(names).map(t => { const n = d.base.filter(r => passes(o, d.st, r) && t[1](r)).length; const on = (d.st.f || '') === t[0]; return `<button class="ltab ${on ? 'on' : ''} ${t[2] && n ? t[2] : ''}" data-act="filter" data-f="${esc(t[0])}" aria-pressed="${on}">${esc(t[0] || 'All')}<span>${fmtN(n)}</span></button>`; }).join('')}</div>${o.pre || ''}</div>` : '';
/* A filter is an ordinary menu. The choices carry their counts; one that would leave nothing is not offered. */
function filterBar(o, d) {
  return (o.by || []).filter(x => !(x.k === 'building' && UI.bld !== 'all')).map(x => { const n = new Map(); d.base.forEach(r => { if (!passes(o, d.st, r, x.k) || !d.inTab(r)) return; under(x, r).forEach(v => n.set(v, (n.get(v) || 0) + 1)); }); const cur = d.st.flt[x.k] || ''; if (cur && !n.has(cur)) n.set(cur, 0); if (n.size < 2 && !cur) return '';
    const nm = v => v === '-' ? x.none || 'Not set' : x.name ? x.name(v) || 'Not on record' : v; const L = [...n.keys()].sort((a, b) => (a === '-') - (b === '-') || (x.rank ? x.rank(a) - x.rank(b) : String(nm(a)).localeCompare(String(nm(b)), undefined, { numeric: true })));
    return `<label class="fsel ${cur ? 'on' : ''}"><span>${esc(x.t)}</span><select data-change="list-by" data-k="${x.k}" id="by-${x.k}"><option value="">All</option>${L.map(v => `<option value="${esc(v)}" ${v === cur ? 'selected' : ''}>${esc(nm(v))} (${fmtN(n.get(v))})</option>`).join('')}</select></label>`; }).join('');
}
function pager(st, total, what) {
  const size = sizeOf(), last = Math.max(1, Math.ceil(total / size)); if (st.page > last) st.page = last; const from = total ? (st.page - 1) * size + 1 : 0, to = Math.min(total, st.page * size);
  const near = [1, st.page - 1, st.page, st.page + 1, last].filter((x, i, a) => x >= 1 && x <= last && a.indexOf(x) === i).sort((a, b) => a - b); let prev = 0; const nums = near.map(n => { const g = n - prev > 1 ? '<span class="pgap" aria-hidden="true">…</span>' : ''; prev = n; return g + `<button class="pbtn ${n === st.page ? 'on' : ''}" data-act="page" data-n="${n}" aria-label="Page ${n}" ${n === st.page ? 'aria-current="page"' : ''}>${n}</button>`; }).join('');
  const sum = `<span>${total > size ? `${fmtN(from)}–${fmtN(to)} of ${plural(total, what[0], what[1]).replace(String(total), fmtN(total))}` : plural(total, what[0], what[1])}${UI.bld !== 'all' ? ' in ' + esc(nameOf('building', UI.bld)) : ''}</span>`;
  return `<div class="gfoot">${sum}${total > SIZES[0] ? `<label class="rpp">Rows <select data-change="list-size" id="rpp" aria-label="Rows per page">${SIZES.map(n => `<option ${n === size ? 'selected' : ''}>${n}</option>`).join('')}</select></label>` : ''}${last > 1 ? `<nav class="pages" aria-label="Pages of this list"><button class="pbtn" data-act="page" data-n="${st.page - 1}" data-v="prev" ${st.page === 1 ? 'disabled' : ''}>Previous</button>${nums}<button class="pbtn" data-act="page" data-n="${st.page + 1}" data-v="next" ${st.page === last ? 'disabled' : ''}>Next</button></nav>` : ''}</div>`;
}
/* o: cols [{t, cell, cls, sort}], tabs [[name, test, tone]], by [{k, t, of, name}], order(row) -> [..] (the default order), split(row) -> [key, title, tone] (headings inside it),
   pre (view switch), notice, rows, empty, noAdd, fold (the grouped register in Compliance). */
function grid(rt, e, o) {
  const d = listData(rt, e, o), st = d.st; const what = o.what || [ENT[e].lc, ENT[e].pl];
  const tools = `<div class="filters"><label class="find">${ic('search')}<input data-input="q" id="q-${rt}" type="search" value="${esc(st.q)}" placeholder="Search ${esc(what[1])}" aria-label="Search ${esc(what[1])}"></label>${filterBar(o, d)}${d.narrowed ? '<button class="btn sm ghost" data-act="filter-clear">Clear</button>' : ''}<div class="fa">${o.tool || ''}${o.noAdd ? '' : `<button class="btn" data-act="import-for" data-e="${e}" title="Import ${esc(ENT[e].pl)} from a file">${ic('upload')}Import</button><button class="btn pri" data-act="add" data-e="${e}">${ic('plus')}Add ${esc(ENT[e].lc)}</button>`}</div></div>`;
  const gapbar = d.gap ? `<div class="gapbar">${ic('link')}<span>Showing ${esc(d.gap.t.toLowerCase())}.${d.gap.row ? ' Open one and choose Edit to add what is missing.' : ''}</span><button class="btn sm" data-act="gap-clear">Show all</button></div>` : '';
  const none2 = `<div class="emptybox">${d.narrowed || d.all.length ? `<strong>Nothing matches.</strong><p>${d.narrowed ? 'Try fewer filters or another word.' : 'There is nothing under “' + esc(st.f || 'All') + '” right now.'}</p><button class="btn sm" data-act="filter-clear">${d.narrowed ? 'Clear search and filters' : 'Show all ' + esc(what[1])}</button>` : esc(o.empty || 'No ' + what[1] + ' here yet. Add one, import a file, or ask Hoistra.')}</div>`;
  const body = !d.rs.length ? none2 + pager(st, 0, what) : o.fold && o.fold.on(st) ? foldList(rt, e, o, d) : (() => { const p = pager(st, d.rs.length, what); const size = sizeOf(); return rowsTable(e, o, d.rs.slice((st.page - 1) * size, st.page * size), st, d.rs, what) + p; })();
  UI.say = d.rs.length ? plural(d.rs.length, what[0], what[1]) + (st.page > 1 ? ', page ' + st.page : '') : 'No ' + what[1] + ' match';
  return `<div class="panel list">${tabBar(o, d, d.tabs)}${tools}${o.notice ? o.notice(d) : ''}${gapbar}${body}</div>`;
}
function rowsTable(e, o, L, st, all, what) {
  const cols = o.cols; const th = (c, i) => `<th scope="col" class="${c.cls || ''}" ${c.sort ? `aria-sort="${st.sort === i ? (st.dir > 0 ? 'ascending' : 'descending') : 'none'}"` : ''}>${c.sort ? `<button class="thb" data-act="sort" data-i="${i}">${esc(c.t)}<span class="sa" aria-hidden="true">${st.sort === i ? (st.dir > 0 ? '↑' : '↓') : ''}</span></button>` : c.t ? esc(c.t) : '<span class="vh">Actions</span>'}</th>`;
  const split = o.split && st.sort == null ? o.split : null; let was = null; const n = new Map(); if (split) all.forEach(r => { const k = split(r)[0]; n.set(k, (n.get(k) || 0) + 1); });
  const tr = r => { let h = ''; if (split) { const s = split(r); if (s[0] !== was) { was = s[0]; h = `<tr class="st split ${s[2] || ''}"><th scope="colgroup" colspan="${cols.length}">${esc(s[1])} <span>${fmtN(n.get(s[0]))}</span></th></tr>`; } }
    return h + `<tr data-act="open" data-e="${e}" data-id="${esc(r.id)}" class="${UI.drawer && UI.drawer.id === r.id ? 'sel' : ''}"><td class="nm"><button class="t" data-act="open" data-e="${e}" data-id="${esc(r.id)}">${cols[0].cell(r)}</button><span class="rid">${cols[0].sub ? cols[0].sub(r) : esc(r.ref || '')}${r.stub ? ' <span class="pill hold">Needs details</span>' : ''}</span></td>${cols.slice(1).map(c => `<td class="${c.cls || ''}" data-l="${esc(c.t)}">${c.cell(r)}</td>`).join('')}</tr>`; };
  return `<div class="tablewrap"><table class="g"><caption class="vh">${esc(what[1])}</caption><thead><tr>${cols.map(th).join('')}</tr></thead><tbody>${L.map(tr).join('')}</tbody></table></div>`;
}
/* One line per building or vendor with what its records add up to; the records open underneath. The worst come first. */
function foldList(rt, e, o, d) {
  const G = o.fold, by = new Map(); d.rs.forEach(r => { const k = G.of(r) || ''; if (by.has(k)) by.get(k).push(r); else by.set(k, [r]); });
  const keys = [...by.keys()].map(k => [k, G.rank(by.get(k)), String(G.title(k))]).sort((a, b) => { if (!a[0] !== !b[0]) return a[0] ? -1 : 1; for (let i = 0; i < a[1].length; i++) if (a[1][i] !== b[1][i]) return b[1][i] - a[1][i]; return a[2].localeCompare(b[2]); }).map(x => x[0]);
  const foot = pager(d.st, keys.length, G.what); const size = sizeOf(); const few = keys.length <= 2; UI.open = UI.open || {};
  return `<div class="folds">${keys.slice((d.st.page - 1) * size, d.st.page * size).map(k => { const id = rt + ':' + G.e + ':' + k; const open = id in UI.open ? UI.open[id] : few || (!!d.st.q && keys.length <= 5); const L = by.get(k);
    return `<details class="cgrp" data-fold="${esc(id)}" ${open ? 'open' : ''}><summary><span class="cgt">${esc(G.title(k))}<small>${esc(G.sub(k) || '')}</small></span><span class="cgs">${G.sums(L)}</span></summary>${open ? rowsTable(e, o, L, d.st, L, o.what || [ENT[e].lc, ENT[e].pl]) + (k ? `<div class="cgf"><button class="lk" data-act="open" data-e="${G.e}" data-id="${esc(k)}">Open ${esc(G.title(k))}</button></div>` : '') : ''}</details>`; }).join('')}</div>${foot}`;
}
/* What changed on the list is said once to a screen reader, from a region that is not redrawn with the page. */
let sayT = null; function sayList() { const el = document.getElementById('say'); if (!el || !UI.say || UI.say === UI.said) return; clearTimeout(sayT); sayT = setTimeout(() => { el.textContent = UI.say; UI.said = UI.say; }, 400); }

/* ---------- filters the pages share ---------- */
const BY = {
  building: e => ({ k: 'building', t: 'Building', of: r => bldOf(e, r), name: v => nameOf('building', v), none: 'No building' }),
  vendor: t => ({ k: 'vendor', t: t || 'Vendor', of: r => r.vendor, name: v => nameOf('vendor', v), none: 'No vendor' }),
  field: (k, t, none, rank) => ({ k, t, of: r => r[k], none, rank }),
};
const PRI = ['Critical', 'High', 'Medium', 'Low'];
const cap1 = s => { const t = String(s || ''); return t ? t.charAt(0).toUpperCase() + t.slice(1) : ''; };

/* ---------- work orders ---------- */
const woPlace = w => bldOf('wo', w);
const WO_TABS = [['Active', woActive], ['Overdue', r => woActive(r) && !!r.due && days(r.due) < 0, 'risk'], ['Awaiting approval', r => r.status === 'Awaiting approval'], ['In progress', r => r.status === 'In progress'], ['Waiting for part', r => woActive(r) && waitingParts(r).length > 0], ['Mine', r => woActive(r) && mine(r)], ['Completed', r => r.status === 'Completed'], ['Rejected', r => r.status === 'Rejected']];
/* Where a job falls in time, which is the order the list is read in. */
function woWhen(w) { if (!woActive(w)) return w.status === 'Completed' ? [5, 'Completed'] : [6, 'Rejected']; if (!w.due) return [4, 'No due date']; const n = days(w.due); return n < 0 ? [0, 'Overdue', 'risk'] : n <= 7 ? [1, 'Due in the next 7 days'] : n <= 30 ? [2, 'Due in the next 30 days'] : [3, 'Later']; }
const WO_COLS = [
  { t: 'Work order', cell: r => esc(r.title), sort: r => norm(r.title) },
  { t: 'Where', cell: r => { const b = woPlace(r); return b ? cl('building', b, r.asset ? esc(nameOf('asset', r.asset)) : esc(r.location || '')) : none('No building'); }, sort: r => nameOf('building', woPlace(r)) },
  { t: 'Priority', cell: r => priPill(r.priority), sort: r => PRI.indexOf(r.priority || 'Medium') },
  { t: 'Status', cell: r => pill([r.status, { 'Awaiting approval': 'warn', 'In progress': 'hold', Completed: 'ok' }[r.status] || 'neutral']) + woFlags(r).map(pill).join(''), sort: r => WO_STATUSES.indexOf(r.status) },
  { t: 'Due', cell: r => woActive(r) ? dateCell(r.due, true) : r.status === 'Completed' ? two(fmtD(r.completed), 'completed') : dateCell(r.due), sort: r => woActive(r) ? r.due || '' : r.completed || r.due || '' },
  { t: 'Assigned to', cell: r => r.vendor ? cl('vendor', r.vendor) : r.assignee ? cl('person', r.assignee) : r.team ? cl('team', r.team) : none('No one yet'), sort: r => nameOf('vendor', r.vendor) || nameOf('person', r.assignee) || nameOf('team', r.team) },
];
const woOrder = r => { const k = woWhen(r)[0]; return k >= 5 ? [k, -(Date.parse(r.completed || '') || 0)] : [k, k === 4 ? 0 : Date.parse(r.due), PRI.indexOf(r.priority || 'Medium')]; };
/* A work order with no building cannot be found by site and is usually an imported line, so it is listed on its own, never dropped. */
const homeless = w => !woPlace(w);
/* Work orders, and the SOPs they follow. */
function scrWorkOrders() { const sd = sopData() || {}; const head = tabsRow('work-orders', [['Work orders', rows('wo').length], ['SOPs', sd.sops ? sd.sops.length : null]]); return head + (pg('work-orders').tab === 'SOPs' ? sopsView() : scrWoList()); }
function scrWoList() {
  const st = pg('work-orders'); const all = rows('wo'); const lost = all.filter(w => woActive(w) && homeless(w)).length; const apart = lost > 0 && UI.bld === 'all' && st.flt.building !== '-' && !UI.gap;
  const views = `<div class="views" role="group" aria-label="View">${[['list', 'List'], ['board', 'Board'], ['calendar', 'Calendar']].map(([k, l]) => `<button class="vp ${st.view === k ? 'on' : ''}" data-act="view" data-v="${k}" aria-pressed="${st.view === k}">${l}</button>`).join('')}</div>`;
  const show = apart ? all.filter(w => !homeless(w)) : all; const o = { cols: WO_COLS, tabs: WO_TABS, rows: show, pre: views, order: woOrder, split: r => { const x = woWhen(r); return [x[0], x[1], x[2]]; },
    by: [BY.building('wo'), BY.field('priority', 'Priority', '', v => PRI.indexOf(v)), { k: 'kind', t: 'Type', of: r => cap1(r.maintType), none: 'Not set' }, BY.vendor('Assigned to')],
    notice: () => lost && UI.bld === 'all' && !UI.gap ? `<div class="lnote">${ic('alert', 14)}<span>${apart ? `<strong>${fmtN(lost)} active work orders have no building</strong> and are kept out of this list, because they cannot be placed on a site.` : st.flt.building === '-' ? `Showing the <strong>${fmtN(lost)}</strong> active work orders with no building. Open one and choose Edit to give it one.` : `Including <strong>${fmtN(lost)}</strong> active work orders with no building.`}</span>${apart ? '<button class="btn sm" data-act="wo-lost" data-v="only">Show them</button>' : '<button class="btn sm" data-act="wo-lost" data-v="apart">Back to jobs on site</button>'}</div>` : '' };
  if (st.view === 'list') return grid('work-orders', 'wo', o);
  const d = listData('work-orders', 'wo', o); const bar = `${tabBar(o, d, st.view === 'board' ? WO_TABS.filter(t => ['Active', 'Overdue', 'Waiting for part', 'Mine'].includes(t[0])) : WO_TABS)}<div class="filters"><label class="find">${ic('search')}<input data-input="q" id="q-work-orders" type="search" value="${esc(st.q)}" placeholder="Search work orders" aria-label="Search work orders"></label>${filterBar(o, d)}${d.narrowed ? '<button class="btn sm ghost" data-act="filter-clear">Clear</button>' : ''}<div class="fa"><button class="btn pri" data-act="add" data-e="wo">${ic('plus')}Add work order</button></div></div>${o.notice(d)}`;
  return `<div class="panel list">${bar}${st.view === 'board' ? woBoard(d.rs, st) : woCalendar(d.rs)}</div>`;
}
/* A column shows its most urgent cards first and says how many more there are. */
function woBoard(rs, st) {
  st.more = st.more || {}; const card = w => `<button class="kc" draggable="true" data-drag="${w.id}" data-act="open" data-e="wo" data-id="${w.id}"><strong>${esc(w.title)}</strong><span class="ks">${esc(nameOf('building', woPlace(w)) || 'No building')}${w.asset ? ', ' + esc(nameOf('asset', w.asset)) : ''}</span><span class="kr">${priPill(w.priority)}${woFlags(w).map(pill).join('')}<span class="sp"></span><span class="${woActive(w) && w.due && days(w.due) < 0 ? 'late' : ''}">${w.due ? fmtS(w.due) : ''}</span></span></button>`;
  return `<p class="hint">Drag a card to another column to approve, start, complete or reopen it. With a keyboard, open the card and use its buttons.</p><div class="kan">${['Awaiting approval', 'Approved', 'In progress', 'Completed'].map(s => { const it = rs.filter(w => w.status === s); const n = st.more[s] || 15; return `<div class="col" data-drop="${s}"><div class="ch"><i style="background:${CH[s]}"></i>${s}<span class="n">${fmtN(it.length)}</span></div>${it.slice(0, n).map(card).join('') || '<p class="empty">Nothing here.</p>'}${it.length > n ? `<button class="btn sm" data-act="col-more" data-v="${s}">Show ${Math.min(25, it.length - n)} more</button>` : ''}</div>`; }).join('')}</div>`;
}
function woCalendar(rs) {
  const [y, m] = UI.calMonth.split('-').map(Number); const first = new Date(Date.UTC(y, m - 1, 1)); const off = (first.getUTCDay() + 6) % 7; const dim = new Date(Date.UTC(y, m, 0)).getUTCDate(); const cells = []; for (let i = 0; i < off; i++) cells.push(null); for (let d = 1; d <= dim; d++) cells.push(`${y}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}`); while (cells.length % 7) cells.push(null);
  const on = (L, k) => { const M = new Map(); L.forEach(r => { if (r[k]) M.set(r[k], (M.get(r[k]) || []).concat([r])); }); return M; }; const W = on(rs, 'due'), P = on(rows('ppm').filter(p => !ppmWo(p)), 'nextDue'), C = on(liveCerts().filter(x => inBld('cert', x)), 'expires');
  const ev = c => { const L = (W.get(c) || []).map(w => `<button class="ev" data-act="open" data-e="wo" data-id="${w.id}" title="Work order: ${esc(w.title)}"><i style="background:${CH[w.status]}"></i>${esc(w.title)}</button>`).concat((P.get(c) || []).map(p => `<button class="ev plan" data-act="open" data-e="ppm" data-id="${p.id}" title="PPM: ${esc(p.title)}"><i></i>${esc(p.title)}</button>`), (C.get(c) || []).map(x => `<button class="ev cert" data-act="open" data-e="cert" data-id="${x.id}" title="Certificate expires: ${esc(label(x))}"><i></i>${esc(label(x))} expires</button>`)); const n = UI.calDay === c ? L.length : 3; return L.slice(0, n).join('') + (L.length > n ? `<button class="ev evm" data-act="cal-day" data-d="${c}">${L.length - n} more</button>` : ''); };
  return `<div class="calbar"><button class="btn sm" data-act="cal" data-n="-1" aria-label="Previous month">${ic('back')}</button><strong class="calm">${first.toLocaleDateString('en-GB', { month: 'long', year: 'numeric', timeZone: 'UTC' })}</strong><button class="btn sm flip" data-act="cal" data-n="1" aria-label="Next month">${ic('back')}</button><button class="btn sm" data-act="cal" data-n="0">Today</button><span class="sp"></span><span class="lgd"><span><i class="l1"></i>Work order</span><span><i class="l2"></i>PPM</span><span><i class="l3"></i>Certificate expires</span></span></div><div class="tablewrap"><div class="cal">${['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'].map(d => `<div class="hd">${d}</div>`).join('')}${cells.map(c => `<div class="d ${c ? '' : 'out'} ${c === TODAY ? 'today' : ''}">${c ? `<span class="cdn">${Number(c.slice(8))}<button class="dadd" data-act="add-on" data-d="${c}" aria-label="Add a work order due ${fmtD(c)}">${ic('plus', 11)}</button></span>` + ev(c) : ''}</div>`).join('')}</div></div>`;
}

/* ---------- vendors ---------- */
const tally = L => { let bad = 0, soon = 0, ok = 0; L.forEach(c => { const s = certState(c)[1]; if (s === 'risk') bad++; else if (s === 'warn') soon++; else ok++; }); return { bad, soon, ok }; };
const tallyPills = (L, word) => { const n = tally(L); return (n.bad ? pill([n.bad + ' expired or failed', 'risk']) : '') + (n.soon ? pill([n.soon + ' expiring', 'warn']) : '') + (n.ok ? pill([n.ok + ' valid', 'ok']) : '') || none(word || 'No certificates'); };
function scrVendors() {
  const jobs = r => linked('wo', 'vendor', r.id).filter(woActive); const sites = r => [...new Set((r.buildings || []).concat(linked('asset', 'vendor', r.id).map(a => a.building), jobs(r).map(woPlace)).filter(Boolean))];
  return grid('vendors', 'vendor', { what: ['vendor', 'vendors'], order: r => [{ risk: 0, warn: 1 }[vendorState(r)[1]] ?? 2, norm(r.name)], cols: [
    { t: 'Vendor', cell: r => esc(r.name), sort: r => norm(r.name) },
    { t: 'Trade', cell: r => r.trade ? esc(r.trade) : none('Not set'), sort: r => norm(r.trade) },
    { t: 'Standing', cell: r => { const s = vendorState(r); return s[1] === 'risk' ? `<span class="cl">${pill(['Blocked', 'risk'])}<small title="${esc(s[0].replace('Blocked: ', ''))}">${esc(s[0].replace('Blocked: ', ''))}</small></span>` : pill(s); }, sort: r => ({ risk: 0, warn: 1 }[vendorState(r)[1]] ?? 2) },
    { t: 'Certificates', cell: r => tallyPills(vendorCerts(r.id), 'None on file'), sort: r => -vendorCerts(r.id).length },
    { t: 'Works at', cell: r => { const s = sites(r); return s.length === 1 ? cl('building', s[0]) : s.length ? plural(s.length, 'building') : none('No building yet'); }, sort: r => -sites(r).length },
    { t: 'Active jobs', cls: 'num', cell: r => jobs(r).length || none('0'), sort: r => -jobs(r).length },
    { t: 'Contact', cell: r => r.contact || r.email || r.phone ? two(esc(r.contact || r.email || r.phone), esc(r.contact ? r.email || r.phone || '' : r.email ? r.phone || '' : '')) : none('No contact') },
  ], tabs: [['Blocked', r => blocked(r.id), 'risk'], ['Not approved yet', r => vendorState(r)[1] === 'warn'], ['Approved', r => vendorState(r)[1] === 'ok']],
    by: [BY.field('trade', 'Trade', 'Not set'), { k: 'building', t: 'Works at', of: sites, name: v => nameOf('building', v), none: 'No building yet' }] });
}

/* ---------- compliance ---------- */
function scrCompliance() {
  const renew = r => { const w = linked('wo', 'cert', r.id).find(woActive); if (r.superseded) return cl('cert', r.superseded); if (w) return cl('wo', w.id, 'renewal raised'); if (certState(r)[1] === 'ok') return ''; return r.holder === 'Vendor' ? `<button class="btn sm acc" data-act="cert-record" data-id="${r.id}">Record new</button>` : `<button class="btn sm acc" data-act="cert-renew" data-id="${r.id}">Book renewal</button>`; };
  const st = pg('compliance'); const vend = st.tab === 'Vendor certificates'; const all = rows('cert'); const mineOf = v => all.filter(c => (c.holder === 'Vendor') === v); const live = L => L.filter(c => !c.superseded).length;
  const head = tabsRow('compliance', [['Building certificates', live(mineOf(false))], ['Vendor certificates', live(mineOf(true))]]);
  const drop = `<label class="btn" id="certdrop" title="The form opens with the PDF attached. You can also drop a PDF anywhere on this page.">${ic('upload')}Add from PDF<input class="vh" type="file" accept="application/pdf,.pdf" data-change="cert-new-pdf"></label>`;
  const view = `<div class="views" role="group" aria-label="View">${[['fold', vend ? 'By vendor' : 'By building'], ['flat', 'One list']].map(([k, l]) => `<button class="vp ${(st.cv || 'fold') === k ? 'on' : ''}" data-act="cert-view" data-v="${k}" aria-pressed="${(st.cv || 'fold') === k}">${l}</button>`).join('')}</div>`;
  const E = vend ? 'vendor' : 'building'; const of = r => vend ? r.vendor : r.building || bldOf('cert', r);
  const cols = [
    { t: 'Certificate', cell: r => esc(label(r)), sub: r => esc(r.certNo || r.ref || '') + (r.file ? ` <span title="PDF attached">${ic('clip', 12)}<span class="vh">PDF attached</span></span>` : ''), sort: r => norm(label(r)) },
    { t: vend ? 'Vendor' : 'Covers', cell: r => vend ? cl('vendor', r.vendor) : r.asset ? cl('asset', r.asset, esc(nameOf('building', of(r)))) : cl('building', r.building), sort: r => nameOf(E, of(r)) },
    { t: 'Expires', cell: r => dateCell(r.expires), sort: r => r.expires || '' },
    { t: 'Status', cell: r => pill(certState(r)), sort: r => ({ risk: 0, warn: 1 }[certState(r)[1]] ?? 2) },
    { t: 'Register check', cell: r => pill(verState(r)), cls: 'lo', sort: r => verState(r)[0] },
    { t: 'Renewal', cell: renew },
  ];
  return head + grid('compliance', 'cert', { rows: mineOf(vend), all: r => !r.superseded, cols, pre: view, tool: drop, what: ['certificate', 'certificates'], order: r => [r.superseded ? 9 : { risk: 0, warn: 1 }[certState(r)[1]] ?? 2, r.expires || '9999'],
    tabs: [['Needs attention', certNeeds, 'risk'], ['Valid', r => !r.superseded && certState(r)[1] === 'ok'], ['Not verified', r => !r.superseded && verState(r)[1] === 'warn'], ['Failed verification', verFailed, 'risk'], ['Replaced', r => !!r.superseded]],
    by: [{ k: 'who', t: vend ? 'Vendor' : 'Building', of, name: v => nameOf(E, v), none: 'Not linked' }, { k: 'type', t: 'Type', of: r => certName(r.type) }],
    fold: { on: s => (s.cv || 'fold') === 'fold', e: E, of, what: vend ? ['vendor', 'vendors'] : ['building', 'buildings'], title: k => nameOf(E, k) || 'Not linked to a ' + E, sub: k => (get(E, k) || {})[vend ? 'trade' : 'code'] || '', sums: L => tallyPills(L.filter(c => !c.superseded), 'Only replaced certificates'), rank: L => { const n = tally(L.filter(c => !c.superseded)); return [n.bad, n.soon]; } } });
}

/* ---------- assets and energy ---------- */
function scrAssets() {
  const jobs = r => linked('wo', 'asset', r.id).filter(woActive); const hot = r => linked('meter', 'asset', r.id).find(m => meterState(m)[1] === 'risk'); const CRIT = PRI;
  const energy = r => { const ms = linked('meter', 'asset', r.id); if (!ms.length) return none('No meter'); const m = hot(r) || ms[0]; const s = meterState(m); const last = (m.readings || []).slice(-1)[0]; return two(pill([s[0].replace(', checked', ''), s[1]]), last != null ? fmtN(Math.round(last)) + ' ' + esc(m.unit || '') + (ms.length > 1 ? ', ' + ms.length + ' meters' : '') : ''); };
  return grid('assets', 'asset', { what: ['asset', 'assets'], order: r => [{ risk: 0, warn: 1 }[assetState(r)[1]] ?? 2, jobs(r).length ? 0 : 1, norm(r.name)], cols: [
    { t: 'Asset', cell: r => esc(r.name), sub: r => esc([r.tag && r.tag !== r.name ? r.tag : '', r.category].filter(Boolean).join(', ') || r.ref || ''), sort: r => norm(r.name) },
    { t: 'Where', cell: r => r.building ? cl('building', r.building, esc(r.location || '')) : none('No building'), sort: r => nameOf('building', r.building) },
    { t: 'Condition', cell: r => pill(assetState(r)), sort: r => ({ risk: 0, warn: 1 }[assetState(r)[1]] ?? 2) },
    { t: 'Criticality', cell: r => r.criticality ? esc(r.criticality) : none('Not set'), cls: 'lo', sort: r => { const i = CRIT.indexOf(r.criticality); return i < 0 ? 9 : i; } },
    { t: 'Active jobs', cell: r => { const ws = jobs(r); return ws.length ? cl('wo', ws[0].id, ws.length > 1 ? 'and ' + plural(ws.length - 1, 'more job') : esc(ws[0].status)) : none('None'); }, cls: 'cw2', sort: r => -jobs(r).length },
    { t: 'Energy', cell: energy, sort: r => hot(r) ? 0 : linked('meter', 'asset', r.id).length ? 1 : 2 },
    { t: 'Maintained by', cell: r => r.vendor ? cl('vendor', r.vendor) : none('No vendor'), sort: r => nameOf('vendor', r.vendor) },
    { t: '', cls: 'act', cell: r => `<button class="ib" data-act="add-wo-for" data-id="${r.id}" title="Raise a work order" aria-label="Raise a work order on ${esc(r.name)}">${ic('plus', 14)}</button>` },
  ], tabs: [['With an issue', r => assetState(r)[1] !== 'ok', 'risk'], ['Energy above normal', r => !!hot(r), 'risk'], ['Vendor blocked', r => blocked(r.vendor), 'risk'], ['With active jobs', r => jobs(r).length > 0], ['No meter', r => !linked('meter', 'asset', r.id).length]],
    by: [BY.building('asset'), BY.field('category', 'Category', 'Not set'), BY.field('criticality', 'Criticality', 'Not set', v => { const i = CRIT.indexOf(v); return i < 0 ? 9 : i; }), BY.vendor('Maintained by')] });
}

/* ---------- parts and inventory ---------- */
function scrParts() {
  const tab = pg('parts').tab || 'Parts'; const head = tabsRow('parts', [['Parts', rows('part').length], ['Purchase orders', rows('po').length]]);
  if (tab === 'Purchase orders') return head + grid('parts', 'po', { what: ['purchase order', 'purchase orders'], empty: 'No purchase orders yet. Reorder a part that is low, or add one here.', cols: [
    { t: 'Order', cell: r => esc(r.title), sort: r => norm(r.title) }, { t: 'Part', cell: r => cl('part', r.part) }, { t: 'Supplier', cell: r => cl('vendor', r.vendor), sort: r => nameOf('vendor', r.vendor) },
    { t: 'Value', cls: 'num', cell: r => moneyIn(r.total != null && r.total !== '' ? r.total : poValue(r), partC(get('part', r.part))), sort: r => Number(r.total || poValue(r)) }, { t: 'Raised', cell: r => fmtD(r.raised), sort: r => r.raised || '' },
    { t: 'Status', cell: r => pill(poState(r)) + (r.overLimit && r.status === 'Awaiting approval' ? ' ' + pill(['Over the approval limit', 'warn']) : ''), sort: r => r.status },
  ], tabs: [['Awaiting approval', r => r.status === 'Awaiting approval'], ['On its way', r => r.status === 'Approved'], ['Received', r => r.status === 'Received']], by: [BY.vendor('Supplier')] });
  return head + grid('parts', 'part', { what: ['part', 'parts'], order: r => [{ risk: 0, warn: 1 }[partState(r)[1]] ?? 2, norm(r.name)], cols: [
    { t: 'Part', cell: r => esc(r.name), sub: r => esc([r.partNo, r.store ? 'bin ' + r.store : ''].filter(Boolean).join(', ') || r.ref || ''), sort: r => norm(r.name) },
    { t: 'In stock', cls: 'num', cell: r => two(`<strong>${fmtN(r.quantity || 0)}</strong>`, 'reorder at ' + fmtN(r.minQuantity || 0)), sort: r => Number(r.quantity) },
    { t: 'Status', cell: r => pill(partState(r)), sort: r => ({ risk: 0, warn: 1 }[partState(r)[1]] ?? 2) },
    { t: 'Fits', cell: r => r.asset ? cl('asset', r.asset) : none('Not tied to an asset'), sort: r => nameOf('asset', r.asset) },
    { t: 'Supplier', cell: r => r.vendor ? cl('vendor', r.vendor) : none('No supplier'), sort: r => nameOf('vendor', r.vendor) },
    { t: 'Unit price', cls: 'num', cell: r => r.unitCost === '' || r.unitCost == null ? none('—') : moneyIn(r.unitCost, partC(r)), sort: r => Number(r.unitCost) || 0 },
    { t: '', cls: 'act', cell: r => openPo(r.id) ? cl('po', openPo(r.id).id, 'on order') : lowPart(r) || Number(r.quantity) <= 0 ? `<button class="btn sm acc" data-act="part-reorder" data-id="${r.id}" aria-label="Reorder ${esc(r.name)}">Reorder</button>` : '' },
  ], tabs: [['Out of stock', r => Number(r.quantity) <= 0, 'risk'], ['Below reorder level', r => Number(r.quantity) > 0 && lowPart(r)], ['In stock', r => partState(r)[1] === 'ok']], by: [BY.vendor('Supplier'), { k: 'fits', t: 'Building', of: r => bldOf('part', r), name: v => nameOf('building', v), none: 'Not tied to a building' }] });
}

/* ---------- PPM, tickets, buildings ---------- */
function scrPPM() {
  const head = '';
  const open = p => !ppmWo(p) && !ppmEnded(p); const when = p => ppmEnded(p) ? [5, 'Ended'] : ppmWo(p) ? [4, 'Work order already raised'] : days(p.nextDue) < 0 ? [0, 'Overdue', 'risk'] : days(p.nextDue) <= 14 ? [1, 'Due in the next 14 days'] : days(p.nextDue) <= 60 ? [2, 'Due in the next 60 days'] : [3, 'Later'];
  return head + grid('ppm', 'ppm', { what: ['PPM', 'PPMs'], order: r => [when(r)[0], r.nextDue || '9999'], split: when, cols: [
    { t: 'PPM', cell: r => esc(r.title), sort: r => norm(r.title) }, { t: 'Asset', cell: r => r.asset ? cl('asset', r.asset, esc(nameOf('building', bldOf('ppm', r)))) : none('No asset'), sort: r => nameOf('asset', r.asset) },
    { t: 'Next due', cell: r => dateCell(r.nextDue, open(r)), sort: r => r.nextDue || '' }, { t: 'Repeats', cell: r => two(esc(r.frequency || 'Not set'), r.endsOn ? 'ends ' + fmtS(r.endsOn) : ''), sort: r => r.frequency || '' },
    { t: 'Keeps valid', cls: 'lo', cell: r => r.statutory === 'Yes' ? esc(r.certType ? certName(r.certType) : 'Statutory') : none('Not statutory') }, { t: 'Vendor', cell: r => r.vendor ? cl('vendor', r.vendor) : none('No vendor'), sort: r => nameOf('vendor', r.vendor) },
    { t: 'Work order', cell: r => { const w = ppmWo(r); return w ? cl('wo', w.id) : ppmEnded(r) ? none('Ended') : `<button class="btn sm" data-act="ppm-raise" data-id="${r.id}" aria-label="Raise a work order for ${esc(r.title)}">Raise</button>`; } },
  ], tabs: [['Overdue', r => open(r) && days(r.nextDue) < 0, 'risk'], ['Due in 14 days', r => open(r) && days(r.nextDue) <= 14 && days(r.nextDue) >= 0], ['Statutory', r => r.statutory === 'Yes'], ['Ended', ppmEnded]], by: [BY.building('ppm'), BY.field('frequency', 'Repeats', 'Not set'), BY.vendor()] });
}
function scrTickets() {
  return grid('tickets', 'request', { what: ['ticket', 'tickets'], order: r => [{ Pending: 0, Approved: 1 }[r.decision || 'Pending'] ?? 2, r.status === 'Closed' ? 1 : 0, -(Date.parse(r.raised) || 0)], cols: [
    { t: 'Ticket', cell: r => esc(r.title), sort: r => norm(r.title) }, { t: 'Where', cell: r => bldOf('request', r) ? cl('building', bldOf('request', r), r.asset ? esc(nameOf('asset', r.asset)) : '') : none('No building'), sort: r => nameOf('building', bldOf('request', r)) },
    { t: 'Raised', cell: r => two(fmtDT(r.raised), esc(r.raisedBy ? 'by ' + r.raisedBy : '')), sort: r => r.raised || '' }, { t: 'Decision', cell: r => pill(reqState(r)), sort: r => ['Pending', 'Approved', 'Rejected'].indexOf(r.decision || 'Pending') },
    { t: 'Status', cell: r => two(pill(ticketState(r)), r.closed ? fmtDT(r.closed) : ''), sort: r => r.status || '' },
    { t: 'Work order', cell: r => { const w = get('wo', r.wo) || linked('wo', 'request', r.id)[0]; return w ? cl('wo', w.id) : (r.decision || 'Pending') === 'Pending' ? `<button class="btn sm acc" data-act="req-approve" data-id="${r.id}">Approve</button> <button class="btn sm" data-act="req-reject" data-id="${r.id}">Reject</button>` : none(r.why ? 'Rejected: ' + esc(r.why) : 'None'); } },
  ], tabs: [['Pending', r => (r.decision || 'Pending') === 'Pending', 'risk'], ['Approved', r => r.decision === 'Approved'], ['Rejected', r => r.decision === 'Rejected'], ['Open', r => r.status !== 'Closed'], ['Closed', r => r.status === 'Closed']], by: [BY.building('request'), BY.field('priority', 'Priority', '', v => PRI.indexOf(v))] });
}
function scrBuildings() {
  const jobs = r => linked('wo', 'building', r.id).filter(woActive); const certs = r => linked('cert', 'building', r.id).filter(c => c.holder === 'Building' && !c.superseded);
  return grid('buildings', 'building', { what: ['building', 'buildings'], rows: list('building').filter(b => UI.bld === 'all' || b.id === UI.bld), cols: [
    { t: 'Building', cell: r => esc(r.name), sub: r => esc([r.code, r.city].filter(Boolean).join(', ')), sort: r => norm(r.name) }, { t: 'Use', cell: r => r.primaryUse ? esc(r.primaryUse) : none('Not set'), sort: r => r.primaryUse || '' },
    { t: 'Compliance', cell: r => tallyPills(certs(r), 'None on file'), sort: r => { const n = tally(certs(r)); return -(n.bad * 1000 + n.soon); } }, { t: 'Active jobs', cls: 'num', cell: r => jobs(r).length || none('0'), sort: r => -jobs(r).length },
    { t: 'Assets', cls: 'num', cell: r => linked('asset', 'building', r.id).length || none('0'), sort: r => -linked('asset', 'building', r.id).length }, { t: 'Meters', cls: 'num', cell: r => linked('meter', 'building', r.id).length || none('0'), sort: r => -linked('meter', 'building', r.id).length },
  ], by: [BY.field('primaryUse', 'Use', 'Not set'), BY.field('city', 'City', 'Not set')] });
}
