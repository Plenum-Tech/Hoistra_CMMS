/* The vendor's page for one work order, opened from a link (job.html#<token>). No sign-in: the token says which job, and
   the server decides what it may do. The vendor chooses the SOP they follow, or writes a new one, and ticks its steps. */
const token = location.hash.slice(1); const box = document.getElementById('job'); let J = null, steps = null, name = '', err = '', busy = false;
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]);
const day = d => d ? new Date(d.slice(0, 10) + 'T00:00:00Z').toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric', timeZone: 'UTC' }) : '';
async function call(path, body) {
  const r = await fetch('/api/vendor-job' + path, { method: body ? 'POST' : 'GET', headers: Object.assign({ 'X-Vendor-Link': token }, body ? { 'Content-Type': 'application/json' } : {}), body: body ? JSON.stringify(body) : undefined });
  const x = await r.json().catch(() => ({})); if (!r.ok) throw Object.assign(new Error(x.errors ? Object.values(x.errors).join(' ') : x.message || 'That did not work. Try again in a moment.'), { gone: r.status === 403 }); return x;
}
function draw(focus) {
  const done = J.steps.filter(s => s.done).length;
  box.innerHTML = `<p class="note">${esc(J.company)} · for ${esc(J.vendor)}</p><h1>${esc(J.title)}</h1><p class="note">${esc([J.ref, J.status, J.priority && J.priority + ' priority', J.due && 'due ' + day(J.due)].filter(Boolean).join(' · '))}</p>
    <section class="panel pad"><h2>Where and what</h2><div class="fields"><span class="k">Building</span><span>${esc([J.building, J.city].filter(Boolean).join(', ') || '—')}</span><span class="k">Asset</span><span>${esc(J.asset || '—')}</span><span class="k">Details</span><span>${esc(J.description || '—')}</span></div></section>
    <section class="panel pad"><h2>SOP${J.steps.length ? ` <span class="n">${done} of ${J.steps.length} steps</span>` : ''}</h2>${err ? `<div class="banner risk" role="alert"><div>${esc(err)}</div></div>` : ''}
      ${J.steps.map((s, i) => `<label class="task ${s.done ? 'done' : ''}"><input type="checkbox" data-i="${i}" ${s.done ? 'checked' : ''}>${esc(s.t)}</label>`).join('') || '<p class="note">Choose the SOP you will follow, or write yours first.</p>'}
      ${steps ? `<form id="new"><div class="fl full"><label for="nm">Name of the SOP</label><input id="nm" value="${esc(name)}" maxlength="200"></div>${steps.map((t, i) => `<div class="fl full"><label for="s${i}">Step ${i + 1}</label><input id="s${i}" class="st" value="${esc(t)}"></div>`).join('')}<div class="row"><button type="button" class="btn" id="more">Add a step</button><span class="sp"></span><button type="button" class="btn" id="no">Cancel</button><button class="btn pri">Save and use it</button></div></form>`
        : `<form id="pick" class="inl">${J.sops.length ? `<select id="sop" aria-label="SOP to follow">${J.sops.map(s => `<option value="${esc(s.id)}">${esc(s.name)} (${s.steps} step${s.steps === 1 ? '' : 's'})</option>`).join('')}</select><button class="btn pri">Use this SOP</button>` : ''}<button type="button" class="btn" id="write">Write a new SOP</button></form>`}</section>
    <p class="note">This link works until ${esc(day(new Date(J.until * 1000).toISOString()))}, for this work order only.</p>`;
  const f = focus && document.getElementById(focus); if (f) f.focus();
}
const keep = () => { name = document.getElementById('nm').value; steps = [...document.querySelectorAll('.st')].map(x => x.value); };
async function send(path, body, said, after) {
  if (busy) return; busy = true; err = ''; try { J = await call(path, body); if (after) after(); document.getElementById('say').textContent = said; } catch (e) { if (e.gone) return end(e.message); err = e.message; } finally { busy = false; } draw();
}
const end = msg => { document.title = 'Work order'; box.innerHTML = `<h1>This link is closed</h1><p>${esc(msg)}</p>`; };
box.addEventListener('change', ev => { if (ev.target.dataset.i != null) send('/step', { index: Number(ev.target.dataset.i), done: ev.target.checked }, ev.target.checked ? 'Step done.' : 'Step not done.'); });
box.addEventListener('click', ev => { const id = ev.target.id; if (id === 'write') { steps = ['']; name = ''; err = ''; draw('nm'); } else if (id === 'no') { steps = null; err = ''; draw('write'); } else if (id === 'more') { keep(); steps.push(''); draw('s' + (steps.length - 1)); } });
box.addEventListener('submit', ev => { ev.preventDefault(); if (ev.target.id === 'pick') return send('/sop', { sop: document.getElementById('sop').value }, 'SOP chosen.');
  keep(); const L = steps.map(t => t.trim()).filter(Boolean); if (!name.trim() || !L.length) { err = !name.trim() ? 'Name the SOP.' : 'Write at least one step.'; return draw(name.trim() ? 's0' : 'nm'); } send('/sop', { new: { name: name.trim(), steps: L.map(text => ({ text })) } }, 'SOP saved and chosen.', () => { steps = null; }); });
call('').then(x => { J = x; document.title = x.ref + ' ' + x.title; draw(); }).catch(e => end(e.message));
