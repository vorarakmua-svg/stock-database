/**
 * Test driver for src/webapp/static/portfolio.js (used by tests/test_web_portfolio.py): runs the real file with a
 * stand-in localStorage and no page, plays the calls given and prints their results.
 *
 * Usage:  node portfolio_driver.js <path/to/portfolio.js>  < spec.json
 * spec:   {"stored": "<localStorage text>"|null, "calls": [["add", "KO", 10], ["weights"], ...]}
 * Prints: {"results": [...], "stored": "<localStorage text>"|null}
 */
'use strict';

const fs = require('fs');
const vm = require('vm');

const spec = JSON.parse(fs.readFileSync(0, 'utf8'));
const storage = new Map();
if (spec.stored != null) storage.set('stockdb.portfolio', spec.stored);
const window = {};
vm.runInNewContext(fs.readFileSync(process.argv[2], 'utf8'), {
  window,
  document: { getElementById() { return null; } },
  localStorage: {
    getItem(k) { return storage.has(k) ? storage.get(k) : null; },
    setItem(k, v) { storage.set(k, String(v)); },
  },
});
const results = spec.calls.map(([name, ...args]) => {
  const r = window.Portfolio[name](...args);
  return r === undefined ? null : r;
});
process.stdout.write(JSON.stringify({ results, stored: storage.has('stockdb.portfolio') ? storage.get('stockdb.portfolio') : null }));
