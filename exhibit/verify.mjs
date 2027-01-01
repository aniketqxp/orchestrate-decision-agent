// Drive the built page in local headless Chrome: node exhibit/verify.mjs
import {spawn} from 'node:child_process';
import {mkdtempSync, readFileSync, writeFileSync, existsSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join, dirname} from 'node:path';
import {fileURLToPath, pathToFileURL} from 'node:url';
import assert from 'node:assert/strict';

const here = dirname(fileURLToPath(import.meta.url));
const page = join(here, 'index.html');
const data = JSON.parse(readFileSync(page, 'utf8').match(/const DATA = (.*);\r?\n/)[1]);
const chrome = process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const profile = mkdtempSync(join(tmpdir(), 'exhibit-'));
const browser = spawn(chrome, ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
  '--disable-background-networking', '--no-first-run', 'about:blank'], {stdio: 'ignore'});
const sleep = ms => new Promise(r => setTimeout(r, ms));

try {
  const portFile = join(profile, 'DevToolsActivePort');
  for (let i = 0; i < 100 && !existsSync(portFile); i++) await sleep(100);
  await sleep(200);
  const port = readFileSync(portFile, 'utf8').split('\n')[0];
  const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  const socket = new WebSocket(targets.find(t => t.type === 'page').webSocketDebuggerUrl);
  await new Promise((ok, no) => { socket.onopen = ok; socket.onerror = no; });
  let id = 0; const waiting = new Map(), errors = [], requests = [];
  socket.onmessage = ({data: raw}) => {
    const m = JSON.parse(raw);
    if (m.id) waiting.get(m.id)(m);
    if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.text);
    if (m.method === 'Log.entryAdded' && m.params.entry.level === 'error') errors.push(m.params.entry.text);
    if (m.method === 'Network.requestWillBeSent') requests.push(m.params.request.url);
  };
  const send = (method, params = {}) => new Promise((ok, no) => {
    waiting.set(++id, m => m.error ? no(new Error(m.error.message)) : ok(m.result));
    socket.send(JSON.stringify({id, method, params}));
  });
  const run = async expression =>
    (await send('Runtime.evaluate', {expression, returnByValue: true})).result.value;
  const size = width => send('Emulation.setDeviceMetricsOverride',
    {width, height: 900, deviceScaleFactor: 1, mobile: false});

  for (const domain of ['Runtime', 'Log', 'Network', 'Page']) await send(`${domain}.enable`);
  await size(1100);
  await send('Page.navigate', {url: pathToFileURL(page).href});
  for (let i = 0; i < 50 && await run("document.querySelectorAll('#rows tr').length") !== 5; i++) await sleep(100);

  const read = `({verdict: document.getElementById('verdict').textContent,
    rows: [...document.querySelectorAll('#rows tr')].map(r => [...r.cells].map(c => c.textContent)),
    control: document.getElementById('control').textContent})`;
  const money = v => v === null ? 'not reported' : '$' + v.toFixed(2);
  const check = (shown, key) => {
    const s = data.scenarios[key];
    assert.ok(shown.verdict.toLowerCase().startsWith(`${s.verdict}: ${money(s.unallocated)} left`), key);
    assert.deepEqual(shown.rows, s.table.map(o => [o.ad, o.scope, money(o.cpa),
      o.rate === null ? 'not reported' : o.rate.toFixed(1) + '%', money(o.funded), o.reason || 'none']), key);
    assert.equal(shown.control.includes('return fail'), Boolean(s.control), key);
  };
  for (const key of Object.keys(data.scenarios)) {
    const values = key.split('|');
    await run(`${JSON.stringify(values)}.forEach((v, i) => {
      const s = document.getElementById(['budget','limit','date','rule'][i]);
      s.value = v; s.dispatchEvent(new Event('change'));
    })`);
    check(await run(read), key);
  }

  // Real keyboard input, not a scripted value change.
  await send('Page.reload');
  await sleep(500);
  check(await run(read), '150|5|early|none');
  await run("document.getElementById('rule').focus()");
  for (const type of ['keyDown', 'keyUp'])
    await send('Input.dispatchKeyEvent', {type, key: 'ArrowDown', code: 'ArrowDown', windowsVirtualKeyCode: 40});
  await sleep(200);
  assert.equal(await run("document.getElementById('rule').value"), 'unverified');
  check(await run(read), '150|5|early|unverified');

  assert.equal(await run("document.querySelectorAll('#ledger tr').length"), data.metrics.ledger.length);
  await size(390);
  assert.ok(await run('document.documentElement.scrollWidth <= window.innerWidth'), 'overflow at 390px');
  await size(1100);
  const shot = await send('Page.captureScreenshot', {format: 'png', captureBeyondViewport: true});
  writeFileSync(join(here, 'screenshot.png'), Buffer.from(shot.data, 'base64'));

  assert.deepEqual(errors, []);
  assert.deepEqual(requests.filter(u => !u.startsWith('file:')), []);
  console.log(`PASS: ${Object.keys(data.scenarios).length} scenarios, keyboard input, 390px width, no errors, no network requests`);
  socket.close();
} finally {
  browser.kill();
  await sleep(500);
  try { rmSync(profile, {recursive: true, force: true}); } catch {}
}
