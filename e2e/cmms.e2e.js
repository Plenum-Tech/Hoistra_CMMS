/* End-to-end check of the CMMS screens against the LOCAL API (http://127.0.0.1:8710) and its throwaway Postgres.
   Run:  node e2e/cmms.e2e.js        (resets the local data first with scripts/reset_local_db.sh)
   The admin password is read from .env (CMMS_SEED_ADMIN_PASSWORD), which is gitignored; it is never printed.
   Everything is driven through real clicks and typing; screenshots go to e2e/out/. */
'use strict';
const pw = require('/usr/local/lib/node_modules/n8n/node_modules/playwright-core');
const fs = require('fs');
const path = require('path');
const { execSync, spawn } = require('child_process');

const ROOT = path.resolve(__dirname, '..');
const OUT = path.join(__dirname, 'out');
const BASE = process.env.CMMS_E2E_URL || 'http://127.0.0.1:8710';
if (!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(BASE)) throw new Error('These tests only run against a local CMMS API.');
const env = Object.fromEntries(fs.readFileSync(path.join(ROOT, '.env'), 'utf8').split('\n').filter(l => /^[A-Z_][A-Z0-9_]*=/.test(l)).map(l => [l.slice(0, l.indexOf('=')), l.slice(l.indexOf('=') + 1).trim().replace(/^["']|["']$/g, '')]));
const EMAIL = 'asha.patel@example.com';
const PASSWORD = env.CMMS_SEED_ADMIN_PASSWORD;
if (!PASSWORD) throw new Error('Set CMMS_SEED_ADMIN_PASSWORD in .env (local only).');
const PDF = Buffer.from('%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n');
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==', 'base64'); /* a real 1×1 image */
const CSV = 'Asset Tag,Description,Building,Location,Category,Contractor\nPMP-7,Booster pump 7,Bishopsgate Tower,Basement,Plumbing,Hydroflow Services\nFCU-12,Fan coil unit 12,Bishopsgate Tower,Level 12,HVAC,Thamesside Air\n';
const PAGES = ['home', 'tickets', 'work-orders', 'ppm', 'vendors', 'compliance', 'assets', 'parts', 'buildings', 'analytics', 'people', 'import', 'setup'];

const R = { pass: 0, fail: 0, failed: [], errors: [], expected: [], allow: [] };
let page = null;
const expect = (ok, msg) => { if (!ok) throw new Error(msg); };
const slug = s => s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 60);
/* E2E_ONLY=<regex> runs only the matching steps (and signing in), for a quick check while working. A full run is the real result. */
const ONLY = process.env.E2E_ONLY ? new RegExp(process.env.E2E_ONLY) : null;
async function step(name, fn) {
  if (ONLY && !ONLY.test(name) && !/^signs in$|^phone: signs in/.test(name)) { console.log('SKIP  ' + name); return; }
  try { await fn(); R.pass++; console.log('PASS  ' + name); }
  catch (e) { R.fail++; R.failed.push(name); console.log('FAIL  ' + name + '\n      ' + String(e.message).split('\n').slice(0, 3).join(' | ')); try { await page.screenshot({ path: path.join(OUT, 'fail-' + slug(name) + '.png') }); } catch (e2) { /* page gone */ }
    try { await closeLayers(page); } catch (e2) { /* page gone */ } } /* one failure must not cover the next step's page */
}
const sleep = ms => new Promise(r => setTimeout(r, ms));
const allowNet = status => R.allow.push(status);
function watch(p, label) {
  /* Chrome logs every 4xx answer as a console error. A step that provokes one on purpose says so with allowNet(status); only those are set aside. */
  p.on('console', m => { if (m.type() !== 'error') return; const t = m.text(); const i = R.allow.findIndex(st => t.includes('status of ' + st)); if (i > -1) { R.allow.splice(i, 1); R.expected.push(label + ': ' + t); } else R.errors.push(label + ': ' + t); });
  p.on('pageerror', e => R.errors.push(label + ' pageerror: ' + e.message));
}
/* The toast that says what a write did. Returns its text. */
async function toastHas(p, text, timeout) {
  await p.waitForFunction(t => { const el = document.getElementById('toast'); return el && !el.hidden && el.innerText.includes(t); }, text, { timeout: timeout || 10000 });
  return p.innerText('#toast');
}
async function nav(p, v) {
  const hidden = !(await p.isVisible('.sb .nav'));
  if (hidden) { await p.click('.bb [data-act=nav-more]'); await p.waitForSelector('.sb.open'); }
  await p.click(`.sb [data-act=go][data-v="${v}"]`); await p.waitForFunction(x => location.hash === '#' + x, v); await sleep(120);
}
/* A work order's tasks, files and updates arrive a moment after it opens. */
const ready = p => p.waitForFunction(() => !document.querySelector('.dw .reading'));
async function closeLayers(p) { for (let i = 0; i < 3; i++) { if (await p.$('.modal, .dw')) { await p.keyboard.press('Escape'); await sleep(80); } } }
/* Open a row: an asset opens its own page, anything else the record drawer. */
async function openRow(p, text) { await p.click(`tr[data-act=open]:has-text(${JSON.stringify(text)}) td.nm .t`); await p.waitForSelector('.dw, #apt, #ppt'); await ready(p); await sleep(80); }
async function selectByText(p, sel, prefix) {
  const v = await p.$eval(sel, (s, pre) => { const o = Array.from(s.options).find(x => x.text.trim().startsWith(pre)); return o ? o.value : null; }, prefix);
  expect(v != null, `no option starting "${prefix}" in ${sel}`); await p.selectOption(sel, v);
}
/* A link field is a menu when the list is short and a search box when it is long. This reads or sets either. */
const linkText = (p, k) => p.evaluate(x => { const s = document.getElementById('f_' + x); return s.tagName === 'SELECT' ? s.options[s.selectedIndex].text : s.value; }, k);
/* Open a folded group of a form by its title. */
async function openGroup(p, t) { const g = p.locator(`.modal details.fgrp[data-grp=${JSON.stringify(t)}]`); if (!(await g.evaluate(d => d.open))) await g.locator('summary').first().click(); await sleep(60); }
const chooseType = (p, sel, code) => p.selectOption(sel, code);
const text = (p, sel) => p.innerText(sel);
/* Clear the last toast, so the next wait sees the message of the write about to happen. */
const fresh = p => p.evaluate(() => { const t = document.getElementById('toast'); if (t) { t.hidden = true; t.innerHTML = ''; } });
const bad = t => ['undefined', 'NaN', '[object'].filter(x => t.includes(x));
/* A second LOCAL API for one check (read-only, or a purchase-order limit). It runs in its own process group, so stopping it
   stops uvicorn too, not just `uv`; a port still answering from an earlier run is refused rather than silently reused. */
function startLocalApi(port, extra) {
  try { execSync(`curl -s -m 2 http://127.0.0.1:${port}/api/health`, { stdio: 'pipe' }); const busy = execSync(`curl -s -m 2 -o /dev/null -w "%{http_code}" http://127.0.0.1:${port}/api/health`, { stdio: 'pipe' }).toString(); if (busy !== '000') throw new Error(`port ${port} is already in use; stop that server first`); } catch (e) { if (/already in use/.test(e.message)) throw e; }
  return spawn('uv', ['run', '--python', '3.12', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(port)], { cwd: path.join(ROOT, 'backend'), env: Object.assign({}, process.env, env, extra), stdio: 'ignore', detached: true });
}
function stopLocalApi(child) { try { process.kill(-child.pid, 'SIGTERM'); } catch (e) { try { child.kill('SIGTERM'); } catch (e2) { /* already gone */ } } }
async function signIn(p, base) {
  await p.goto((base || BASE) + '/'); await p.waitForSelector('#si_email');
  await p.fill('#si_email', EMAIL); await p.fill('#si_pw', PASSWORD); await p.click('form[data-form=signin] button');
  await p.waitForSelector('.tb h1', { timeout: 15000 });
}

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  console.log('Resetting the local data (scripts/reset_local_db.sh)…');
  execSync('sh scripts/reset_local_db.sh', { cwd: ROOT, stdio: 'pipe' });
  for (let i = 0; ; i++) { /* the API's pool replaces the connections the reset dropped */
    try { const r = await fetch(BASE + '/api/auth/login', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ email: EMAIL, password: PASSWORD }) }); if (r.ok) break; } catch (e) { /* not up yet */ }
    if (i > 30) throw new Error('The local API at ' + BASE + ' does not answer.'); await sleep(500);
  }
  const browser = await pw.chromium.launch({ channel: 'chrome', headless: true });
  const ctx = await browser.newContext({ viewport: { width: 1480, height: 920 } });
  page = await ctx.newPage(); watch(page, 'desktop'); const p = page;
  const st = {}; // refs found along the way
  const today = () => p.evaluate(() => TODAY);
  const plus = (d, n) => { const x = new Date(d + 'T00:00:00Z'); x.setUTCDate(x.getUTCDate() + n); return x.toISOString().slice(0, 10); };
  const proofFiles = [{ name: 'after_belt.png', mimeType: 'image/png', buffer: PNG }, { name: 'inspection_report.pdf', mimeType: 'application/pdf', buffer: PDF }];
  /* Complete the open work order with proof (and a certificate number when it renews one). Returns the toast. */
  async function completeWithProof(certNo) {
    await p.click('.dw [data-act=wo-complete]'); await p.waitForSelector('.modal[data-form=complete]');
    await p.setInputFiles('.modal [name=proof]', proofFiles); await p.waitForFunction(() => document.querySelectorAll('.modal .prow[data-row]').length === 2);
    if (certNo) await p.fill('#m_certNo', certNo);
    await fresh(p); await p.click('.modal .mf .btn.pri'); return toastHas(p, ' completed.');
  }

  await step('the sign-in card says it is the local test copy, and never shows the password', async () => {
    await p.goto(BASE + '/'); await p.waitForSelector('form[data-form=signin] .note'); const t = await text(p, '.gate');
    expect(t.includes('Local test copy') && t.includes('asha.patel@example.com') && t.includes('CMMS_SEED_ADMIN_PASSWORD'), 'card: ' + t); expect(!t.includes(PASSWORD) && !(await p.content()).includes(PASSWORD), 'the password is on the page');
  });

  await step('signs in', async () => { await signIn(p); expect((await text(p, '.tb h1')) === 'Home', 'Home did not open'); await p.waitForSelector('.at'); await p.screenshot({ path: path.join(OUT, 'home.png') }); });

  await step('the menu is in the new order with the new names', async () => {
    const want = ['Home', 'Tickets', 'Work orders', 'PPM', 'Vendors', 'Compliance', 'Assets & energy', 'Parts & inventory', 'Buildings', 'Analytics', 'People & teams', 'Import data', 'Setup'];
    const got = await p.$$eval('.sb .nav .nl', x => x.map(y => y.textContent.trim())); expect(JSON.stringify(got) === JSON.stringify(want), 'menu: ' + got.join(', '));
    const body = await text(p, 'body'); expect(!/\bRequests?\b|Planned maintenance|Planned task/.test(body), 'old wording on Home');
  });

  await step('every page renders without undefined, NaN or [object, and old addresses still land', async () => {
    for (const v of PAGES) { await p.evaluate(h => { location.hash = h; }, v); await sleep(200); const t = await text(p, 'body'); const b = bad(t); expect(!b.length, `${v} shows ${b.join(', ')}`); expect(!/\bRequests?\b|Planned maintenance/.test(await text(p, 'main')), v + ' still says Requests or Planned maintenance'); }
    for (const [old, title] of [['energy', 'Assets & energy'], ['requests', 'Tickets'], ['planned', 'PPM']]) { await p.evaluate(h => { location.hash = h; }, old); await sleep(200); expect((await text(p, '.tb h1')) === title, old + ' went to ' + (await text(p, '.tb h1'))); }
    await nav(p, 'home');
  });

  await step('Home attention count equals its badge, and lists the work orders awaiting approval', async () => {
    const urgent = '.panel:has(h2:has-text("Urgent now"))'; const n = Number(await text(p, urgent + ' .ph h2 .n')); const bd = Number((await text(p, '.sb [data-v=home] .bd')).replace(/\D+/g, ''));
    const rows = await p.$$eval(urgent + ' > .at', x => x.length); const all = await p.$('[data-act=attn-all]');
    expect(n > 0 && n === bd, `attention ${n} vs badge ${bd}`); expect(all ? rows === 8 : rows === n, `${rows} rows shown for a count of ${n}`);
    if (all) { await p.click('[data-act=attn-all]'); await sleep(100); } expect(/\d+ work orders? awaiting approval/.test(await text(p, '.panel:has(h2:has-text("Coming up"))')), 'no awaiting-approval row');
  });

  await step('breadcrumb: Home › page › record, each clickable', async () => {
    await nav(p, 'work-orders'); const c = await p.$$eval('.inner .crumbs button', x => x.map(y => y.textContent)); expect(c.join('|') === 'Home|Work orders', 'page crumbs: ' + c.join('|'));
    await openRow(p, 'Top up CH-1 compressor oil'); const d = await p.$$eval('.dw .crumbs button', x => x.map(y => y.textContent)); expect(d.join('|') === 'Home|Work orders|Top up CH-1 compressor oil', 'record crumbs: ' + d.join('|'));
    await p.click('.dw .crumbs button:has-text("Work orders")'); await p.waitForFunction(() => !document.querySelector('.dw') && location.hash === '#work-orders');
    await openRow(p, 'Top up CH-1 compressor oil'); await p.click('.dw .crumbs button:has-text("Home")'); await p.waitForFunction(() => location.hash === '#home'); expect((await text(p, '.tb h1')) === 'Home', 'Home crumb');
  });

  await step('an asset opens as its own page with collapsible sections; Back works', async () => {
    await nav(p, 'assets'); expect(!(await p.$('.subtab[data-v=energy]')), 'the Meters tab is still there'); await openRow(p, 'AHU-3 Air handling unit');
    expect(/^#assets\/[0-9a-f-]{36}$/.test(await p.evaluate(() => location.hash)), 'address ' + await p.evaluate(() => location.hash)); st.ahu = (await p.evaluate(() => location.hash)).split('/')[1];
    const secs = await p.$$eval('details.sec > summary h3', x => x.map(y => y.childNodes[0].textContent.trim())); expect(JSON.stringify(secs) === JSON.stringify(['Details', 'Sub-assets', 'Meters & readings', 'Work orders', 'PPM', 'Parts', 'Documents & certificates']), 'sections: ' + secs.join(', '));
    expect(await p.$('details[data-sec=a-meters] svg.lc'), 'no meter chart'); expect((await text(p, '.inner .crumbs')).includes('AHU-3'), 'no asset crumb');
    await p.click('details[data-sec=a-parts] > summary'); expect(!(await p.$eval('details[data-sec=a-parts]', d => d.open)), 'Parts did not fold'); await p.click('details[data-sec=a-parts] > summary');
    await p.click('details[data-sec=a-wos] .woline .lk'); await p.waitForSelector('.dw'); await p.goBack(); await p.waitForFunction(() => !document.querySelector('.dw')); expect(await p.$('#apt'), 'Back did not return to the asset page');
  });

  await step('a building page shows the meters that belong to the building itself', async () => {
    await nav(p, 'buildings'); await openRow(p, 'Bishopsgate Tower'); const m = await text(p, '.dw details[data-sec=bmeters]'); expect(m.includes('Main incomer') && !m.includes('AHU-3 electricity'), 'building meters: ' + m.replace(/\s+/g, ' '));
    expect(await p.$('.dw details[data-sec=bmeters] svg.lc'), 'no chart'); await closeLayers(p); await nav(p, 'assets'); await openRow(p, 'AHU-3 Air handling unit');
  });

  await step('asset page: a reading above the alert level raises one work order, and a second reading reuses it', async () => {
    await fresh(p); await p.fill('details[data-sec=a-meters] form[data-form=reading] input[name=v]', '2500'); await p.click('details[data-sec=a-meters] form[data-form=reading] button');
    const t = await toastHas(p, 'It is above the alert level'); st.woMeter = (t.match(/WO-\d+/) || [])[0]; expect(t.includes(' raised.') && st.woMeter, t);
    await fresh(p); await p.fill('details[data-sec=a-meters] form[data-form=reading] input[name=v]', '2600'); await p.click('details[data-sec=a-meters] form[data-form=reading] button');
    const t2 = await toastHas(p, 'is already looking at it'); expect(t2.includes(st.woMeter), 'a second work order was raised: ' + t2);
    expect((await text(p, 'details[data-sec=a-meters]')).includes('2,600'), 'latest reading not shown');
  });

  await step('asset page: adds a sub-asset, pre-linked to its parent and building', async () => {
    await p.click('details[data-sec=a-sub] [data-act=add-linked][data-e=asset]'); await p.waitForSelector('.modal');
    expect((await linkText(p, 'parent')).startsWith('AHU-3'), 'parent not set'); expect((await linkText(p, 'building')).startsWith('Bishopsgate Tower'), 'building not set'); expect((await p.inputValue('#f_status')) === 'Active', 'a new asset does not start Active');
    await p.fill('#f_name', 'AHU-3 supply fan'); await p.fill('#f_tag', 'AHU-3-SF'); await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, ' added.');
    await p.waitForFunction(() => document.getElementById('apt') && document.getElementById('apt').textContent === 'AHU-3 supply fan');
    const c = await p.$$eval('.inner .crumbs button', x => x.map(y => y.textContent)); expect(c.join('|') === 'Home|Assets & energy|AHU-3|AHU-3-SF', 'crumbs ' + c.join('|'));
    await p.click('.inner .crumbs button:has-text("AHU-3") >> nth=0'); await p.waitForFunction(() => document.getElementById('apt').textContent === 'AHU-3 Air handling unit');
    expect((await text(p, 'details[data-sec=a-sub]')).includes('AHU-3 supply fan'), 'sub-asset not listed');
  });

  await step('asset page: documents by kind; a warranty sets the warranty expiry, a certificate is filed in Compliance', async () => {
    const d0 = await today(); const form = 'details[data-sec=a-docs] form[data-form=asset-doc]';
    await p.selectOption(form + ' select[name=kind]', 'Warranty document'); expect(await p.isHidden(form + ' select[name=certType]'), 'certificate type shown for a warranty');
    await p.fill(form + ' input[name=description]', 'Daikin 5-year warranty'); await p.fill(form + ' input[name=expires]', plus(d0, 21)); await p.setInputFiles(form + ' input[name=file]', { name: 'Daikin_warranty.pdf', mimeType: 'application/pdf', buffer: PDF });
    await fresh(p); await p.click(form + ' button'); await toastHas(p, 'Warranty expiry set');
    await p.selectOption(form + ' select[name=kind]', 'Certificate'); await p.fill(form + ' input[name=description]', 'Pressure system examination'); await p.fill(form + ' input[name=expires]', plus(d0, 200));
    await p.setInputFiles(form + ' input[name=file]', { name: 'PSSR_AHU3.pdf', mimeType: 'application/pdf', buffer: PDF }); await fresh(p); await p.click(form + ' button'); await toastHas(p, 'filed in Compliance');
    const docs = await text(p, 'details[data-sec=a-docs]'); expect(docs.includes('Daikin 5-year warranty') && docs.includes('Pressure system examination') && docs.includes('Certificates in Compliance'), 'documents not listed');
    expect((await text(p, 'details[data-sec=a-details]')).includes(new Date(plus(d0, 21) + 'T00:00:00Z').toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: 'numeric', timeZone: 'UTC' })), 'warranty expiry not shown in Details');
    await p.screenshot({ path: path.join(OUT, 'asset-page.png'), fullPage: true });
    await nav(p, 'home'); if (await p.$('[data-act=attn-all]')) { const t = await text(p, '[data-act=attn-all]'); if (/Show all/.test(t)) await p.click('[data-act=attn-all]'); } expect((await text(p, 'main')).includes('warranty expires in 21 days'), 'expiring warranty not on Home');
  });

  await step('raises a work order from an asset with an attachment, pre-filled with its building and an approved vendor (Apex is blocked)', async () => {
    await nav(p, 'assets'); await openRow(p, 'AHU-3 Air handling unit'); await p.click('.apage [data-act=add-linked][data-e=wo]'); await p.waitForSelector('.modal');
    const bld = await linkText(p, 'building'); const ven = await linkText(p, 'vendor');
    expect(bld.startsWith('Bishopsgate Tower'), 'building ' + bld); expect(ven.startsWith('Thamesside Air'), 'vendor ' + ven); expect(await p.isVisible('#f_ppm'), 'PPM is not a normal field');
    expect((await text(p, '.modal')).includes('Apex Mechanical usually does this but is blocked'), 'no blocked-vendor note');
    await p.fill('#f_title', 'Check AHU-3 belt tension'); await p.setInputFiles('.modal [name=attpick]', { name: 'Hot_works_permit.pdf', mimeType: 'application/pdf', buffer: PDF });
    await p.waitForSelector('.attblock .prow'); expect((await p.inputValue('#f_title')) === 'Check AHU-3 belt tension', 'title lost when a file was added');
    await p.selectOption('.attblock .prow select[data-k=kind]', 'permit'); await p.fill('.attblock .prow input[data-k=description]', 'Hot works permit');
    await fresh(p); await p.click('.modal .mf .btn.pri'); const t = await toastHas(p, ' added.'); st.woAsset = t.match(/WO-\d+/)[0]; expect(t.includes('1 file attached'), t);
    await p.waitForSelector('.dw'); await ready(p); const d = await text(p, '.dw'); expect(d.includes('Check AHU-3 belt tension') && d.includes('Thamesside Air') && d.includes('Awaiting approval'), 'work order drawer');
    expect(d.includes('Permit') && d.includes('Hot works permit'), 'attachment not shown by kind'); expect(await p.$('.dw [data-act=edit]'), 'Edit hidden before approval');
    const tasks = await p.$eval('.dw', x => (Array.from(x.querySelectorAll('section h3')).find(h => h.textContent.startsWith('SOPs')) || {}).textContent || ''); expect(tasks.includes('0 of 5'), 'the HVAC checklist was not added: ' + tasks);
  });

  await step('approve → edit → start → complete with proof; Edit stays until the order is completed', async () => {
    await fresh(p); await p.click('.dw [data-act=wo-approve]'); await toastHas(p, st.woAsset + ' approved.');
    expect((await text(p, '.dw .meta')).includes('Approved'), 'not approved'); expect(await p.$('.dw [data-act=edit]'), 'Edit not offered after approval'); await p.click('.dw [data-act=edit]'); await p.waitForSelector('.modal[data-form=save]');
    expect(!(await p.$('.modal #f_vendor')) && !!(await p.$('.modal #f_title')), 'an approved order still offers its vendor in the form'); await p.fill('#f_description', 'Access is from the service yard'); await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, 'saved.');
    await p.waitForSelector('.dw'); expect((await text(p, '.dw .meta')).includes('Approved') && !(await text(p, '.dw .meta')).includes('Vendor blocked'), 'editing changed the status, or a vendor flag sits by it');
    await fresh(p); await p.click('.dw [data-act=wo-start]'); await toastHas(p, 'is in progress');
    await p.click('.dw [data-act=wo-complete]'); await p.waitForSelector('.modal[data-form=complete]'); await p.click('.modal .mf .btn.pri'); await p.waitForSelector('#e_proof'); expect((await text(p, '#e_proof')).includes('at least one'), 'proof not required');
    await p.setInputFiles('.modal [name=proof]', proofFiles); await p.waitForFunction(() => document.querySelectorAll('.modal .prow[data-row]').length === 2);
    await p.selectOption('.modal .prow[data-row] >> nth=1 >> select[data-k=reviewedBy]', 'Vendor'); await p.fill('.modal .prow[data-row] >> nth=0 >> input[data-k=description]', 'New belt fitted');
    await p.screenshot({ path: path.join(OUT, 'complete-form.png') });
    await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, st.woAsset + ' completed.');
    const d = await text(p, '.dw'); expect(!(await p.$('.dw [data-act=edit]')), 'Edit offered on a completed order'); expect(d.includes('Completion proof: photo or video') && d.includes('Completion proof: inspection report'), 'proof not shown'); expect(d.includes('reviewed by Vendor') && d.includes('New belt fitted'), 'reviewer or description missing');
  });

  await step('an update carries a photo', async () => {
    await p.fill('.dw form[data-form=update-add] input[name=t]', 'Belt tension checked a week later'); await p.setInputFiles('.dw form[data-form=update-add] input[name=files]', { name: 'belt_week_later.png', mimeType: 'image/png', buffer: PNG });
    await fresh(p); await p.click('.dw form[data-form=update-add] button'); await toastHas(p, 'Update posted with 1 file.');
    const u = await text(p, '.dw .upd'); expect(u.includes('Belt tension checked a week later') && u.includes('belt_week_later.png'), 'update: ' + u); expect(await p.$('.dw .upd [data-act=file-open]'), 'no Open on the update file');
    expect(!(await text(p, '.dw')).includes('Photos and files'), 'the old Photos and files block is still there');
    await p.$eval('.dw .dwb', el => { const h = Array.from(el.querySelectorAll('section h3')).find(x => x.textContent.startsWith('Attachments')); if (h) h.scrollIntoView(); }); await p.screenshot({ path: path.join(OUT, 'work-order-attachments.png') });
  });

  await step('a blocked vendor needs a reason; reject with a reason', async () => {
    await closeLayers(p); await nav(p, 'work-orders'); await p.click('.filters [data-act=add][data-e=wo]'); await p.waitForSelector('.modal');
    await p.fill('#f_title', 'Rebalance AHU-3 dampers'); await selectByText(p, '#f_building', 'Bishopsgate Tower'); await selectByText(p, '#f_asset', 'AHU-3 Air'); await selectByText(p, '#f_vendor', 'Apex Mechanical');
    await p.waitForSelector('#f_why'); await p.click('.modal .mf .btn.pri'); await p.waitForSelector('#e_vendor'); expect((await text(p, '#e_vendor')).includes('is blocked'), 'no error under the vendor');
    await p.fill('#f_why', 'Only firm with the damper actuator in stock'); await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, ' added.'); await p.waitForSelector('.dw'); await ready(p);
    expect((await text(p, '.dw')).includes('Apex Mechanical is blocked but is being used anyway'), 'override not shown');
    await p.click('.dw [data-act=wo-reject]'); await p.waitForSelector('.modal[data-form=wo-reject]'); await p.click('.modal .mf .btn.pri'); await p.waitForSelector('#e_why');
    await p.fill('#m_why', 'Apex cannot attend until January'); await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, ' rejected.');
    const d = await text(p, '.dw'); expect(d.includes('Rejected: Apex cannot attend until January') && !(await p.$('.dw [data-act=edit]')), 'rejection not shown');
  });

  await step('ticket: approve choosing a vendor → work order completed → ticket Closed with its time', async () => {
    await closeLayers(p); await nav(p, 'tickets'); await p.click('tr:has-text("Plant room B2 unusually warm") [data-act=req-approve]'); await p.waitForSelector('.modal');
    expect(/Approve REQ-[0-9A-F]{6} and assign it/.test(await text(p, '.modal h2')), 'approve form title');
    await selectByText(p, '#m_vendor', 'Thamesside Air'); await selectByText(p, '#m_team', 'Site technicians');
    await p.screenshot({ path: path.join(OUT, 'approve-form.png') });
    await fresh(p); await p.click('.modal .mf .btn.pri'); const t = await toastHas(p, 'approved.'); expect(t.includes('assigned to Thamesside Air'), t);
    await p.waitForSelector('.dw'); await ready(p); expect((await text(p, '.dw .meta')).includes('Approved'), 'a work order made from a ticket should start Approved');
    await completeWithProof();
    await closeLayers(p); await nav(p, 'tickets'); const row = await text(p, 'tr:has-text("Plant room B2 unusually warm")');
    expect(row.includes('Approved') && row.includes('Closed') && /\d{2}:\d{2}[\s\S]*\d{2}:\d{2}/.test(row), 'ticket row: ' + row.replace(/\s+/g, ' '));
    const head = await p.$$eval('thead th', x => x.map(y => y.textContent.trim())); expect(head.join('|') === 'Ticket|Where|Raised|Decision|Status|Work order', 'columns ' + head.join('|'));
    await p.screenshot({ path: path.join(OUT, 'tickets.png') });
  });

  await step('a double click sends one write, not two', async () => {
    await nav(p, 'ppm'); let n = 0; const count = r => { if (r.method() === 'POST' && r.url().includes('/api/actions/raise-ppm')) n++; }; p.on('request', count);
    await fresh(p); await p.dblclick('tr:has-text("L2 six-monthly thorough examination") [data-act=ppm-raise]'); await toastHas(p, ' raised from PPM-'); await sleep(500); p.off('request', count);
    expect(n === 1, n + ' requests were sent'); await closeLayers(p);
  });

  await step('PPM: an end date in the past stops it raising work orders; a document is kept on it', async () => {
    const d0 = await today(); await nav(p, 'ppm'); await p.click('.filters [data-act=add][data-e=ppm]'); await p.waitForSelector('.modal');
    expect((await text(p, '.modal h2')) === 'Add PPM', 'form title ' + await text(p, '.modal h2'));
    await openGroup(p, 'More'); await p.setInputFiles('#f_file', { name: 'FAP_test_procedure.pdf', mimeType: 'application/pdf', buffer: PDF }); await p.waitForFunction(() => document.querySelector('.modal') && document.querySelector('.modal').innerText.includes('FAP_test_procedure.pdf'));
    await p.fill('#f_title', 'FAP-1 weekly call point test'); await selectByText(p, '#f_asset', 'FAP-1'); await p.selectOption('#f_frequency', 'Weekly'); await p.fill('#f_nextDue', plus(d0, 3));
    await p.fill('#f_endsOn', plus(d0, -1));
    await fresh(p); await p.click('.modal .mf .btn.pri'); const t = await toastHas(p, ' added.'); st.ppm = t.match(/PPM-[0-9A-F]{6}/)[0];
    await p.waitForSelector('.dw'); const d = await text(p, '.dw'); expect(d.includes('raises no more work orders') && d.includes('FAP_test_procedure.pdf') && !(await p.$('.dw [data-act=ppm-raise]')), 'ended PPM drawer');
    await closeLayers(p); expect((await text(p, 'tr:has-text("FAP-1 weekly call point test")')).includes('Ended'), 'list does not say Ended');
    await p.click('.tb .askb'); await p.waitForSelector('#oq'); await p.fill('#oq', 'Raise ' + st.ppm); await p.keyboard.press('Enter'); await p.waitForSelector('.msg.draft');
    allowNet(409); await p.click('.msg.draft [data-act=draft-ok]'); await p.waitForSelector('.msg.draft .derr'); expect(/ended/i.test(await text(p, '.msg.draft .derr')), 'server did not refuse: ' + await text(p, '.msg.draft .derr'));
    await p.click('.msg.draft [data-act=draft-no]'); await p.click('.dock [data-act=orch-toggle][aria-label="Close Ask Hoistra"]');
  });

  await step('renews a building certificate: approve, complete with proof and a certificate number, the old one is replaced', async () => {
    await closeLayers(p); await nav(p, 'compliance'); await p.click('tr:has-text("EICR") [data-act=cert-renew]');
    const t = await toastHas(p, 'raised to renew'); st.woCert = t.match(/WO-\d+/)[0]; await p.waitForSelector('.dw'); await ready(p); expect((await text(p, '.dw .meta')).includes('Awaiting approval'), 'renewal not awaiting approval');
    await fresh(p); await p.click('.dw [data-act=wo-approve]'); await toastHas(p, ' approved.');
    const t2 = await completeWithProof('EICR-301-2026'); expect(t2.includes('EICR-301-2026 filed in Compliance'), 'no certificate filed: ' + t2);
    await p.fill('#cmd', 'EICR-301-2021'); await p.waitForSelector('#cmdpop .cr[data-act=cmd-open]'); await p.keyboard.press('Enter'); await p.waitForSelector('.dw');
    expect((await text(p, '.dw')).includes('Replaced by EICR-301-2026'), 'old EICR not replaced');
  });

  await step('records a new vendor certificate for Apex, and Apex is unblocked', async () => {
    await closeLayers(p); await nav(p, 'vendors'); await openRow(p, 'Apex Mechanical'); expect((await text(p, '.dw')).includes('Blocked: CHAS Premium Plus / SSIP Certificate expired'), 'Apex was not blocked');
    await p.click('.dw [data-act=cert-record]'); await p.waitForSelector('#m_certNo'); await p.fill('#m_certNo', 'CHAS-99001'); await fresh(p); await p.click('.modal .mf .btn.pri');
    const t = await toastHas(p, 'is marked replaced'); expect(t.includes('Apex Mechanical is approved again'), t);
    await closeLayers(p); expect((await text(p, 'tr:has-text("Apex Mechanical")')).includes('Approved'), 'Apex row not approved');
  });

  await step('vendor record: contract and other document uploads, kept apart from certificates', async () => {
    const d0 = await today(); await openRow(p, 'Thamesside Air'); const f = '.dw form[data-form=vendor-contract]';
    await p.fill(f + ' input[name=name]', 'Planned maintenance 2027'); await p.fill(f + ' input[name=start]', d0); await p.fill(f + ' input[name=end]', plus(d0, 20)); await p.fill(f + ' input[name=value]', '12000');
    await p.setInputFiles(f + ' input[name=file]', { name: 'Thamesside_contract.pdf', mimeType: 'application/pdf', buffer: PDF }); await fresh(p); await p.click(f + ' button'); await toastHas(p, 'Contract “Planned maintenance 2027” added');
    const g = '.dw form[data-form=vendor-doc]'; await p.fill(g + ' input[name=name]', 'Insurance schedule'); await p.setInputFiles(g + ' input[name=file]', { name: 'Insurance_schedule.pdf', mimeType: 'application/pdf', buffer: PDF }); await fresh(p); await p.click(g + ' button'); await toastHas(p, 'added to Thamesside Air');
    const k = await text(p, '.dw details[data-sec=vcontracts]'); expect(k.includes('Planned maintenance 2027') && /Ends in 20 d/.test(k) && k.includes('£12,000'), 'contract: ' + k.replace(/\s+/g, ' '));
    expect((await text(p, '.dw details[data-sec=vdocs]')).includes('Insurance schedule'), 'document not listed'); expect(/CHAS|SSIP/.test(await text(p, '.dw details[data-sec=vcerts]')), 'certificates section');
    await p.screenshot({ path: path.join(OUT, 'vendor-record.png') });
  });

  await step('Add vendor with a contract and a certificate in the optional documents', async () => {
    const d0 = await today(); await closeLayers(p); await p.click('.filters [data-act=add][data-e=vendor]'); await p.waitForSelector('.modal');
    await p.fill('#f_name', 'Brightwell Electrical'); await p.fill('#f_trade', 'Electrical'); await p.check('.modal fieldset.multi label:has-text("Aire Mill Court") input'); await openGroup(p, 'Contact'); await p.fill('#f_email', 'office@brightwell.example'); await openGroup(p, 'Documents');
    await p.fill('#m_vc_name', 'Electrical testing 2027'); await p.setInputFiles('#m_vc_file', { name: 'Brightwell_contract.pdf', mimeType: 'application/pdf', buffer: PDF });
    await chooseType(p, '#m_vcert_type', 'NICEIC'); await p.fill('#m_vcert_no', 'NIC-55120'); await p.fill('#m_vcert_exp', plus(d0, 300));
    await fresh(p); await p.click('.modal .mf .btn.pri'); const t = await toastHas(p, 'With a contract and a certificate'); await p.waitForSelector('.dw');
    const d = await text(p, '.dw'); expect(d.includes('Electrical testing 2027') && /NICEIC/.test(d) && d.includes('Approved') && d.includes('Aire Mill Court') && d.includes('office@brightwell.example'), 'vendor record: ' + t + ' / ' + d.replace(/\s+/g, ' ').slice(0, 900));
  });

  await step('compliance has building and vendor tabs, each grouped', async () => {
    await closeLayers(p); await nav(p, 'compliance'); const tabs = await p.$$eval('.subtabs .subtab', x => x.map(y => y.childNodes[0].textContent.trim())); expect(tabs.join('|') === 'Building certificates|Vendor certificates', 'tabs ' + tabs.join('|'));
    const bg = await p.$$eval('details.cgrp > summary', x => x.map(y => y.innerText)); expect(bg.length === 2 && bg.some(x => x.includes('Bishopsgate Tower')) && bg.some(x => x.includes('Aire Mill Court')), 'building groups: ' + bg.join(' | '));
    expect((await text(p, 'details.cgrp:has-text("Bishopsgate Tower")')).includes('Pressure Vessel Inspection Certificate'), 'the asset certificate is not in Compliance');
    await p.screenshot({ path: path.join(OUT, 'compliance-building.png'), fullPage: true });
    await p.click('.subtab:has-text("Vendor certificates")'); const vg = await p.$$eval('details.cgrp > summary', x => x.length); expect(vg >= 5, vg + ' vendor groups'); await p.click('[data-act=cert-view][data-v=flat]'); expect((await p.$$('details.cgrp')).length === 0 && (await p.$$('tr[data-act=open]')).length >= 5, 'one list'); await p.click('[data-act=cert-view][data-v=fold]');
    expect(!(await p.$$eval('tr[data-act=open]', x => x.some(y => /Electrical Installation Condition/.test(y.innerText)))), 'a building certificate on the vendor tab'); await p.click('.subtab:has-text("Building certificates")');
  });

  await step('a certificate whose details differ is recorded with a note, and it fails', async () => {
    await openRow(p, 'LOLER Thorough Examination'); await p.click('.dw form[data-form=verify] label.segi:has-text("Details differ")'); await fresh(p); await p.click('.dw form[data-form=verify] button'); await toastHas(p, 'Add a note'); await p.fill('.dw form[data-form=verify] input[name=note]', 'The PDF names another lift');
    await fresh(p); await p.click('.dw form[data-form=verify] button'); await toastHas(p, 'recorded as'); expect((await text(p, '.dw .meta')).includes('Failed verification'), 'not failed');
  });

  await step('uploads a PDF to a certificate and opens it', async () => {
    await closeLayers(p); await openRow(p, 'Gas Safety Certificate'); await fresh(p); await p.setInputFiles('.dw input[data-change=cert-file]', { name: 'Gas_safety_BLR-1.pdf', mimeType: 'application/pdf', buffer: PDF });
    await toastHas(p, 'Gas_safety_BLR-1.pdf attached to '); await p.waitForSelector('.dw [data-act=file-open]');
    const resp = p.waitForResponse(r => r.url().includes('/api/files/') && r.request().method() === 'GET'); const pop = p.context().waitForEvent('page');
    await p.click('.dw [data-act=file-open]'); const r = await resp; const popup = await pop;
    expect(r.status() === 200 && /pdf/.test(r.headers()['content-type'] || ''), 'file answered ' + r.status()); expect((await r.body()).slice(0, 5).toString() === '%PDF-', 'not the uploaded PDF');
    await popup.waitForURL(/^blob:/, { timeout: 5000 }).catch(() => {}); expect(popup.url().startsWith('blob:'), 'not opened: ' + popup.url()); await popup.close();
  });

  await step('reorders a part, approves and receives the order, and stock rises', async () => {
    await closeLayers(p); await nav(p, 'parts'); const before = parseInt((await text(p, 'tr:has-text("Fan belt SPA-1250") td.num')).trim(), 10);
    await p.click('tr:has-text("Fan belt SPA-1250") [data-act=part-reorder]'); await p.waitForSelector('.modal'); const qty = Number(await p.inputValue('#f_quantity'));
    await fresh(p); await p.click('.modal .mf .btn.pri'); const t = await toastHas(p, ' added.'); st.po = t.match(/PO-[0-9A-F]{6}/)[0];
    await fresh(p); await p.click('.dw [data-act=po-status][data-s=Approved]'); await toastHas(p, st.po + ' approved'); await fresh(p); await p.click('.dw [data-act=po-receive]'); await toastHas(p, st.po + ' received.');
    await closeLayers(p); await p.click('.subtab:has-text("Parts")'); const after = parseInt((await text(p, 'tr:has-text("Fan belt SPA-1250") td.num')).trim(), 10); expect(after === before + qty, `stock ${before} + ${qty} became ${after}`);
  });

  await step('Undo from the toast restores the record', async () => {
    await nav(p, 'assets'); await openRow(p, 'CH-1 Chiller'); await p.click('.apage [data-act=edit]'); await p.waitForSelector('#f_space');
    expect((await p.$eval('#f_space', s => s.options[s.selectedIndex].text)).startsWith('Roof plant, Level 33'), 'space picker does not show the current space'); await selectByText(p, '#f_space', 'Core B');
    await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, ' saved.'); expect((await text(p, 'details[data-sec=a-details]')).includes('Core B'), 'edit not shown');
    await p.click('#toast .tundo'); await toastHas(p, 'Undone.'); await p.waitForFunction(() => document.querySelector('details[data-sec=a-details]').innerText.includes('Roof plant, Level 33'));
  });

  await step('the server\'s own checks show under the field (an asset code already in use)', async () => {
    await nav(p, 'assets'); await p.click('.filters [data-act=add][data-e=asset]'); await p.waitForSelector('.modal'); await p.fill('#f_name', 'Second air handler'); await selectByText(p, '#f_building', 'Aire Mill Court'); await p.fill('#f_tag', 'AHU-3');
    allowNet(422); await p.click('.modal .mf .btn.pri'); await p.waitForSelector('#e_tag'); expect((await text(p, '#e_tag')).length > 5, 'no message'); await closeLayers(p);
  });

  await step('deleting a record others link to is refused with the server\'s message in a toast', async () => {
    await openRow(p, 'AHU-3 Air handling unit'); await p.click('.apage [data-act=edit]'); await p.waitForSelector('.modal [data-act=delete]');
    await fresh(p); allowNet(409); await p.click('.modal [data-act=delete]'); await p.waitForFunction(() => { const el = document.getElementById('toast'); return el && !el.hidden && el.innerText.length > 10; });
    expect(/cannot be deleted|still link/i.test(await text(p, '#toast')), 'toast: ' + await text(p, '#toast')); await closeLayers(p); expect(await p.$('#apt'), 'the asset went');
  });

  await step('imports a small CSV through all four steps, then undoes it', async () => {
    await nav(p, 'import'); await p.waitForFunction(() => !document.querySelector('main').innerText.includes('Reading the imports')); await p.setInputFiles('#file', { name: 'pump_register.csv', mimeType: 'text/csv', buffer: Buffer.from(CSV) });
    await p.waitForSelector('#impent'); expect((await p.inputValue('#impent')) === 'asset', 'not read as assets');
    await p.click('[data-act=impstep][data-s="3"]'); await p.waitForSelector('table.imp'); const s3 = await text(p, 'main');
    expect(s3.includes('1 name not on file') && s3.includes('Hydroflow Services') && s3.includes('2 new') && s3.includes('will be added'), 'step 3 text: ' + s3);
    await p.screenshot({ path: path.join(OUT, 'import-step3.png'), fullPage: true });
    await fresh(p); await p.click('[data-act=impcommit]'); await toastHas(p, '2 added, 0 updated'); expect((await text(p, 'main')).includes('Saved from pump_register.csv'), 'step 4');
    await nav(p, 'assets'); expect((await text(p, 'main')).includes('Booster pump 7'), 'imported asset not listed');
    await nav(p, 'import'); await p.waitForSelector('[data-act=imp-undo]'); await fresh(p); await p.click('[data-act=imp-undo]'); await toastHas(p, 'Import undone.');
    await nav(p, 'assets'); expect(!(await text(p, 'main')).includes('Booster pump 7'), 'import not undone'); await nav(p, 'vendors'); expect(!(await text(p, 'main')).includes('Hydroflow Services'), 'vendor stub not removed');
  });

  await step('imports an Excel workbook sheet by sheet: names settled once, month-first dates, a thousand rows with progress, finished jobs as history', async () => {
    execSync('uv run --python 3.12 python ../e2e/make_workbook.py ../e2e/out/estate.xlsx', { cwd: path.join(ROOT, 'backend'), stdio: 'pipe' });
    await nav(p, 'import'); if (await p.$('[data-act=impreset]')) await p.click('[data-act=impreset]'); await p.waitForFunction(() => document.querySelector('#file') && !document.querySelector('main').innerText.includes('Reading the imports')); await p.setInputFiles('#file', path.join(OUT, 'estate.xlsx')); await p.waitForSelector('[data-act=imp-sheet]');
    const t = await text(p, 'main'); expect(/Vendors[\s\S]*Assets[\s\S]*Work_Orders/.test(t) && t.includes('Meter_Readings') && t.includes('Hoistra’s own import'), 'sheets: ' + t.replace(/\s+/g, ' ')); await p.screenshot({ path: path.join(OUT, 'import-workbook.png') });
    await p.click('[data-act=imp-sheet].pri'); await p.waitForSelector('#impent'); await p.click('[data-act=impstep][data-s="3"]'); await p.waitForSelector('table.imp'); await fresh(p); await p.click('[data-act=impcommit]'); await toastHas(p, '1 added');
    await p.click('[data-act=imp-sheet].pri'); await p.waitForSelector('#impent'); await p.click('[data-act=impstep][data-s="3"]'); await p.waitForSelector('[data-change=impdate]'); expect((await text(p, 'main')).includes('3 Apr') || (await text(p, 'main')).includes('03 Apr'), 'date not explained: ' + await text(p, 'main'));
    await p.selectOption('[data-change=impdate]', '1'); await p.waitForFunction(() => /04 Mar|4 Mar/.test(document.querySelector('main').innerText)); await p.selectOption('.mrow:has-text("BG-X") [data-change=impfix]', 'pick'); await selectByText(p, '.mrow:has-text("BG-X") select[data-change=imppick]', 'Bishopsgate Tower'); await p.waitForFunction(() => /chosen for/.test(document.querySelector('table.imp').innerText));
    await fresh(p); await p.click('[data-act=impcommit]'); await toastHas(p, '2 added'); await p.click('[data-act=imp-sheet].pri'); await p.waitForSelector('#impent'); await p.click('[data-act=impstep][data-s="3"]'); await p.waitForSelector('table.imp');
    expect((await p.$$('table.imp tbody tr')).length === 25 && (await text(p, 'main')).includes('1,000'), 'a long file is not shown a page at a time'); await p.click('[data-act=imp-page][data-v=next]'); expect((await text(p, '.gfoot')).includes('26–50'), 'page 2'); await fresh(p); await p.click('[data-act=impcommit]'); await toastHas(p, '1,000 added', 60000); await p.screenshot({ path: path.join(OUT, 'import-done.png') });
    await nav(p, 'work-orders'); await p.fill('#q-work-orders', 'LG-777'); await p.click('.ltab:has-text("Completed")'); await p.waitForFunction(() => /Legacy job 777/.test(document.querySelector('main').innerText)); expect(!/Awaiting approval\s*[1-9]/.test(await text(p, '.ltabs')), 'finished jobs are waiting for approval'); await p.click('.ltab:has-text("Active")'); await p.fill('#q-work-orders', ''); await sleep(150);
    for (let i = 0; i < 3; i++) { await nav(p, 'import'); if (await p.$('[data-act=imp-book]')) await p.click('[data-act=imp-book]'); if (await p.$('[data-act=impreset]')) await p.click('[data-act=impreset]'); await p.waitForSelector('[data-act=imp-undo]'); await fresh(p); await p.click('[data-act=imp-undo]'); await toastHas(p, 'Import undone.', 60000); await p.waitForFunction(() => !document.querySelector('main').innerText.includes('Reading the imports')); }
    await nav(p, 'vendors'); expect(!(await text(p, 'main')).includes('Workbook Lifts'), 'the workbook was not undone');
  });

  await step('Ask Hoistra creates a work order from a sentence', async () => {
    await nav(p, 'home'); await p.click('.tb .askb'); await p.waitForSelector('#oq'); await p.fill('#oq', 'Create a work order for AHU-3: replace the fan belt, due Friday'); await p.keyboard.press('Enter');
    await p.waitForSelector('.msg.draft'); expect((await p.inputValue('.msg.draft [data-k=title]')) === 'Replace the fan belt', 'title'); const due = await p.inputValue('.msg.draft [data-k=due]'); expect(new Date(due + 'T00:00:00Z').getUTCDay() === 5, 'due ' + due);
    await fresh(p); await p.click('.msg.draft [data-act=draft-ok]'); await toastHas(p, 'Done by Ask Hoistra.'); await p.waitForSelector('.msg.did');
    await p.click('.dock [data-act=orch-toggle][aria-label="Close Ask Hoistra"]'); await nav(p, 'work-orders'); expect((await text(p, 'tr:has-text("Replace the fan belt")')).includes('Awaiting approval'), 'new work order not awaiting approval');
  });

  await step('Ask Hoistra finds a certificate by its everyday name, and asks which when several match', async () => {
    await nav(p, 'home'); if (!(await p.$('.dock'))) await p.click('.tb .askb'); await p.waitForSelector('#oq'); await p.fill('#oq', 'Renew the gas safety certificate'); await p.keyboard.press('Enter'); await p.waitForSelector('.msg.draft'); expect(/Gas Safety Certificate/.test(await text(p, '.msg.draft')), 'gas certificate not found: ' + await text(p, '.msg.draft')); await p.click('.msg.draft [data-act=draft-no]');
    await p.fill('#oq', 'Renew CHAS'); await p.keyboard.press('Enter'); await p.waitForFunction(() => /certificates match. Which one/.test(document.querySelector('.dock').innerText)); expect((await p.$$('.dock .msg [data-act=cert-record]')).length >= 2, 'no choices offered');
    await p.fill('#oq', 'Create a critical work order for AHU-3: smoke from the motor'); await p.keyboard.press('Enter'); await p.waitForSelector('.msg.draft'); expect((await p.inputValue('.msg.draft [data-k=priority]')) === 'Critical', 'priority ' + await p.inputValue('.msg.draft [data-k=priority]')); await p.click('.msg.draft [data-act=draft-no]'); await p.click('.dock [data-act=orch-toggle][aria-label="Close Ask Hoistra"]');
  });

  await step('Ask Hoistra approves a ticket (raised through the Tickets form)', async () => {
    await nav(p, 'tickets'); await p.click('.filters [data-act=add][data-e=request]'); await p.waitForSelector('.modal'); expect((await text(p, '.modal h2')) === 'Add ticket', 'form title');
    await p.fill('#f_title', 'Lift L2 door slow to close'); await selectByText(p, '#f_building', 'Bishopsgate Tower'); await selectByText(p, '#f_asset', 'Lift L2'); await fresh(p); await p.click('.modal .mf .btn.pri');
    const t = await toastHas(p, ' added.'); st.req = t.match(/REQ-[0-9A-F]{6}/)[0]; await closeLayers(p); expect((await text(p, `tr:has-text("Lift L2 door slow to close")`)).includes('Open'), 'new ticket not Open');
    await p.click('.tb .askb'); await p.waitForSelector('#oq'); await p.fill('#oq', 'Approve ' + st.req); await p.keyboard.press('Enter'); await p.waitForSelector('.modal[data-form=approve]');
    await selectByText(p, '#m_vendor', 'Northline Lifts'); await fresh(p); await p.click('.modal .mf .btn.pri'); const t2 = await toastHas(p, st.req + ' approved.'); expect(t2.includes('assigned to Northline Lifts'), t2);
    await closeLayers(p); if (await p.$('.dock')) await p.click('.tb .askb');
  });

  /* ---------- Stage 3 ---------- */
  await step('Add building is Hoistra’s form: the use mix must reach 100, the code can be typed, documents are filed with their type and note', async () => {
    await nav(p, 'buildings'); await p.click('.filters [data-act=add][data-e=building]'); await p.waitForSelector('.modal[data-form=bld-add]');
    await p.fill('#m_name', 'Canary Wharf Annex'); await p.selectOption('#m_country_code', 'UK'); expect((await text(p, '#h_country_code')).includes('CIBSE TM46'), 'no benchmark hint for the country');
    await p.fill('#m_state', 'London'); await p.dispatchEvent('#m_state', 'change'); await p.fill('#m_city', 'London'); await p.fill('#m_floors', '12'); await p.fill('#m_gfa_sqm', '9000');
    await p.selectOption('#m_metering_granularity', 'sub-metered'); expect((await text(p, '#h_metering_granularity')).includes('per circuit'), 'no hint for the metering');
    await p.selectOption('#m_use_type', 'Commercial'); await p.waitForFunction(() => (document.querySelector('.srow.mix input[data-k=use]') || {}).value === 'office'); expect((await text(p, '.mixtot')) === '100% of 100', 'total ' + await text(p, '.mixtot'));
    await p.click('[data-act=mix-add]'); await p.waitForFunction(() => document.querySelectorAll('.srow.mix').length === 2); await p.fill('.srow.mix >> nth=1 >> input[data-k=use]', 'retail'); await p.fill('.srow.mix >> nth=1 >> input[data-k=pct]', '40');
    await p.dispatchEvent('.srow.mix >> nth=1 >> input[data-k=pct]', 'change'); expect((await text(p, '.mixtot')) === '140% of 100', 'running total ' + await text(p, '.mixtot'));
    await p.click('.modal .mf .btn.pri'); await p.waitForSelector('#e_use_mix'); expect((await text(p, '#e_use_mix')).includes('add up to 100'), 'a mix over 100 was not refused');
    expect(await p.evaluate(() => document.activeElement && document.activeElement.id === 'm_use_mix'), 'the error did not lead to the use mix');
    await p.fill('.srow.mix >> nth=0 >> input[data-k=pct]', '60'); await p.dispatchEvent('.srow.mix >> nth=0 >> input[data-k=pct]', 'change'); expect((await text(p, '.mixtot')) === '100% of 100', 'total ' + await text(p, '.mixtot')); expect(!(await p.$('#e_use_mix')), 'the mix is right but its error stayed');
    await p.waitForFunction(() => /^B-\d+$/.test((document.querySelector('#m_building_code') || {}).value || '')); expect((await text(p, '#h_building_code')).includes('next code Hoistra gives'), 'the code is not explained');
    await p.fill('#m_building_code', 'cwa-01'); await p.dispatchEvent('#m_building_code', 'change'); expect((await text(p, '#h_building_code')).includes('Your own code'), 'a typed code is not kept as the person’s own'); st.bcode = 'CWA-01';
    expect(await p.isVisible('#f_site_id') && (await text(p, '#h_site_id')).includes('No site is on record'), 'no site picker');
    await p.setInputFiles('.modal input[name=docpick]', [{ name: 'Head_lease_contract.pdf', mimeType: 'application/pdf', buffer: PDF }, { name: 'Level_1_drawing.png', mimeType: 'image/png', buffer: PNG }]);
    await p.waitForFunction(() => document.querySelectorAll('.modal .prow[data-drow]').length === 2);
    expect((await p.inputValue('.modal .prow[data-drow] >> nth=0 >> select[data-k=kind]')) === 'contract' && (await p.inputValue('.modal .prow[data-drow] >> nth=1 >> select[data-k=kind]')) === 'drawing', 'the type is not suggested from the file name');
    await p.fill('.modal .prow[data-drow] >> nth=0 >> input[data-k=note]', 'Break clause on page 12'); expect((await p.inputValue('#m_name')) === 'Canary Wharf Annex' && (await p.inputValue('#m_building_code')) === 'cwa-01', 'picking files lost what was typed');
    await p.screenshot({ path: path.join(OUT, 'add-building.png') });
    await fresh(p); await p.click('.modal .mf .btn.pri'); const t = await toastHas(p, 'Building added as'); expect(t.includes(st.bcode) && t.includes('2 documents filed'), 'toast: ' + t); await p.waitForSelector('.dw');
    expect((await text(p, '.dw h2')) === 'Canary Wharf Annex', 'building not opened'); await p.waitForFunction(() => /Break clause on page 12/.test((document.querySelector('details[data-sec=bdocs]') || {}).innerText || ''));
    const docs = await text(p, 'details[data-sec=bdocs]'); expect(docs.includes('Contract') && docs.includes('Drawing / plan') && docs.includes('Level_1_drawing.png'), 'documents not listed under their types: ' + docs.slice(0, 200));
    const form = 'form[data-form=building-doc]'; await p.selectOption(form + ' select[name=kind]', 'om_manual'); await p.fill(form + ' input[name=note]', 'Plant room procedures'); await p.setInputFiles(form + ' input[name=file]', { name: 'OM_manual.pdf', mimeType: 'application/pdf', buffer: PDF });
    await fresh(p); await p.click(form + ' button'); await toastHas(p, 'filed on Canary Wharf Annex'); await p.waitForFunction(() => /Plant room procedures/.test((document.querySelector('details[data-sec=bdocs]') || {}).innerText || ''));
    expect((await text(p, 'details[data-sec=bdocs] h3')).includes('3'), 'the count did not follow'); await p.screenshot({ path: path.join(OUT, 'building-documents.png') }); await closeLayers(p);
  });

  await step('who is in: people are marked present or absent today, and the mark stays', async () => {
    await nav(p, 'home'); await p.waitForSelector('.roll [data-act=here]'); const row = '.roll .li:has-text("Lee Morgan")';
    await p.click(row + ' button:has-text("Present")'); await p.waitForFunction(() => /1 present/i.test((document.querySelector('.roll h3') || {}).innerText || '')); expect((await p.getAttribute(row + ' button:has-text("Present")', 'aria-pressed')) === 'true', 'not pressed');
    await p.reload(); await p.waitForSelector('.roll'); expect(/1 present/i.test(await text(p, '.roll h3')), 'the mark was lost'); await p.screenshot({ path: path.join(OUT, 'who-is-in.png') });
  });

  await step('Edit building is the same form: filled from the record, area in square metres, gaps may stay, only changes are saved', async () => {
    await nav(p, 'buildings'); await openRow(p, 'Aire Mill Court'); await p.waitForFunction(() => /Not filled in:.*use mix/.test((document.querySelector('.dw') || {}).innerText || '')); expect((await text(p, '.dw')).includes('Floor area (m²)') && !(await text(p, '.dw')).includes('sq ft'), 'area is not in square metres');
    await p.click('.dw [data-act=edit]'); await p.waitForSelector('.modal[data-form=bld-add]'); await p.waitForFunction(() => document.querySelectorAll('#m_use_type option').length > 2);
    expect((await p.inputValue('#m_name')) === 'Aire Mill Court' && (await p.inputValue('#m_building_code')) === 'AMC-02' && (await p.inputValue('#m_gfa_sqm')) === '5992.2' && (await p.inputValue('#m_use_type')) === 'Commercial', 'not filled from the record: ' + await p.inputValue('#m_gfa_sqm'));
    expect(!(await p.$('.modal input[name=docpick]')), 'documents are asked for again'); await p.fill('#m_gfa_sqm', '6000'); await p.fill('#m_city', 'Leeds'); await p.screenshot({ path: path.join(OUT, 'edit-building.png') });
    await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, 'Aire Mill Court saved.'); await p.waitForFunction(() => /6,000/.test(document.querySelector('.dw').innerText) && /Leeds/.test(document.querySelector('.dw').innerText));
    await p.click('.dw [data-act=edit]'); await p.waitForSelector('#m_floors'); await p.fill('#m_floors', ''); await p.click('.modal .mf .btn.pri'); await p.waitForSelector('#e_floors'); expect(!(await p.$('#e_use_mix')), 'a gap that was already there blocks the save'); await p.fill('#m_floors', '8');
    await p.fill('.srow.mix input[data-k=use]', 'office'); await p.fill('.srow.mix input[data-k=pct]', '100'); await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, 'Aire Mill Court saved.'); await p.waitForFunction(() => /office 100%/.test(document.querySelector('.dw').innerText)); await closeLayers(p);
  });

  await step('Add asset takes documents, each with a note, and saves them with the asset', async () => {
    await nav(p, 'assets'); await p.click('.filters [data-act=add][data-e=asset]'); await p.waitForSelector('.modal[data-form=save][data-e=asset]'); await p.fill('#f_name', 'Chilled water pump P4'); await selectByText(p, '#f_building', 'Bishopsgate Tower'); await p.fill('#f_tag', 'CHW-P4');
    await p.click('details[data-grp=Documents] summary'); await p.setInputFiles('.modal input[name=attpick]', [{ name: 'Grundfos_manual.pdf', mimeType: 'application/pdf', buffer: PDF }, { name: 'nameplate.png', mimeType: 'image/png', buffer: PNG }]);
    await p.waitForFunction(() => document.querySelectorAll('.modal .prow[data-row]').length === 2); expect(await p.$('details[data-grp=Documents][open]'), 'the Documents group closed');
    expect((await p.inputValue('.modal .prow >> nth=0 >> select[data-k=kind]')) === 'Manual' && (await p.inputValue('.modal .prow >> nth=1 >> select[data-k=kind]')) === 'Photo', 'the kind is not suggested from the file');
    await p.fill('.modal .prow >> nth=0 >> input[data-k=description]', 'Seal kit part number is on page 9'); expect((await p.inputValue('#f_name')) === 'Chilled water pump P4' && (await p.inputValue('#f_tag')) === 'CHW-P4', 'picking files lost what was typed');
    await p.screenshot({ path: path.join(OUT, 'add-asset-documents.png') });
    await fresh(p); await p.click('.modal .mf .btn.pri'); const t = await toastHas(p, 'added.'); expect(t.includes('2 files attached'), 'toast: ' + t); await p.waitForSelector('#apt');
    const docs = await text(p, 'details[data-sec=a-docs]'); expect(docs.includes('Manual') && docs.includes('Seal kit part number is on page 9') && docs.includes('nameplate.png'), 'the documents and the note are not on the asset: ' + docs.slice(0, 200));
    expect(!/Photo\s+Photo/.test(docs), 'a document with no note repeats its kind');
  });

  await step('scope bar: Country → Portfolio → Building narrows every page and travels as headers', async () => {
    const got = []; const cap = r => { if (r.url().includes('/api/bootstrap')) got.push(r.headers()['x-scope-country'] || ''); }; p.on('request', cap);
    await nav(p, 'buildings'); expect(await p.isVisible('#sc_country') && await p.isVisible('#sc_portfolio') && await p.isVisible('#bld'), 'scope bar missing');
    await p.selectOption('#sc_country', 'UK'); await p.waitForFunction(() => document.querySelectorAll('tr[data-act=open]').length === 1);
    expect((await text(p, 'main')).includes('Canary Wharf Annex') && !(await text(p, 'main')).includes('Bishopsgate Tower'), 'not narrowed to UK'); expect(got.includes('UK'), 'no X-Scope-Country header');
    const bopts = await p.$$eval('#bld option', x => x.map(y => y.textContent)); expect(bopts.join('|') === 'All buildings|Canary Wharf Annex', 'building menu ' + bopts.join('|'));
    expect((await p.$$eval('#sc_portfolio option', x => x.map(y => y.textContent))).length === 1, 'portfolio list should be empty here');
    await p.reload(); await p.waitForSelector('#sc_country'); expect((await p.inputValue('#sc_country')) === 'UK', 'scope not kept across a reload');
    await p.selectOption('#sc_country', ''); await p.waitForFunction(() => document.querySelectorAll('tr[data-act=open]').length === 3); p.off('request', cap);
  });

  await step('place pickers: new floor and space from the asset form; a work order sends its floor and space', async () => {
    await nav(p, 'assets'); await p.click('.filters [data-act=add][data-e=asset]'); await p.waitForSelector('.modal'); await p.fill('#f_name', 'Fire damper FD-2A'); await p.fill('#f_tag', 'FD-2A'); await selectByText(p, '#f_building', 'Bishopsgate Tower');
    await p.waitForSelector('[data-act=place-open][data-v=floor]'); await p.click('[data-act=place-open][data-v=floor]'); await p.fill('#np_name', 'Level 2'); await p.fill('#np_level', '2'); await fresh(p); await p.click('[data-act=place-save][data-v=floor]'); await toastHas(p, 'Floor “Level 2” added');
    expect((await p.$eval('#f_floor', s => s.options[s.selectedIndex].text)) === 'Level 2', 'new floor not selected'); expect((await p.inputValue('#f_name')) === 'Fire damper FD-2A', 'name lost');
    await p.click('[data-act=place-open][data-v=space]'); await p.fill('#np_name', 'Riser cupboard 2A'); await p.fill('#np_type', 'Riser'); await fresh(p); await p.click('[data-act=place-save][data-v=space]'); await toastHas(p, 'Space “Riser cupboard 2A” added');
    expect((await p.$eval('#f_space', s => s.options[s.selectedIndex].text)).startsWith('Riser cupboard 2A'), 'new space not selected');
    await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, ' added.'); await p.waitForSelector('#apt'); expect((await text(p, 'details[data-sec=a-details]')).includes('Riser cupboard 2A'), 'space not on the asset');
    await nav(p, 'work-orders'); await p.click('.filters [data-act=add][data-e=wo]'); await p.waitForSelector('.modal'); await p.fill('#f_title', 'Inspect fire damper FD-2A'); await selectByText(p, '#f_building', 'Bishopsgate Tower');
    await selectByText(p, '#f_floor', 'Level 2'); await selectByText(p, '#f_space', 'Riser cupboard 2A'); await selectByText(p, '#f_vendor', 'Sentinel Fire'); await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, ' added.');
    await p.waitForSelector('.dw'); expect((await text(p, '.dw .where')).includes('Level 2 › Riser cupboard 2A'), 'where: ' + await text(p, '.dw')); st.woPlace = (await text(p, '.dw .meta .id')).trim(); await closeLayers(p);
  });

  await step('SOP library: start from a template, edit the steps, save; it can be edited again', async () => {
    await nav(p, 'work-orders'); await p.click('.subtab:has-text("SOPs")'); await p.waitForSelector('[data-act=sop-new]'); await p.click('[data-act=sop-new]'); await p.waitForSelector('#m_tpl');
    await p.selectOption('#m_tpl', { label: 'HVAC service · 5 steps' }); await p.waitForFunction(() => document.querySelectorAll('.srow[data-row]').length === 5); expect(!(await text(p, '.tb h1')).includes('…'), '');
    await p.fill('#m_name', 'AHU filter change'); await p.click('.srow[data-row="4"] [data-act=step-x]'); await p.click('[data-act=step-add]'); await p.fill('.srow[data-row="4"] input[data-k=text]', 'Record the pressure drop'); await p.fill('.srow[data-row="4"] input[data-k=hours]', '0.5');
    await p.screenshot({ path: path.join(OUT, 'sop-form.png') });
    await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, 'SOP “AHU filter change” added.'); await p.waitForSelector('tr:has-text("AHU filter change")');
    expect((await text(p, 'tr:has-text("AHU filter change")')).includes('Record the pressure drop') || (await text(p, 'tr:has-text("AHU filter change")')).includes('and 1 more'), 'steps not listed');
    await p.click('tr:has-text("AHU filter change") [data-act=sop-edit]'); await p.waitForSelector('#m_name'); await p.fill('#m_description', 'Quarterly filter swap on AHUs'); await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, 'saved.');
    expect((await text(p, 'tr:has-text("AHU filter change")')).includes('Quarterly filter swap on AHUs'), 'edit not saved'); await p.screenshot({ path: path.join(OUT, 'sop-library.png') });
  });

  await step('SOP: added to a work order, set on a PPM, chosen in the Add work order form; in use it cannot be deleted', async () => {
    await nav(p, 'work-orders'); await openRow(p, 'Top up CH-1 compressor oil'); const before = await p.$eval('.dw', x => (Array.from(x.querySelectorAll('section h3')).find(h => h.textContent.startsWith('SOPs')) || {}).textContent || '');
    await p.waitForSelector('.dw form[data-form=sop-apply] select'); await selectByText(p, '.dw form[data-form=sop-apply] select', 'AHU filter change'); await fresh(p); await p.click('.dw form[data-form=sop-apply] button'); await toastHas(p, 'SOP “AHU filter change” added to');
    const after = await p.$eval('.dw', x => (Array.from(x.querySelectorAll('section h3')).find(h => h.textContent.startsWith('SOPs')) || {}).textContent || ''); expect(after !== before && /of 5/.test(after), 'tasks ' + before + ' → ' + after);
    expect((await text(p, '.dw .sopbox')).includes('AHU filter change'), 'SOP not shown on the work order'); expect(!(await p.$('.dw form[data-form=task-add]')), 'loose tasks can still be added');
    await p.click('.dw [data-act=sop-new]'); await p.waitForSelector('.modal[data-form=sop] #m_name'); expect((await text(p, '.modal .mh')).includes('put on WO-'), 'the form does not say it goes on the work order'); await p.fill('#m_name', 'Compressor oil top-up'); await p.fill('.modal .srow >> nth=0 >> input[data-k=text]', 'Isolate the compressor');
    await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, 'added to the library and put on WO-'); await p.waitForFunction(() => /Compressor oil top-up/.test((document.querySelector('.dw .sopbox') || {}).innerText || '')); expect((await text(p, '.dw')).includes('Isolate the compressor'), 'the new SOP’s step is not on the work order');
    await p.screenshot({ path: path.join(OUT, 'work-order-sop.png') }); await closeLayers(p);
    await nav(p, 'ppm'); expect(!(await p.$('.subtab')), 'the PPM page still has an SOPs tab'); await openRow(p, 'AHU-3 quarterly service'); await p.waitForSelector('.dw form[data-form=ppm-sop] select'); await selectByText(p, '.dw form[data-form=ppm-sop] select', 'AHU filter change');
    await fresh(p); await p.click('.dw form[data-form=ppm-sop] button'); await toastHas(p, 'set on PPM-'); await closeLayers(p);
    await nav(p, 'work-orders'); await p.click('.filters [data-act=add][data-e=wo]'); await p.waitForSelector('#m_sop'); await p.fill('#f_title', 'Swap AHU-3 filters'); await selectByText(p, '#f_building', 'Bishopsgate Tower'); await selectByText(p, '#f_asset', 'AHU-3 Air');
    await selectByText(p, '#m_sop', 'AHU filter change'); await fresh(p); await p.click('.modal .mf .btn.pri'); const t = await toastHas(p, 'It follows the SOP'); await p.waitForSelector('.dw'); await ready(p);
    const tasks = await p.$eval('.dw', x => (Array.from(x.querySelectorAll('section h3')).find(h => h.textContent.startsWith('SOPs')) || {}).textContent || ''); expect(/0 of 5/.test(tasks), 'tasks ' + tasks + ' / ' + t); await closeLayers(p);
    await nav(p, 'work-orders'); await p.click('.subtab:has-text("SOPs")'); await p.waitForSelector('tr:has-text("AHU filter change") [data-act=sop-del]'); allowNet(409); await fresh(p); await p.click('tr:has-text("AHU filter change") [data-act=sop-del]');
    await p.waitForFunction(() => { const el = document.getElementById('toast'); return el && !el.hidden && el.innerText.length > 10; }); expect(!(await text(p, '#toast')).includes('deleted'), 'an SOP in use was deleted: ' + await text(p, '#toast'));
  });

  await step('a vendor opens one job from a link with no sign-in, writes its SOP first and ticks a step', async () => {
    await nav(p, 'work-orders'); await openRow(p, 'Top up CH-1 compressor oil'); await p.waitForSelector('.dw [data-act=wo-vlink]'); await p.click('.dw [data-act=wo-vlink]'); await p.waitForSelector('#m_link');
    const url = await p.inputValue('#m_link'); await p.screenshot({ path: path.join(OUT, 'vendor-link.png') }); await closeLayers(p);
    const ctx = await p.context().browser().newContext({ viewport: { width: 400, height: 860 } }); const v = await ctx.newPage(); watch(v, 'vendor');
    await v.goto(url); await v.waitForSelector('#write'); expect((await text(v, 'h1')) === 'Top up CH-1 compressor oil' && (await text(v, '#job')).includes('Bishopsgate Tower'), 'not the job');
    await v.click('#write'); await v.fill('#nm', 'Oil top-up (Coolflow)'); await v.fill('#s0', 'Check the sight glass'); await v.click('#more'); await v.fill('#s1', 'Log the litres added'); await v.click('#new .btn.pri'); await v.waitForSelector('text=Log the litres added');
    await v.click('label:has-text("Check the sight glass")'); await v.waitForSelector('label.done:has-text("Check the sight glass")'); expect(await v.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'too wide for a phone'); await v.screenshot({ path: path.join(OUT, 'vendor-job.png'), fullPage: true });
    allowNet(403); await v.goto(url.slice(0, -2) + 'zz'); await v.reload(); await v.waitForSelector('text=This link is closed'); await ctx.close();
    await p.reload(); await p.waitForSelector('.sb .nav'); await nav(p, 'work-orders'); await openRow(p, 'Top up CH-1 compressor oil'); await p.waitForFunction(() => /Check the sight glass/.test((document.querySelector('.dw') || {}).innerText || '')); await closeLayers(p);
  });

  await step('import: rows the server held back are listed; each opens the right form with the errors marked; a saved row drops off', async () => {
    await nav(p, 'import'); await p.waitForFunction(() => !document.querySelector('main').innerText.includes('Reading the imports')); await p.setInputFiles('#file', { name: 'two_assets.csv', mimeType: 'text/csv', buffer: Buffer.from('Asset Tag,Description,Building\nPMP-8,Booster pump 8,\nFCU-13,Fan coil unit 13,Bishopsgate Tower\n') });
    await p.waitForSelector('#impent'); await p.click('[data-act=impstep][data-s="3"]'); await p.waitForSelector('table.imp'); await fresh(p); await p.click('[data-act=impcommit]'); await toastHas(p, '1 added, 0 updated, 1 to finish');
    expect((await text(p, '.lgrp.held')).includes('1 row to finish'), 'held rows: ' + await text(p, 'main'));
    /* the form of the first held row opens by itself */ await p.waitForSelector('.modal'); expect((await p.inputValue('#f_name')) === 'Booster pump 8' && (await p.inputValue('#f_tag')) === 'PMP-8', 'form not filled'); expect(await p.$('.modal .fl.bad #f_building, .modal .bad select#f_building'), 'building not marked');
    await p.screenshot({ path: path.join(OUT, 'import-held.png') });
    await selectByText(p, '#f_building', 'Bishopsgate Tower'); await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, '0 rows left to finish'); await closeLayers(p); await nav(p, 'import'); await p.click('[data-act=impreset]').catch(() => {});
  });

  await step('purchase order: reject with a reason; the order form offers only Draft or Awaiting approval', async () => {
    await nav(p, 'parts'); await p.click('.subtab:has-text("Purchase orders")'); await openRow(p, 'Door edge light curtain'); await p.click('.dw [data-act=po-reject]'); await p.waitForSelector('#m_why'); await p.fill('#m_why', 'Ordered from the lift contractor instead');
    await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, ' rejected.'); expect((await text(p, '.dw .meta')).includes('Rejected'), 'not rejected'); await closeLayers(p);
    await p.click('.filters [data-act=add][data-e=po]'); await p.waitForSelector('.modal'); if (!(await p.isVisible('#f_status'))) await openGroup(p, 'More'); const opts = await p.$$eval('#f_status option', x => x.map(y => y.textContent)); expect(opts.join('|') === 'Not set|Draft|Awaiting approval', 'status options ' + opts.join('|')); await closeLayers(p);
  });

  /* ---------- Stage 4 ---------- */
  await step('Home: KPI tiles, an 8-week chart and Who’s in, with honest empty states', async () => {
    await nav(p, 'home'); await p.waitForSelector('.hstrip .stats'); const tiles = await p.$$eval('.hstrip .stat', x => x.map(y => y.innerText.replace(/\s+/g, ' '))); expect(tiles.length >= 10 && tiles.some(t => /Awaiting approval/.test(t)), 'tiles: ' + tiles.join(' | '));
    expect(!tiles.some(t => /undefined|NaN|null/.test(t)), 'bad tile'); expect(await p.$('.wchart svg rect'), 'no chart'); expect((await p.$$eval('.wchart svg rect', x => x.length)) === 16, '8 weeks × 2 bars');
    const w = await text(p, '.whos'); expect(/technicians/i.test(w) && /No shift data in Hoistra for today|On shift now|Later today|Finished/.test(w), 'who’s in: ' + w.replace(/\s+/g, ' ')); await p.screenshot({ path: path.join(OUT, 'home-analytics.png'), fullPage: true });
  });

  await step('people profile: trade, availability, a private document with a lock, a photo', async () => {
    await nav(p, 'people'); await openRow(p, 'Lee Morgan'); await p.waitForSelector('#ppt'); expect(/^#people\/[0-9a-f-]{36}$/.test(await p.evaluate(() => location.hash)), 'address ' + await p.evaluate(() => location.hash));
    await p.fill('form[data-form=person-trade] input[name=trade]', 'HVAC'); await p.fill('form[data-form=person-trade] input[name=base]', 'Bishopsgate Tower'); await fresh(p); await p.click('form[data-form=person-trade] button'); await toastHas(p, 'Trade saved');
    await p.waitForSelector('[data-act=person-avail][data-v=Busy]'); await fresh(p); await p.click('[data-act=person-avail][data-v=Busy]'); await toastHas(p, 'is now busy'); expect((await text(p, 'details[data-sec=p-tech]')).includes('Busy'), 'availability not shown');
    const f = 'form[data-form=person-doc]'; await p.selectOption(f + ' select[name=kind]', 'passport'); await fresh(p); await p.click(f + ' button'); await toastHas(p, 'needs its file');
    await p.fill(f + ' input[name=expires]', '2031-05-01'); await p.setInputFiles(f + ' input[name=file]', { name: 'passport_scan.pdf', mimeType: 'application/pdf', buffer: PDF }); await fresh(p); await p.click(f + ' button'); await toastHas(p, 'visible only to the person and administrators');
    await p.selectOption(f + ' select[name=kind]', 'qualification'); await p.fill(f + ' input[name=name]', 'F-Gas category 1'); await p.fill(f + ' input[name=issuedBy]', 'City & Guilds'); await fresh(p); await p.click(f + ' button'); await toastHas(p, 'Qualification added');
    const docs = await text(p, 'details[data-sec=p-docs]'); expect(docs.includes('Passport') && docs.includes('Only you and administrators can see this') && docs.includes('F-Gas category 1'), 'docs: ' + docs.replace(/\s+/g, ' ')); expect(await p.$('details[data-sec=p-docs] .lock'), 'no lock on the private document');
    await fresh(p); await p.click('details[data-sec=p-docs] .li:has-text("F-Gas") [data-act=person-doc-del]'); await toastHas(p, 'Document removed.'); expect(!(await text(p, 'details[data-sec=p-docs]')).includes('F-Gas'), 'not removed');
    await fresh(p); await p.setInputFiles('input[data-change=person-photo]', { name: 'lee.png', mimeType: 'image/png', buffer: PNG }); await toastHas(p, 'Photo updated.'); await p.waitForSelector('.ppage .photo img[src^="blob:"]');
    await p.screenshot({ path: path.join(OUT, 'person-profile.png'), fullPage: true });
  });

  await step('roles: set up a job for the technician (admin assigns and approves)', async () => {
    await nav(p, 'work-orders'); await p.click('.filters [data-act=add][data-e=wo]'); await p.waitForSelector('.modal'); await p.fill('#f_title', 'Lee: check riser 2A damper'); await selectByText(p, '#f_building', 'Bishopsgate Tower'); await selectByText(p, '#f_vendor', 'Sentinel Fire'); await selectByText(p, '#f_assignee', 'Lee Morgan');
    await fresh(p); await p.click('.modal .mf .btn.pri'); await toastHas(p, ' added.'); await p.waitForSelector('.dw [data-act=wo-approve]'); await fresh(p); await p.click('.dw [data-act=wo-approve]'); await toastHas(p, ' approved.'); await closeLayers(p);
  });

  await step('the building select narrows the lists', async () => {
    await nav(p, 'assets'); const all = await p.$$eval('tr[data-act=open]', x => x.length);
    await selectByText(p, '#bld', 'Aire Mill Court'); await p.waitForFunction(() => document.querySelector('.gfoot') && document.querySelector('.gfoot').innerText.includes('in Aire Mill Court'));
    const names = await p.$$eval('tr[data-act=open] td.nm .t', x => x.map(y => y.textContent)); expect(names.length === 1 && names[0] === 'BLR-1 Gas boiler', 'assets: ' + names.join(', '));
    await selectByText(p, '#bld', 'All buildings'); await p.waitForFunction(() => !document.querySelector('.gfoot').innerText.includes(' in ')); expect((await p.$$eval('tr[data-act=open]', x => x.length)) === all, 'all buildings not back');
  });

  /* The example data is small, so the server's answer is filled out on the way in: many rows, several companies. Nothing is saved by these steps. */
  const swell = async (pg, more) => pg.route('**/api/bootstrap', async rt => { const res = await rt.fetch(); const x = await res.json(); more(x); await rt.fulfill({ response: res, json: x }); });
  const uid = (n, k) => `00000000-0000-4000-${k}000-${String(n).padStart(12, '0')}`;
  await step('a long list: 25 rows a page, filters with counts, most urgent first, and the page number is kept', async () => {
    const pg2 = await ctx.newPage(); watch(pg2, 'long-list'); page = pg2;
    await swell(pg2, x => { const w = x.records.wos.find(y => y.building && y.status !== 'Completed' && y.status !== 'Rejected'); const d = k => { const t = new Date(x.today + 'T00:00:00Z'); t.setUTCDate(t.getUTCDate() + k); return t.toISOString().slice(0, 10); }; for (let i = 0; i < 130; i++) x.records.wos.push(Object.assign({}, w, { id: uid(i, 8), ref: 'WO-T' + i, title: 'Test job ' + i, due: d(i - 20), priority: i % 4 ? 'Medium' : 'Critical', status: 'Approved', cert: '', request: '', ppm: '', meter: '' })); });
    await pg2.goto(BASE + '/#work-orders'); await pg2.waitForSelector('.gfoot .pages'); const rowsN = () => pg2.$$eval('tr[data-act=open]', x => x.length);
    expect((await rowsN()) === 25, (await rowsN()) + ' rows on the first page'); expect(/^1–25 of 1\d\d work orders/.test((await text(pg2, '.gfoot')).trim()), 'footer ' + await text(pg2, '.gfoot')); expect((await text(pg2, 'tr.split')).startsWith('Overdue'), 'overdue work is not first');
    await pg2.click('.pages [data-v=next]'); await pg2.waitForFunction(() => /^26–50/.test(document.querySelector('.gfoot').innerText.trim())); await pg2.click('.pages [data-v=next]'); await pg2.waitForFunction(() => /^51–75/.test(document.querySelector('.gfoot').innerText.trim()));
    const opt = await pg2.$$eval('#by-priority option', x => x.map(y => y.textContent)); const crit = Number((opt.find(o => o.startsWith('Critical')) || '').replace(/\D/g, '')); expect(crit >= 33, 'priority choices ' + opt.join('|')); await pg2.selectOption('#by-priority', 'Critical'); await pg2.waitForFunction(() => /^1–25 of/.test(document.querySelector('.gfoot').innerText.trim())); expect((await text(pg2, '.gfoot')).includes('of ' + crit + ' '), 'the filter count does not match: ' + await text(pg2, '.gfoot'));
    await pg2.fill('#q-work-orders', 'test job 12'); await pg2.waitForFunction(() => document.querySelectorAll('tr[data-act=open]').length < 10); expect((await pg2.evaluate(() => document.activeElement.id)) === 'q-work-orders', 'typing lost the search box'); await pg2.click('[data-act=filter-clear]'); await pg2.waitForSelector('.pages');
    await pg2.selectOption('#rpp', '50'); await pg2.waitForFunction(() => document.querySelectorAll('tr[data-act=open]').length === 50); await pg2.screenshot({ path: path.join(OUT, 'long-list.png') });
    await pg2.evaluate(() => localStorage.removeItem('hoistra.cmms.rows')); await pg2.close();
  }); page = p;

  await step('a long picker is searched by typing and chosen with the keyboard', async () => {
    const pg2 = await ctx.newPage(); watch(pg2, 'picker'); await swell(pg2, x => { const a = x.records.vendors[0]; for (let i = 0; i < 60; i++) x.records.vendors.push(Object.assign({}, a, { id: uid(i, 9), ref: 'VND-T' + i, name: 'Test vendor ' + i, code: 'T' + i })); });
    await pg2.goto(BASE + '/#work-orders'); await pg2.waitForSelector('.filters [data-act=add][data-e=wo]'); await pg2.click('.filters [data-act=add][data-e=wo]'); await pg2.waitForSelector('#f_vendor[role=combobox]');
    await pg2.focus('#f_vendor'); await pg2.keyboard.type('vendor 37'); await pg2.waitForSelector('#lb_vendor li[data-id]'); expect((await pg2.$$('#lb_vendor li[data-id]')).length === 1, 'search did not narrow'); await pg2.keyboard.press('ArrowDown'); expect(await pg2.getAttribute('#f_vendor', 'aria-activedescendant'), 'no active option for a screen reader'); await pg2.keyboard.press('Enter');
    expect((await pg2.inputValue('#f_vendor')) === 'Test vendor 37' && (await pg2.$eval('.modal input[name=vendor]', x => x.value)) === uid(37, 9), 'not chosen'); await pg2.fill('#f_vendor', 'nobody'); await pg2.keyboard.press('Escape'); expect((await pg2.inputValue('#f_vendor')) === 'Test vendor 37' && await pg2.$('.modal'), 'Escape did not put the choice back'); await pg2.close();
  });

  await step('a super admin chooses the company after signing in, and can change it from the menu', async () => {
    const c2 = await browser.newContext({ viewport: { width: 1480, height: 920 } }); const pg2 = await c2.newPage(); watch(pg2, 'companies'); const sent = []; pg2.on('request', r => { if (r.url().includes('/api/bootstrap')) sent.push(r.headers()['x-acting-organization-id'] || ''); });
    await swell(pg2, x => { x.companies = [{ id: x.company.id, name: x.company.name, country: 'UK', buildings: 2 }, { id: uid(1, 8), name: 'Harbour Test Estates', country: 'UK', buildings: 12 }, { id: uid(2, 8), name: 'Empty Company', country: '', buildings: 0 }]; });
    await pg2.goto(BASE + '/'); await pg2.waitForSelector('#si_email'); await pg2.fill('#si_email', EMAIL); await pg2.fill('#si_pw', PASSWORD); await pg2.keyboard.press('Enter'); await pg2.waitForSelector('.corow'); expect((await pg2.$$('.corow')).length === 3 && !(await pg2.$('.sb .nav')), 'the company page did not come first');
    const t = await text(pg2, '.gate, main'); expect(/Harbour Test Estates/.test(t) && /12 buildings/.test(t), 'company rows: ' + t.replace(/\s+/g, ' ')); await pg2.screenshot({ path: path.join(OUT, 'choose-company.png') });
    await pg2.click('.corow:has-text("Harbour Test Estates")'); await pg2.waitForSelector('.tb h1'); expect(sent[sent.length - 1] === uid(1, 8), 'the company did not travel with the request: ' + sent.join(', ')); expect(await pg2.$('.cosw'), 'no company switch in the menu');
    await pg2.click('.cosw'); await pg2.waitForSelector('.corow'); await pg2.reload(); await pg2.waitForSelector('.tb h1, .corow'); await c2.close();
  });

  /* Ask Hoistra connected: a second LOCAL API that talks to a stand-in for Hoistra's orchestrator (e2e/fake_orchestrator.py) */
  const brain = spawn('uv', ['run', '--python', '3.12', 'python', '../e2e/fake_orchestrator.py', '8713'], { cwd: path.join(ROOT, 'backend'), stdio: 'ignore', detached: true }); const linked = startLocalApi(8712, { CMMS_ORCHESTRATOR_URL: 'http://127.0.0.1:8713' });
  try {
    for (let i = 0; ; i++) { try { const a1 = await fetch('http://127.0.0.1:8712/api/health'), b1 = await fetch('http://127.0.0.1:8713/health'); if (a1.ok && b1.ok) break; } catch (e) { /* starting */ } if (i > 60) throw new Error('the connected API did not start'); await sleep(500); }
    const c3 = await browser.newContext({ viewport: { width: 1480, height: 920 } }); const h = await c3.newPage(); watch(h, 'orchestrator'); page = h; const askIt = async q => { await h.fill('#oq', q); await h.keyboard.press('Enter'); };
    await step('Ask Hoistra connected: a question goes to Hoistra with progress, and the answer links to the records', async () => {
      await signIn(h, 'http://127.0.0.1:8712'); await h.click('.tb .askb'); await h.waitForFunction(() => /Connected to Hoistra/.test(document.getElementById('onote').innerText)); await askIt('Which certificates have expired?'); await h.waitForSelector('.hrun'); expect(await h.$('[data-act=orch-stop]'), 'no Stop'); await h.waitForSelector('.msg.h-ok');
      expect((await h.$$('.msg.h-ok table tbody tr')).length === 2 && !(await h.$('.msg.h-ok script')), 'the table was not drawn safely'); await h.screenshot({ path: path.join(OUT, 'ask-hoistra.png') }); await h.click('.msg.h-ok .lk:has-text("BLR-1")'); await h.waitForSelector('#apt'); expect((await text(h, '#apt')).includes('BLR-1'), 'the code does not open its record');
      await askIt('What context do you have?'); await h.waitForFunction(() => document.querySelectorAll('.msg.h-ok').length === 2); expect(/On screen: asset BLR-1/.test(await text(h, '.msg.h-ok:last-of-type')), 'the open record was not sent: ' + await text(h, '.thread'));
    });
    await step('Ask Hoistra connected: instructions still wait for Confirm, Stop stops, and the conversation survives a reload', async () => {
      await askIt('Create a work order for BLR-1: check the flue'); await h.waitForSelector('.msg.draft'); await h.click('.msg.draft [data-act=draft-no]'); await askIt('A slow question'); await h.waitForSelector('.hrun'); await h.click('[data-act=orch-stop]'); await h.waitForSelector('.msg.h-stop');
      await h.reload(); await h.waitForSelector('.tb h1'); await h.click('.tb .askb'); await h.waitForSelector('.msg.h-ok'); expect((await text(h, '.thread')).includes('Which certificates have expired?'), 'conversation not restored'); await h.click('[data-act=orch-new]'); expect((await h.$$('.thread .msg')).length === 0, 'New did not clear it');
    });
    await step('Ask Hoistra falls back to these pages when Hoistra goes away, and says so', async () => {
      stopLocalApi(brain); await sleep(600); await askIt('Which certificates expire soon?'); await h.waitForFunction(() => /not answering right now[\s\S]*This answer is from/.test(document.querySelector('.thread').innerText), null, { timeout: 15000 }); expect(/Answers come from the records on these pages/.test(await text(h, '#onote')), 'the note does not say so');
    });
    await c3.close();
  } finally { stopLocalApi(brain); stopLocalApi(linked); page = p; await sleep(800); }

  await step('reload keeps you signed in, on the asset page', async () => {
    await openRow(p, 'CH-1 Chiller'); await p.reload(); await p.waitForSelector('#apt', { timeout: 15000 }); expect(!(await p.$('#si_email')), 'sign-in shown after reload'); expect((await text(p, '#apt')) === 'CH-1 Chiller', 'page not kept');
  });

  await step('signing out returns to the sign-in screen', async () => {
    await p.click('.sbfoot [data-act=signout]'); await p.waitForSelector('#si_email'); expect(!(await p.evaluate(() => localStorage.getItem('hoistra.cmms.refresh'))), 'refresh token kept'); await p.reload(); await p.waitForSelector('#si_email');
  });
  await ctx.close();

  /* ---------- roles: three more local logins (LOCAL dev database only, as backend/tests/test_roles.py does) ---------- */
  execSync('uv run --python 3.12 python ../e2e/local_logins.py', { cwd: path.join(ROOT, 'backend'), env: Object.assign({}, process.env, env, { PYTHONPATH: path.join(ROOT, 'backend') }), stdio: 'pipe' });
  const as = async (email, base) => { const c = await browser.newContext({ viewport: { width: 1480, height: 920 } }); page = await c.newPage(); watch(page, email.split('@')[0]); const q2 = page; await q2.goto((base || BASE) + '/'); await q2.waitForSelector('#si_email'); await q2.fill('#si_email', email); await q2.fill('#si_pw', PASSWORD); await q2.click('form[data-form=signin] button'); await q2.waitForSelector('.tb h1', { timeout: 15000 }); return [c, q2]; };
  const shown = (q2, sel) => q2.$$eval(sel, x => x.filter(y => !y.closest('[hidden]') && !y.hidden && y.getClientRects().length).length);
  {
    const [c, t] = await as('lee.morgan@example.com');
    await step('technician: raises tickets, adds readings, and works only their own jobs', async () => {
      expect((await text(t, '.sbfoot .rolel')) === 'Technician', 'role label ' + await text(t, '.sbfoot .rolel'));
      await nav(t, 'work-orders'); expect((await shown(t, '.filters [data-act=add][data-e=wo]')) === 0, 'Add work order offered to a technician');
      await openRow(t, 'Lee: check riser 2A damper'); expect((await shown(t, '.dw [data-act=wo-start]')) === 1 && (await shown(t, '.dw [data-act=wo-approve], .dw [data-act=wo-reject], .dw [data-act=edit]')) === 0, 'own job buttons');
      await fresh(t); await t.click('.dw [data-act=wo-start]'); await toastHas(t, 'is in progress'); await closeLayers(t);
      await openRow(t, 'Top up CH-1 compressor oil'); expect((await shown(t, '.dw [data-act=wo-start], .dw [data-act=wo-complete], .dw form[data-form=update-add]')) === 0, 'actions offered on someone else’s job'); await closeLayers(t);
      await nav(t, 'tickets'); expect((await shown(t, '.filters [data-act=add][data-e=request]')) === 1, 'no Raise ticket');
      await nav(t, 'assets'); await openRow(t, 'CH-1 Chiller'); expect((await shown(t, '.apage [data-act=edit], .apage [data-act=add-linked]')) === 0, 'asset edit offered');
      await nav(t, 'assets'); await openRow(t, 'AHU-3 Air handling unit'); expect((await shown(t, 'details[data-sec=a-meters] form[data-form=reading]')) === 1, 'no reading box'); await t.screenshot({ path: path.join(OUT, 'role-technician.png') });
    });
    await c.close();
  }
  {
    const [c, t] = await as('tom.reilly@example.com');
    await step('staff: can add work, cannot approve, reject or delete; the server’s 403 is shown as it comes', async () => {
      expect((await text(t, '.sbfoot .rolel')) === 'Staff', 'role label ' + await text(t, '.sbfoot .rolel'));
      await nav(t, 'tickets'); await t.click('.filters [data-act=add][data-e=request]'); await t.waitForSelector('.modal'); await t.fill('#f_title', 'Kitchen tap dripping, level 4'); await selectByText(t, '#f_building', 'Bishopsgate Tower'); await fresh(t); await t.click('.modal .mf .btn.pri');
      const tt = await toastHas(t, ' added.'); const ref = tt.match(/REQ-[0-9A-F]{6}/)[0]; await closeLayers(t); expect((await shown(t, '[data-act=req-approve], [data-act=req-reject]')) === 0, 'approve offered to staff');
      await nav(t, 'work-orders'); expect((await shown(t, '.filters [data-act=add][data-e=wo]')) === 1, 'staff cannot add a work order'); await openRow(t, 'Inspect fire damper FD-2A'); expect((await shown(t, '.dw [data-act=wo-approve], .dw [data-act=wo-reject]')) === 0, 'decide offered');
      await t.click('.dw [data-act=edit]'); await t.waitForSelector('.modal'); expect((await shown(t, '.modal [data-act=delete]')) === 0, 'delete offered to staff'); await closeLayers(t);
      await t.click('.tb .askb'); await t.waitForSelector('#oq'); await t.fill('#oq', 'Approve ' + ref); await t.keyboard.press('Enter'); await t.waitForSelector('.modal[data-form=approve]'); await selectByText(t, '#m_vendor', 'Thamesside Air');
      allowNet(403); await fresh(t); await t.click('.modal .mf .btn.pri'); await toastHas(t, 'Only a facility manager or an administrator'); await closeLayers(t);
    });
    await c.close();
  }
  {
    const [c, t] = await as('sam.okafor@example.com');
    await step('viewer: reads everything, and sees no Add, Edit or action buttons', async () => {
      expect((await text(t, '.sbfoot .rolel')) === 'Viewer', 'role label ' + await text(t, '.sbfoot .rolel'));
      for (const v of ['work-orders', 'tickets', 'assets', 'vendors']) { await nav(t, v); expect((await shown(t, '.filters [data-act=add]')) === 0, 'Add offered on ' + v); }
      await nav(t, 'work-orders'); await openRow(t, 'Top up CH-1 compressor oil'); expect((await shown(t, '.dw [data-act=edit], .dw [data-act^=wo-], .dw form[data-form=update-add], .dw form[data-form=sop-apply]')) === 0, 'actions offered to a viewer');
      await t.screenshot({ path: path.join(OUT, 'role-viewer.png') });
    });
    await c.close();
  }
  /* a second LOCAL API on :8712 with a purchase-order approval limit of £500, to see what staff see above it */
  const LIM = 'http://127.0.0.1:8712';
  const lim = startLocalApi(8712, { CMMS_PO_APPROVAL_LIMIT: '500' });
  try {
    for (let i = 0; ; i++) { try { const r = await fetch(LIM + '/api/health'); if (r.ok) break; } catch (e) { /* starting */ } if (i > 60) throw new Error('the :8712 API did not start'); await sleep(500); }
    const [c, t] = await as('tom.reilly@example.com', LIM);
    await step('purchase order over the approval limit: staff see “Waiting for a facility manager”', async () => {
      await nav(t, 'parts'); await t.click('tr:has-text("Door edge light curtain") [data-act=part-reorder]'); await t.waitForSelector('.modal'); await fresh(t); await t.click('.modal .mf .btn.pri'); await toastHas(t, ' added.'); await t.waitForSelector('.dw');
      if (await t.$('.dw [data-act=po-status][data-s="Awaiting approval"]')) { await fresh(t); await t.click('.dw [data-act=po-status][data-s="Awaiting approval"]'); await toastHas(t, 'sent for approval'); }
      const d = await text(t, '.dw'); expect(d.includes('Waiting for a facility manager') && (await shown(t, '.dw [data-act=po-status][data-s=Approved]')) === 0, 'over-limit order: ' + d.replace(/\s+/g, ' ').slice(0, 300));
      expect(d.includes('need a facility manager’s approval'), 'limit not explained'); await t.screenshot({ path: path.join(OUT, 'po-over-limit.png') });
    });
    await c.close();
  } finally { stopLocalApi(lim); }

  /* ---------- phone ---------- */
  const phone = await browser.newContext({ viewport: { width: 400, height: 860 }, isMobile: true, hasTouch: true });
  page = await phone.newPage(); watch(page, 'phone'); const q = page;
  await step('phone: signs in and every page fits the screen', async () => {
    await signIn(q); expect(await q.isVisible('.bb'), 'bottom bar hidden'); await q.screenshot({ path: path.join(OUT, 'phone-home.png') });
    for (const v of PAGES) { await q.evaluate(h => { location.hash = h; }, v); await sleep(200); const b = bad(await text(q, 'body')); expect(!b.length, `${v} shows ${b.join(', ')}`); const w = await q.evaluate(() => document.documentElement.scrollWidth); expect(w <= 402, `${v} is ${w}px wide`); }
  });
  await step('phone: the asset page fits, and a work order opens from the list', async () => {
    await nav(q, 'assets'); await q.tap('tr[data-act=open]:has-text("AHU-3 Air handling unit") td.nm .t'); await q.waitForSelector('#apt'); const w = await q.evaluate(() => document.documentElement.scrollWidth); expect(w <= 402, `asset page is ${w}px wide`);
    await sleep(400); await q.screenshot({ path: path.join(OUT, 'phone-asset.png') });
    await nav(q, 'work-orders'); await q.tap('tr[data-act=open]:has-text("Top up CH-1 compressor oil") td.nm .t'); await q.waitForSelector('.dw'); await sleep(600); await q.screenshot({ path: path.join(OUT, 'phone-work-order.png') }); await q.tap('.dw [data-act=close].dx');
  });
  await step('phone: signs out from the menu', async () => { await q.tap('.bb [data-act=nav-more]'); await q.waitForSelector('.sb.open'); await q.tap('.sbfoot [data-act=signout]'); await q.waitForSelector('#si_email'); });
  await phone.close();

  /* ---------- read-only: a second LOCAL API on port 8711 with CMMS_READ_ONLY=true, over the same local database; stopped at the end ---------- */
  const RO = 'http://127.0.0.1:8711';
  const ro = startLocalApi(8711, { CMMS_READ_ONLY: 'true' });
  try {
    for (let i = 0; ; i++) { try { const r = await fetch(RO + '/api/health'); if (r.ok && (await r.json()).readOnly) break; } catch (e) { /* starting */ } if (i > 60) throw new Error('read-only API did not start'); await sleep(500); }
    const roCtx = await browser.newContext({ viewport: { width: 1480, height: 920 } }); page = await roCtx.newPage(); watch(page, 'read-only'); const r = page;
    await step('read-only: the banner shows and adding, editing and writing are switched off', async () => {
      await signIn(r, RO); expect((await text(r, 'main')).includes('Connected read-only: changes are switched off'), 'no read-only banner');
      await nav(r, 'assets'); expect(await r.$eval('.filters [data-act=add][data-e=asset]', b => b.disabled), 'Add asset is enabled');
      await openRow(r, 'CH-1 Chiller'); expect(await r.$eval('.apage [data-act=edit]', b => b.disabled), 'Edit is enabled'); expect(await r.$eval('.apage [data-act=add-linked]', b => b.disabled), 'Raise work order is enabled');
      await nav(r, 'work-orders'); await openRow(r, 'Top up CH-1 compressor oil'); expect(await r.$eval('.dw [data-act=wo-start]', b => b.disabled), 'Start is enabled');
      expect(await r.$eval('.dw form[data-form=update-add] input[name=t]', b => b.disabled), 'the update box is enabled'); await r.screenshot({ path: path.join(OUT, 'read-only.png') });
    });
    await roCtx.close();
  } finally { stopLocalApi(ro); }
  await browser.close();

  console.log('\n' + R.pass + ' passed, ' + R.fail + ' failed' + (R.failed.length ? ': ' + R.failed.join('; ') : ''));
  console.log('Console errors: ' + R.errors.length + (R.errors.length ? '\n  ' + R.errors.join('\n  ') : ''));
  console.log('Expected network errors (provoked on purpose): ' + R.expected.length + (R.expected.length ? '\n  ' + R.expected.join('\n  ') : '') + (R.allow.length ? '\n  expected but not seen: ' + R.allow.join(', ') : ''));
  console.log('Screenshots in ' + OUT);
  process.exit(R.fail || R.errors.length ? 1 : 0);
})().catch(e => { console.error(e); process.exit(2); });
