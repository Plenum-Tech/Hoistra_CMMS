/* Ask Hoistra, connected. A question goes to Hoistra's own orchestrator (through the CMMS server, as the person signed in) and
   its answer is drawn here; the conversation is kept in Hoistra and can be carried on there. An instruction that changes a record
   stays in orch.js, which shows what it will save and waits for Confirm. When Hoistra cannot be reached, orch.js answers from
   the records on these pages and says so. */
const CHAT_KEY = 'hoistra.cmms.chat';
const HO = { st: null, at: 0, asking: null, run: null, n: 0, restored: '' };
const hoistraUp = () => !!(HO.st && HO.st.connected);
const clock = () => new Date().toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' });

/* ---------- which conversation ---------- */
function newChatId() { const b = crypto.getRandomValues(new Uint8Array(16)); return 'cmms-' + Array.from(b, x => x.toString(16).padStart(2, '0')).join(''); }
const chatOwner = () => ME.id + '|' + ((API.company || {}).id || '');
function savedChat() { try { const c = JSON.parse(localStorage.getItem(CHAT_KEY) || 'null'); return c && c.who === chatOwner() ? c.id : ''; } catch (e) { return ''; } }
function chatId() { if (!UI.orch.sid) UI.orch.sid = savedChat() || newChatId(); return UI.orch.sid; }
/* A new conversation, or another person or company: the old one stays in Hoistra, not on this screen. */
function chatReset(forget) { if (HO.run) { HO.run.stop.abort(); HO.run = null; } UI.orch.thread = []; UI.orch.sid = ''; UI.orch.last = null; HO.restored = ''; if (forget) { localStorage.removeItem(CHAT_KEY); HO.restored = 'new'; } }

/* ---------- is Hoistra there ---------- */
function hoistraStatus(force) {
  if (!API.on) return Promise.resolve(null); if (HO.asking) return HO.asking; if (!force && HO.st && Date.now() - HO.at < 60000) return Promise.resolve(HO.st);
  HO.asking = apiFetch('/api/orchestrator').catch(e => ({ connected: false, reason: e.message })).then(x => { const was = hoistraUp(), first = !HO.st; HO.st = x; HO.at = Date.now(); HO.asking = null; if (API.on && UI.orch.open && (first || was !== hoistraUp())) keepTyped(render); restoreChat(); return x; }); return HO.asking;
}
/* After a reload the conversation is read back from Hoistra, once. */
async function restoreChat() {
  const id = savedChat(); if (!hoistraUp() || !id || HO.restored || UI.orch.thread.length || (UI.orch.sid && UI.orch.sid !== id)) return; HO.restored = id;
  let t = null; try { t = (await apiFetch('/api/orchestrator/threads/' + encodeURIComponent(id))).thread; } catch (e) { return; }
  if (!t || !t.turns.length || UI.orch.thread.length || savedChat() !== id) return; UI.orch.sid = id;
  t.turns.slice(-20).forEach(x => { if (x.question) UI.orch.thread.push({ t: 'q', text: x.question }); if (x.answer) UI.orch.thread.push({ t: 'h', id: ++HO.n, st: 'ok', q: x.question, text: x.answer, sources: [], at: x.at ? fmtDT(x.at) : '' }); }); if (UI.orch.open) keepTyped(render);
}

