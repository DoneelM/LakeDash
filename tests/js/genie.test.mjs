// Ask Genie button and side panel (src/static/genie.js, decision 0022), run against a small fake DOM.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

class ClassList {
  constructor(el) { this.el = el; }
  get set() { return new Set(this.el.className.split(/\s+/).filter(Boolean)); }
  add(...c) { const s = this.set; c.forEach((x) => s.add(x)); this.el.className = [...s].join(' '); }
  remove(...c) { const s = this.set; c.forEach((x) => s.delete(x)); this.el.className = [...s].join(' '); }
  contains(c) { return this.set.has(c); }
}
class El {
  constructor(tag, ns = null) {
    this.tagName = tag.toUpperCase(); this.namespaceURI = ns; this.nodeType = 1;
    this.attrs = {}; this.handlers = {}; this.children = []; this.parent = null;
    this.className = ''; this.classList = new ClassList(this); this.style = {}; this.textContent = '';
    this.scrollTop = 0; this.scrollHeight = 0; this.disabled = false; this.value = '';
  }
  setAttribute(k, v) { if (k === 'class') this.className = String(v); else this.attrs[k] = String(v); }
  getAttribute(k) { return k === 'class' ? this.className : (k in this.attrs ? this.attrs[k] : null); }
  removeAttribute(k) { delete this.attrs[k]; }
  get hidden() { return 'hidden' in this.attrs; }
  set hidden(v) { if (v) this.attrs.hidden = ''; else delete this.attrs.hidden; }
  append(...kids) { for (const k of kids) { if (k && typeof k === 'object') k.parent = this; this.children.push(k); } }
  replaceChildren(...kids) { this.children = []; this.append(...kids); }
  get childElementCount() { return this.children.filter((k) => k && k.nodeType === 1).length; }
  contains(x) { for (let n = x; n; n = n.parent) if (n === this) return true; return false; }
  addEventListener(type, fn) { (this.handlers[type] ||= []).push(fn); }
  fire(type, extra = {}) {
    const e = { type, target: this, currentTarget: this, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }, ...extra };
    for (const fn of this.handlers[type] || []) fn(e);
    return e;
  }
  focus() { document.activeElement = this; }
  querySelectorAll() { return []; }
  find(pred) {
    for (const k of this.children) {
      if (!k || typeof k !== 'object') continue;
      if (pred(k)) return k;
      const hit = k.find(pred);
      if (hit) return hit;
    }
    return null;
  }
}

const resizes = [];
globalThis.window = globalThis;
globalThis.document = {
  activeElement: null, handlers: {},
  createElement: (tag) => new El(tag),
  createElementNS: (ns, tag) => new El(tag, ns),
  body: new El('body'),
  documentElement: new El('html'),
  addEventListener(type, fn) { (this.handlers[type] ||= []).push(fn); },
};
globalThis.Event = class { constructor(type) { this.type = type; } };
globalThis.dispatchEvent = (e) => { resizes.push(e.type); return true; };
globalThis.requestAnimationFrame = (fn) => { fn(); return 1; };
globalThis.PORTAL = { slug: 'city-trips', locale: 'en-US', genie: { samples: ['Which day had the most trips?'] }, params: {} };
globalThis.dash = { params: () => ({}), genieContext: () => ({}), onData: () => {} };

const require = createRequire(import.meta.url);
require('../../src/static/kit.js');
require('../../src/static/genie.js');

const html = document.documentElement;
const root = document.body.find((el) => el.className === 'pg-genie');
const bar = root.find((el) => el.className === 'pg-bar');
const panel = root.find((el) => el.attrs.id === 'pg-panel');
const close = panel.find((el) => el.className.includes('pg-close'));
const text = (el) => el.textContent || el.children.map((k) => (typeof k === 'string' ? k : text(k))).join('');

test('the button sits on the page with a genie lamp and says Ask Genie', () => {
  assert.ok(html.classList.contains('pg-has-genie'));
  assert.equal(bar.getAttribute('aria-expanded'), 'false');
  assert.equal(bar.getAttribute('aria-controls'), 'pg-panel');
  const lamp = bar.children[0];
  assert.equal(lamp.tagName, 'SVG');
  assert.equal(lamp.namespaceURI, 'http://www.w3.org/2000/svg');
  assert.equal(lamp.getAttribute('class'), 'pg-lamp');
  assert.equal(lamp.getAttribute('aria-hidden'), 'true');
  assert.equal(lamp.children.length, 7);
  assert.equal(text(bar.find((el) => el.className === 'pg-bar-text')), 'Ask Genie');
});

test('the panel is a complementary region with the lamp in its header, hidden until opened', () => {
  assert.equal(panel.getAttribute('role'), 'complementary');
  assert.equal(panel.getAttribute('aria-modal'), null);
  assert.equal(panel.getAttribute('aria-labelledby'), 'pg-title');
  assert.ok(panel.hidden);
  const head = panel.find((el) => el.className === 'pg-head');
  assert.equal(head.children[0].getAttribute('class'), 'pg-lamp pg-lamp-head');
});

test('opening docks the panel, narrows the page and redraws charts', () => {
  resizes.length = 0;
  bar.fire('click');
  assert.ok(!panel.hidden);
  assert.ok(root.classList.contains('pg-open'));
  assert.ok(html.classList.contains('pg-docked'));
  assert.equal(bar.getAttribute('aria-expanded'), 'true');
  assert.deepEqual(resizes, ['resize']);
  assert.equal(document.activeElement.className, 'pg-input');
});

test('Escape closes the panel, un-docks the page and returns focus to the button', () => {
  if (panel.hidden) bar.fire('click');
  resizes.length = 0;
  const e = panel.fire('keydown', { key: 'Escape' });
  assert.ok(e.defaultPrevented);
  assert.ok(panel.hidden);
  assert.ok(!root.classList.contains('pg-open'));
  assert.ok(!html.classList.contains('pg-docked'));
  assert.equal(bar.getAttribute('aria-expanded'), 'false');
  assert.deepEqual(resizes, ['resize']);
  assert.equal(document.activeElement, bar);
});

test('the close button does the same', () => {
  bar.fire('click');
  assert.ok(html.classList.contains('pg-docked'));
  close.fire('click');
  assert.ok(panel.hidden);
  assert.ok(!html.classList.contains('pg-docked'));
  assert.equal(document.activeElement, bar);
});
