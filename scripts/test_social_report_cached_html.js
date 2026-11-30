'use strict';
// Exercise the real table renderer with current and pre-cost-note markup.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const root = path.resolve(__dirname, '..');
const script = fs.readFileSync(process.argv[2] || path.join(root, 'static/social-analytics.js'), 'utf8');
const html = fs.readFileSync(path.join(root, 'static/social-analytics.html'), 'utf8');
const setupEnd = script.indexOf('  const metricOptions =');
assert.ok(setupEnd > 0);
const renderer = script.slice(0, setupEnd) + `
  globalThis.renderFixture = value => {
    report = value;
    applied = new URLSearchParams('sort=clicks&direction=desc');
    renderTable();
  };
})();`;

function page(markup) {
  const nodes = new Map(), inserted = [];
  const heading = {after(node) { nodes.set('#' + node.id, node); inserted.push(node); }};
  for (const [, id] of markup.matchAll(/\bid="([^"]+)"/g)) {
    nodes.set('#' + id, {textContent: '', innerHTML: '', closest() { return heading; }});
  }
  const context = {URLSearchParams, window: {}, document: {
    querySelector(selector) { return nodes.get(selector) || null; },
    createElement(tag) { return {tagName: tag.toUpperCase(), textContent: '', className: ''}; },
  }};
  vm.runInNewContext(renderer, context, {filename: 'social-analytics.js'});
  return {nodes, inserted, render: context.renderFixture};
}

const fixture = {
  group_by: ['date', 'platform'],
  totals: {links: 3},
  rows: [{date: '2026-11-30', platform: 'x', platform_label: 'X', clicks: 12,
    published_count: 3, links: 3, cost_per_publish: 0.2321, revenue_per_publish: 3.4567,
    cost_status_label: '估算·有缺项', cost_note: '缺项未按零费用确认。'}],
  meta: {cost_pricing: {note: '成本为估算，未计入缺失费用。'}},
  quality: {complete: true}, pagination: {page: 1, pages: 1, total: 1},
};
const legacyHtml = html.replace(/\s*<p id="unit-metric-note"[^>]*><\/p>/, '');
assert.notEqual(legacyHtml, html);
const current = page(html), legacy = page(legacyHtml);
current.render(fixture);
legacy.render(fixture);
for (const selector of ['#report-head', '#report-body', '#page-summary', '#page-number']) {
  assert.equal(legacy.nodes.get(selector).innerHTML, current.nodes.get(selector).innerHTML);
  assert.equal(legacy.nodes.get(selector).textContent, current.nodes.get(selector).textContent);
}
assert.match(legacy.nodes.get('#report-body').innerHTML, /2026-11-30/);
assert.match(legacy.nodes.get('#report-body').innerHTML, /\$0\.2321/);
assert.match(legacy.nodes.get('#report-body').innerHTML, /\$3\.4567/);
assert.match(legacy.nodes.get('#unit-metric-note').textContent, /含历史帖子收入.*未计入缺失费用/);
assert.equal(legacy.inserted.length, 1);
assert.equal(legacy.inserted[0].className, 'unit-metric-note');
legacy.render({...fixture, rows: [], pagination: {page: 1, pages: 0, total: 0}});
assert.equal(legacy.inserted.length, 1, 'Refreshing must reuse the recovered note');
assert.match(legacy.nodes.get('#report-body').innerHTML, /当前条件下没有可归属的数据/);
assert.equal(current.inserted.length, 0);
console.log(JSON.stringify({passed: true, currentHtml: true, cachedHtml: true, repeatRender: true, emptyRows: true}));