/* ---------- asking ---------- */
/* What the person is looking at, so "this asset" means the one on screen. */
function hoistraContext() {
  const o = UI.drawer || (UI.assetPage ? { e: 'asset', id: UI.assetPage } : UI.personPage ? { e: 'person', id: UI.personPage } : null); const r = o && get(o.e, o.id); const last = !r && UI.orch.last && get(UI.orch.last.e, UI.orch.last.id) ? UI.orch.last : null;
  const name = (e, x) => `${ENT[e].lc} ${x.tag || x.ref || ''} "${label(x)}"${e !== 'building' && bldOf(e, x) ? ' at ' + nameOf('building', bldOf(e, x)) : ''}`;
  return ['Asked from the Hoistra CMMS, on its ' + TITLES[route()] + ' page.', r ? 'On screen: ' + name(o.e, r) + '. "This" or "it" means that record.' : last ? 'Last spoken about: ' + name(last.e, get(last.e, last.id)) + '.' : '', 'Records are created and changed by the CMMS itself, after the person confirms: answer the question, and do not create or change a record.'].filter(Boolean).join(' ');
}
async function readEvents(res, on) {
  const rd = res.body.getReader(), dec = new TextDecoder(); let buf = '';
  for (;;) { const { done, value } = await rd.read(); if (done) return; buf += dec.decode(value, { stream: true }); let i; while ((i = buf.indexOf('\n\n')) > -1) { const line = buf.slice(0, i); buf = buf.slice(i + 2); if (line.startsWith('data: ')) { let ev = null; try { ev = JSON.parse(line.slice(6)); } catch (e) { ev = null; } if (ev) on(ev); } } }
}
async function hoistraAsk(m) {
  const T = UI.orch.thread, stop = new AbortController(), run = { m, stop }; HO.run = run; const id = chatId(); localStorage.setItem(CHAT_KEY, JSON.stringify({ id, who: chatOwner() })); const here = () => UI.orch.thread === T && T.includes(m);
  const tick = setInterval(() => paintRun(m), 1000); let off = false;
  const settle = async () => { clearInterval(tick); if (HO.run === run) HO.run = null; m.at = clock(); const shown = here(); if (off) { HO.st = { connected: false, reason: m.text }; HO.at = Date.now(); if (shown) T[T.indexOf(m)] = localAnswer(m.q, m.text); } if (m.changed) { try { await reload(); } catch (e) { /* the next read shows it */ } } if (shown && UI.orch.thread === T && API.on) { keepTyped(render); const q = document.querySelector(`[data-hm="${m.id}"]`), th = document.getElementById('thread'); const ask = q && q.previousElementSibling; if (ask && th) th.scrollTop = ask.offsetTop - th.offsetTop - 10; } };
  try {
    const res = await apiFetch('/api/orchestrator/ask', { body: { message: m.q, session_id: id, context: hoistraContext() }, raw: true, signal: stop.signal });
    /* The answer comes before the line closes: Hoistra goes on to lay it out for its own chat. */
    await readEvents(res, ev => { if (m.st !== 'run') return; if (ev.type === 'step') { m.step = ev.text; paintRun(m); } else if (ev.type === 'draft') { m.draft = ev.text; paintRun(m); } else if (['answer', 'gate', 'error'].includes(ev.type)) { m.st = { answer: 'ok', gate: 'gate', error: 'err' }[ev.type]; m.text = ev.text || ''; m.sources = ev.sources || []; m.changed = !!ev.changed; m.fresh = !!ev.fresh; off = !!ev.offline; settle(); } });
    if (m.st === 'run') { m.st = 'err'; m.text = 'The answer did not arrive. Ask again.'; settle(); }
  } catch (e) { if (m.st !== 'run') return; if (stop.signal.aborted) m.st = 'stop'; else { m.st = 'err'; m.text = e.message || 'The answer did not arrive. Ask again.'; } settle(); }
}

