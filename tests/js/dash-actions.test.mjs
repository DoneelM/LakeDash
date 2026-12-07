// Dashboard actions (decision 0026): saved statuses reload only after their dataset's refresh has finished, because
// the actions endpoint reads the cached result (viewer_items). Run against a fake fetch and a minimal DOM.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const calls = [];  // {url, resolve}
function fakeFetch(url) {
  return new Promise((resolve) => calls.push({ url: String(url), resolve }));
}
const respond = (call, body) => call.resolve({ ok: true, status: 200, headers: { get: () => null }, json: async () => body });
const tick = () => new Promise((r) => setTimeout(r, 0));
const actionsCalls = () => calls.filter((c) => /\/actions\?/.test(c.url));
const dataCalls = () => calls.filter((c) => /\/data\//.test(c.url));
const rows = { columns: ['id'], rows: [['a'], ['b']], fetched_at: 1, expires_at: 2, query_started_at: 1 };

function boot() {
  calls.length = 0;
  globalThis.window = globalThis;
  globalThis.PORTAL = {
    slug: 'w', page: 'lakedash', params: {}, datasets: { items: { params: [] } },
    actions: { enabled: true, can_act: true, me: 'me@example.com', key: 'id', dataset: 'items', statuses: ['new', 'done'], buttons: [] },
  };
  globalThis.document = {
    readyState: 'complete', documentElement: {},
    querySelectorAll: () => [], addEventListener() {},
    getElementById: (id) => (id === 'dash-root' ? { setAttribute() {}, removeAttribute() {} } : null),
  };
  globalThis.addEventListener = () => {};
  globalThis.MutationObserver = class { observe() {} disconnect() {} };
  globalThis.fetch = fakeFetch;
  const src = readFileSync(fileURLToPath(new URL('../../src/static/dash.js', import.meta.url)), 'utf8');
  new Function(src)();
  return globalThis.dash;
}

async function loaded(dash) {
  dash.data('items');
  dash.actions.state();
  await tick();
  respond(dataCalls()[0], rows);
  respond(actionsCalls()[0], { items: {} });
  await tick(); await tick();
}

test('Refresh all reloads saved statuses after the dataset has been re-run', async () => {
  const dash = boot();
  await loaded(dash);
  const before = actionsCalls().length;
  const refreshing = dash.refreshAll();
  await tick();
  const forced = dataCalls().find((c) => c.url.includes('refresh=1'));
  assert.ok(forced, 'the dataset is re-run');
  assert.equal(actionsCalls().length, before, 'statuses must not be read from the old cached result');
  respond(forced, rows);
  await refreshing;
  await tick();
  assert.equal(actionsCalls().length, before + 1, 'statuses reload once the dataset has been re-run');
});

test('dash.refresh(id) reloads saved statuses after that dataset has been re-run', async () => {
  const dash = boot();
  await loaded(dash);
  const before = actionsCalls().length;
  dash.refresh('items');
  await tick();
  const forced = dataCalls().filter((c) => c.url.includes('refresh=1')).at(-1);
  assert.ok(forced);
  assert.equal(actionsCalls().length, before);
  respond(forced, rows);
  await tick(); await tick();
  assert.equal(actionsCalls().length, before + 1);
});
