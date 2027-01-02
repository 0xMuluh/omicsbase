// The editors of a report, in Chromium, with every other site refused:
//
//   node tests/reports_editors.mjs <Reports image>
//
// Starts one session from the image as reports_launcher.py does, with a report that has a
// committed and a changed file. The file editor must open and save, and typing must go on
// undisturbed while Monaco loads or a save is under way; without Monaco its plain text box must
// open and save, and leave a table as it is; and the agent's page must show the changes of a file.
// Run by reports-image.yml; needs Docker and the npm package playwright. Screenshots go to
// reports-editors/.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { createHmac, randomBytes } from 'node:crypto';
import { setTimeout as sleep } from 'node:timers/promises';
import { chromium } from 'playwright';

const [image] = process.argv.slice(2);
const name = 'reports-editors';
const report = 'a1a1a1a1a1a1a1a1a1a1a1a1';
const key = randomBytes(24).toString('hex');
const table = 'sample,group\nS1,control';
const docker = (...args) => execFileSync('docker', args, { encoding: 'utf8' }).trim();
const inside = (script) => docker('exec', '-w', `/projects/${report}`, name, 'bash', '-c', script);

const settings = {
  OMICSBASE_GATEWAY_MODE: 'roihu', OMICSBASE_REPORT: report, OH_SESSION_API_KEYS_0: key,
  PORT: 8000, AGENT_SERVER_PORT: 18000, AUTOMATION_PORT: 18001, OMICSBASE_GATEWAY_PORT: 18002,
  VSCODE_PORT: 18002, OH_ENABLE_VSCODE: 'false', AGENT_CANVAS_BASE_PATH: '/',
  AGENT_CANVAS_DISABLE_TELEMETRY: 1, DO_NOT_TRACK: 1,
};
docker('run', '-d', '--name', name, '-p', '127.0.0.1::8000', '--entrypoint', 'tini',
  ...Object.entries(settings).flatMap(([variable, value]) => ['-e', `${variable}=${value}`]),
  image, '--', '/opt/agent-canvas/entrypoint.session.sh');
const base = `http://${docker('port', name, '8000/tcp').split('\n')[0]}`;
const ask = (path, options = {}) =>
  fetch(base + path, { ...options, headers: { 'X-Session-API-Key': key, ...options.headers } });

/** A launch ticket as the app makes it; a session reads which report it names. */
function ticket() {
  const part = (value) => Buffer.from(JSON.stringify(value)).toString('base64url');
  const claims = { sub: 'b2b2b2b2b2b2b2b2b2b2b2b2', project_id: report, exp: Math.floor(Date.now() / 1000) + 300 };
  const text = `${part({ alg: 'HS256', typ: 'JWT' })}.${part(claims)}`;
  return `${text}.${createHmac('sha256', key).update(text).digest('base64url')}`;
}

async function ready() {
  for (let second = 0; second < 180; second++) {
    const answers = await Promise.all(['/api/omicsbase/health', '/api/settings'].map((path) =>
      ask(path).then(({ status }) => status, () => 0)));
    if (answers.every((status) => status === 200)) return;
    await sleep(1000);
  }
  throw new Error('The session did not answer in 180 s');
}

const outside = [];
const complaints = [];
let context;

async function open(title, prepare = () => {}) {
  const page = await context.newPage();
  page.on('console', (message) => /web worker/i.test(message.text()) && complaints.push(message.text()));
  await prepare(page);
  await page.goto(`${base}/api/omicsbase/editor/${report}`, { waitUntil: 'domcontentloaded' });
  await page.locator('#breadcrumb', { hasText: 'index.qmd' }).waitFor();
  return { page, close: () => page.screenshot({ path: `reports-editors/${title}.png` }).then(() => page.close()) };
}

/** The file editor with Monaco under way until `release` is called. */
async function openSlow(title) {
  let release;
  const held = new Promise((resolve) => { release = resolve; });
  const opened = await open(title, (page) =>
    page.route('**/monaco/vs/editor/editor.main.js', (route) => held.then(() => route.fallback())));
  return { ...opened, release };
}