/* ---------- drawing ---------- */
const secs = m => Math.max(0, Math.round((Date.now() - m.t0) / 1000)) + ' s';
function hoistraMsg(m) {
  const say = { run: () => `<div class="hrun"><i class="spin" aria-hidden="true"></i><span class="hs">${esc(m.step)}</span><span class="tm num">${secs(m)}</span><button class="btn sm" data-act="orch-stop">Stop</button></div><div class="md hd">${m.draft ? md(m.draft) : ''}</div>`,
    ok: () => `<div class="md">${md(m.text) || '<p>Hoistra had nothing to add.</p>'}</div>${m.sources.length ? `<p class="note">From ${m.sources.map(esc).join(', ')}.</p>` : ''}<span class="note">Answered by Hoistra${m.at ? ', ' + esc(m.at) : ''}.</span>`,
    gate: () => `${m.text ? `<p>${esc(m.text)}</p>` : ''}<p>Hoistra needs a decision before it goes on. Open this conversation in Hoistra to answer it.</p>`,
    err: () => `<p class="derr">${ic('alert', 13)}${esc(m.text)}</p><div class="drow">${m.fresh ? '<button class="btn sm" data-act="orch-new">New conversation</button>' : `<button class="btn sm" data-act="ask" data-q="${esc(m.q)}">Ask again</button>`}</div>`,
    stop: () => `<p class="note">Stopped.</p><div class="drow"><button class="btn sm" data-act="ask" data-q="${esc(m.q)}">Ask again</button></div>` };
  return `<div class="msg a ho h-${m.st}" data-hm="${m.id}" ${m.st === 'run' ? 'aria-busy="true"' : ''}>${say[m.st]()}</div>`;
}
/* While it works only its own lines change, so typing, focus and the rest of the page are left alone. */
function paintRun(m) {
  const el = document.querySelector(`[data-hm="${m.id}"]`); if (!el || m.st !== 'run') return; const th = document.getElementById('thread'); const low = th && th.scrollHeight - th.scrollTop - th.clientHeight < 60;
  el.querySelector('.hs').textContent = m.step; el.querySelector('.tm').textContent = secs(m); if (m.draft !== m.drawn) { el.querySelector('.hd').innerHTML = md(m.draft); m.drawn = m.draft; } if (low) th.scrollTop = th.scrollHeight;
}
const orchNote = () => hoistraUp() ? 'Connected to Hoistra. Questions go to its orchestrator; changes are made here, and only after you confirm.' : HO.st ? esc(HO.st.reason) + ' Answers come from the records on these pages.' : 'Connecting to Hoistra…';

