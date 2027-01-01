// Drive the built page in local headless Chrome and save preview.png: node joint_cap/verify.mjs
import {spawn} from 'node:child_process';
import {mkdtempSync, readFileSync, writeFileSync, existsSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join, dirname} from 'node:path';
import {fileURLToPath, pathToFileURL} from 'node:url';
import assert from 'node:assert/strict';

const here = dirname(fileURLToPath(import.meta.url));
const page = join(here, 'index.html');
const chrome = process.env.CHROME || 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const profile = mkdtempSync(join(tmpdir(), 'joint-cap-'));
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
  socket.onmessage = ({data}) => {
    const m = JSON.parse(data);
    if (m.id) waiting.get(m.id)(m);
    if (m.method === 'Runtime.exceptionThrown') errors.push(m.params.exceptionDetails.text);
    if (m.method === 'Log.entryAdded' && m.params.entry.level === 'error') errors.push(m.params.entry.text);
    if (m.method === 'Network.requestWillBeSent') requests.push(m.params.request.url);
  };
  const send = (method, params = {}) => new Promise((ok, no) => {
    waiting.set(++id, m => m.error ? no(new Error(m.error.message)) : ok(m.result));
    socket.send(JSON.stringify({id, method, params}));
  });
  const run = async expression => (await send('Runtime.evaluate', {expression, returnByValue: true})).result.value;
  const size = (width, height) => send('Emulation.setDeviceMetricsOverride',
    {width, height, deviceScaleFactor: 1, mobile: false});
  const shoot = async (path, full) => writeFileSync(path, Buffer.from(
    (await send('Page.captureScreenshot', {format: 'png', captureBeyondViewport: full})).data, 'base64'));

  for (const domain of ['Runtime', 'Log', 'Network', 'Page']) await send(`${domain}.enable`);
  await size(1100, 900);
  await send('Page.navigate', {url: pathToFileURL(page).href});
  for (let i = 0; i < 50 && !await run("document.getElementById('say')?.textContent"); i++) await sleep(100);

  const state = `[document.getElementById('greedy-score').textContent, document.getElementById('exact-score').textContent,
    document.getElementById('count').textContent, document.querySelectorAll('#greedy-caps .blocked').length]`;
  const press = async (button, key, code, vk) => {
    await run(`document.getElementById('${button}').focus()`);
    await send('Input.dispatchKeyEvent', {type: 'keyDown', key, code, windowsVirtualKeyCode: vk, text: key === 'Enter' ? '\r' : ' '});
    await send('Input.dispatchKeyEvent', {type: 'keyUp', key, code, windowsVirtualKeyCode: vk});
    await sleep(100);
  };
  assert.deepEqual(await run(state), ['50', '85', 'Step 3 of 3', 1]);
  await press('replay', 'Enter', 'Enter', 13);
  assert.deepEqual(await run(state), ['0', '85', 'Step 0 of 3', 0]);
  for (const expected of [['50', '85', 'Step 1 of 3', 0], ['50', '85', 'Step 2 of 3', 1], ['50', '85', 'Step 3 of 3', 1]]) {
    await press('next', 'Enter', 'Enter', 13);
    assert.deepEqual(await run(state), expected);
  }
  assert.equal(await run("document.getElementById('next').disabled"), true);
  await run("document.getElementById('back').click()");
  assert.equal((await run(state))[2], 'Step 2 of 3');
  await run("document.getElementById('next').click(); document.activeElement.blur()");

  const fits = 'document.documentElement.scrollWidth <= window.innerWidth';
  await size(390, 844);
  assert.ok(await run(fits), 'page overflows at 390px');
  if (process.argv[2]) await shoot(join(process.argv[2], 'phone.png'), true);
  await size(1100, 900);
  await sleep(500);
  assert.ok(await run(fits));
  await shoot(join(here, 'preview.png'), false);
  if (process.argv[2]) await shoot(join(process.argv[2], 'full.png'), true);

  assert.deepEqual(errors, []);
  assert.deepEqual(requests.filter(u => !u.startsWith('file:')), []);
  console.log('PASS: playback by keyboard and click, 390px width, no errors, no network requests');
  socket.close();
} finally {
  browser.kill();
  await sleep(500);
  try { rmSync(profile, {recursive: true, force: true}); } catch {}
}