const inMonaco = (page, text) => page.locator('#monaco-root .view-lines', { hasText: text });

async function save(page, text) {
  await page.locator('#save-status.badge-unsaved').waitFor();
  await page.keyboard.press('Control+s');
  await page.locator('#save-status.badge-saved').waitFor();
  assert.ok(inside('cat index.qmd').includes(text), `index.qmd on the disk has "${text}"`);
}

const steps = {
  async 'the file editor opens and saves'() {
    const { page, close } = await open('editor');
    await inMonaco(page, 'changed').click();
    await page.keyboard.press('Control+End');
    await page.keyboard.type('typed in Monaco');
    await save(page, 'typed in Monaco');
    await close();
  },
  async 'closing a tab saves its own file, and the tab stays when that fails'() {
    const { page, close } = await open('editor-tabs');
    await inMonaco(page, 'typed in Monaco').click();
    await page.keyboard.press('Control+End');
    await page.keyboard.type(' before closing');
    await page.locator('.tree-name', { hasText: 'methods.qmd' }).click();
    await inMonaco(page, 'after').waitFor();
    page.on('dialog', (dialog) => dialog.accept());
    const tab = page.locator('.tab', { hasText: 'index.qmd' });
    const file = /\/file\?path=/;
    await page.route(file, (route) => route.abort());
    const failed = page.waitForEvent('dialog', (dialog) => dialog.message().startsWith('Save error'));
    await tab.locator('.tab-close').click();
    await failed;
    await page.unroute(file);
    await tab.locator('.tab-close').click();
    await tab.waitFor({ state: 'detached' });
    assert.ok(inside('cat index.qmd').includes('typed in Monaco before closing'));
    assert.equal(inside('cat methods.qmd'), 'after');
    await close();
  },
  async 'typing while Monaco loads goes on at the same place'() {
    const { page, close, release } = await openSlow('editor-slow');
    await page.locator('#fallback-textarea').fill(`${'above\n'.repeat(80)}the end`);
    await page.keyboard.press('Home');
    await page.keyboard.type('typed early ');
    release();
    await inMonaco(page, 'typed early').waitFor(); // Monaco draws only the lines in view
    await page.keyboard.type('and late, ');
    await save(page, 'above\ntyped early and late, the end');
    await close();
  },
  async 'Monaco does not take the focus from the search'() {
    const { page, close, release } = await openSlow('editor-search');
    await page.locator('#tree-search').pressSequentially('meth');
    release();
    await page.locator('#monaco-root').waitFor();
    await page.keyboard.type('ods');
    assert.equal(await page.locator('#tree-search').inputValue(), 'methods');
    await close();
  },
  async 'what is typed during a save stays'() {
    const { page, close, release } = await openSlow('editor-save');
    let answer;
    const held = new Promise((resolve) => { answer = resolve; });
    await page.route(/\/file\?path=/, (route) => held.then(() => route.fallback()));
    await page.locator('#fallback-textarea').fill('typed before');
    await page.keyboard.press('Control+s');
    await page.locator('#save-status.badge-saving').waitFor();
    await page.keyboard.type(' and during the save');
    answer();
    await page.locator('#save-status.badge-unsaved').waitFor();
    release();
    await inMonaco(page, 'typed before and during the save').waitFor();
    await save(page, 'typed before and during the save');
    await close();
  },
  async 'without Monaco the text box opens and saves'() {
    for (const file of ['loader.js', 'editor/editor.main.js']) {
      const { page, close } = await open(`text-box-without-${file.split('/').pop()}`, (page) =>
        page.route(`**/monaco/vs/${file}`, (route) => route.abort()));
      await page.waitForLoadState('networkidle');
      await page.locator('#fallback-textarea').fill(`typed without ${file}`);
      await save(page, `typed without ${file}`);
      await page.locator('.tree-name', { hasText: 'data.csv' }).click();
      await page.locator('#table-content', { hasText: 'control' }).waitFor();
      const saved = page.waitForResponse((answer) => answer.request().method() === 'POST');
      await page.locator('#save-btn').click();
      assert.equal((await saved).status(), 200);
      assert.equal(inside('cat data.csv'), table);
      await close();
    }
  },
  async 'the changes of a file open'() {
    const answer = await ask('/api/omicsbase/conversations', {
      method: 'POST', headers: { Authorization: `Bearer ${ticket()}` },
    });
    const body = await answer.text();
    assert.equal(answer.status, 200, body);
    const page = await context.newPage();
    // As the router's open page leaves it, with the key that Caddy would put in.
    await page.addInitScript((apiKey) => {
      localStorage.setItem('openhands-backends',
        JSON.stringify([{ id: 'report', name: 'Reports', host: location.origin, apiKey, kind: 'local' }]));
      localStorage.setItem('openhands-active-backend', JSON.stringify({ backendId: 'report' }));
    }, key);
    try {
      await page.goto(`${base}/conversations/${JSON.parse(body).conversation_id}?embedded=true&theme=dark`);
      const consent = page.getByRole('dialog', { name: 'Help improve OpenHands' });
      await consent.getByRole('checkbox').uncheck();
      await consent.getByRole('button', { name: 'Confirm preferences' }).click();
      const panel = page.getByTestId('right-panel-toggle');
      await panel.waitFor();
      if ((await panel.getAttribute('aria-pressed')) !== 'true') await panel.click();
      await page.getByTestId('conversation-tab-commits').click();
      await page.getByTestId('uncommitted-changes-row-toggle').click();
      const file = page.getByTestId('file-diff-viewer-outer').filter({ hasText: 'methods.qmd' });
      await file.getByTestId('collapse').click();
      await file.locator('.monaco-diff-editor .original .view-lines[role=presentation]', { hasText: 'before' })
        .waitFor({ state: 'attached' }); // hidden when the panel is narrow
      await file.locator('.monaco-diff-editor .modified .view-lines[role=presentation]', { hasText: 'after' }).waitFor();
    } finally {
      await page.screenshot({ path: 'reports-editors/changes.png' });
    }
  },
  async 'the editors asked no other site, and Monaco has its workers'() {
    // The agent's page also asks npm whether there is a newer OpenHands. It works without an answer.
    assert.deepEqual(outside.filter((address) => address !== 'https://registry.npmjs.org/@openhands/agent-canvas/latest'), []);
    assert.deepEqual(complaints, []);
  },
};