/* ---------- the answer's Markdown ---------- */
/* Codes and names in an answer that are records here: a code anywhere, a building or vendor when it stands alone (in bold or in a table cell). */
function recordWords() { return once('building', 'words', () => { const M = new Map(); const put = (k, e, r) => { const w = esc(k || '').toLowerCase(); if (w.length < 4) return; M.set(w, M.has(w) && M.get(w).id !== r.id ? { two: true } : { e, id: r.id }); }; ['wo', 'request', 'ppm', 'asset', 'cert', 'part', 'meter', 'po', 'building', 'vendor'].forEach(e => list(e).forEach(r => { [r.ref, r.tag, r.partNo, r.certNo, r.code].forEach(k => put(k, e, r)); if (e === 'building' || e === 'vendor') put(r.name, e, r); })); return M; }); }
const recLink = (w, t) => { const x = recordWords().get(String(w).trim().toLowerCase()); return x && x.id ? `<button class="lk" data-act="open" data-e="${x.e}" data-id="${esc(x.id)}">${t}</button>` : ''; };
function inline(src) {
  const held = []; const hold = h => '\u0000' + (held.push(h) - 1) + '\u0000';
  const t = esc(src).replace(/&lt;br\s*\/?&gt;/gi, ' ').replace(/`([^`]+)`/g, (_, c) => hold(recLink(c, c) || `<code>${c}</code>`))
    .replace(/!?\[([^\]]+)\]\((https?:[^)\s]+)\)/g, (_, a, u) => hold(`<a href="${u}" target="_blank" rel="noopener noreferrer">${a}</a>`)).replace(/!?\[([^\]]+)\]\([^)]*\)/g, '$1')
    .replace(/\*\*(.+?)\*\*|__(.+?)__/g, (_, a, b) => { const x = a || b, l = recLink(x, x); return `<strong>${l ? hold(l) : x}</strong>`; }).replace(/(^|[\s(])\*([^*\s][^*]*?)\*(?=[\s).,;:!?]|$)/g, '$1<em>$2</em>');
  const out = t.split(/(<button[\s\S]*?<\/button>|<[^>]+>)/).map(p => p[0] === '<' ? p : p.replace(/\b[A-Za-z][A-Za-z0-9]*(?:-[A-Za-z0-9]+)+\b/g, w => recLink(w, w) || w)).join('');
  return out.replace(/\u0000(\d+)\u0000/g, (_, i) => held[Number(i)]);
}
const mdCell = c => { const w = c.replace(/^\*\*|\*\*$/g, ''); return recLink(esc(w), esc(w)) || inline(c); };
function md(src) {
  const L = String(src || '').replace(/\r/g, '').split('\n'), out = []; let i = 0; const ITEM = /^(\s*)(?:[-*+•]|(\d+)[.)])\s+(.*)$/; const rule = s => s != null && s.includes('-') && /^[\s|:-]+$/.test(s); const cells = s => s.trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(c => c.trim());
  const items = base => { const ord = !!L[i].match(ITEM)[2]; const li2 = []; while (i < L.length) { const m = L[i].match(ITEM); if (!m) { if (L[i].trim() && /^\s{2,}/.test(L[i]) && li2.length) { li2[li2.length - 1] += ' ' + inline(L[i].trim()); i++; continue; } if (!L[i].trim() && L[i + 1] && ITEM.test(L[i + 1])) { i++; continue; } break; } const d = m[1].length; if (d < base) break; if (d > base + 1 && li2.length) { li2[li2.length - 1] += items(d); continue; } li2.push(inline(m[3])); i++; } return `<${ord ? 'ol' : 'ul'}>${li2.map(x => `<li>${x}</li>`).join('')}</${ord ? 'ol' : 'ul'}>`; };
  while (i < L.length) {
    const s = L[i]; let m; if (!s.trim()) { i++; continue; }
    if (/^\s*```/.test(s)) { const c = []; i++; while (i < L.length && !/^\s*```/.test(L[i])) c.push(L[i++]); i++; out.push(`<pre>${esc(c.join('\n'))}</pre>`); continue; }
    if ((m = s.match(/^\s*#{1,6}\s+(.*?)\s*#*$/))) { out.push(`<h3>${inline(m[1].replace(/^\*\*|\*\*$/g, ''))}</h3>`); i++; continue; }
    if (s.includes('|') && rule(L[i + 1]) && L[i + 1].includes('|')) { const h = cells(s); i += 2; const rs = []; while (i < L.length && L[i].includes('|') && L[i].trim()) rs.push(cells(L[i++])); const num = h.map((_, k) => rs.length && rs.every(r => !r[k] || /^[£$€]?\s?-?[\d,.]+\s?(%|kWh|days?|hrs?)?$/.test(r[k]))); out.push(`<div class="mdt" tabindex="0" role="region" aria-label="Table in the answer"><table><thead><tr>${h.map((c, k) => `<th scope="col" class="${num[k] ? 'num' : ''}">${inline(c)}</th>`).join('')}</tr></thead><tbody>${rs.map(r => `<tr>${h.map((_, k) => `<td class="${num[k] ? 'num' : ''}">${mdCell(r[k] || '')}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`); continue; }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(s)) { out.push('<hr>'); i++; continue; }
    if (/^\s*>/.test(s)) { const c = []; while (i < L.length && /^\s*>/.test(L[i])) c.push(L[i++].replace(/^\s*>\s?/, '')); out.push(`<blockquote>${md(c.join('\n'))}</blockquote>`); continue; }
    if ((m = s.match(ITEM))) { out.push(items(m[1].length)); continue; }
    const c = []; while (i < L.length && L[i].trim() && !/^\s*(#{1,6}\s|```|>)/.test(L[i]) && !(c.length && ITEM.test(L[i])) && !(L[i].includes('|') && rule(L[i + 1]))) c.push(L[i++].trim()); if (!c.length) c.push(L[i++].trim()); out.push(`<p>${c.map(inline).join('<br>')}</p>`);
  }
  return out.join('');
}