let browser;
let failed = 0;
try {
  await ready();
  docker('exec', name, 'mkdir', '-p', `/projects/${report}`);
  inside(`git init -q . && echo committed > index.qmd && echo before > methods.qmd && echo '${table}' > data.csv && git add . &&
    git -c user.name=Test -c user.email=test@example.org commit -qm first &&
    echo changed >> index.qmd && echo after > methods.qmd`);
  browser = await chromium.launch();
  context = await browser.newContext({ serviceWorkers: 'block', viewport: { width: 1800, height: 1000 } });
  context.setDefaultTimeout(60_000);
  // Caddy adds the session's key to the browser's requests; no other site answers.
  await context.route(/^https?:/, (route, request) => {
    if (request.url().startsWith(`${base}/`)) {
      return route.continue({ headers: { ...request.headers(), 'x-session-api-key': key } });
    }
    outside.push(request.url());
    return route.abort();
  });
  for (const [step, run] of Object.entries(steps)) {
    try {
      await run();
      console.log(`ok    ${step}`);
    } catch (error) {
      failed++;
      console.log(`FAIL  ${step}: ${error.stack}`);
    }
  }
} finally {
  await browser?.close();
  if (failed || !browser) execFileSync('docker', ['logs', '--tail', '60', name], { stdio: 'inherit' });
  docker('rm', '-f', name);
}
process.exit(failed ? 1 : 0);
