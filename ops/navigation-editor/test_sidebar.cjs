'use strict';
// Run with Node only: node ops/navigation-editor/test_sidebar.cjs
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const vm = require('node:vm');

const file = join(__dirname, '../../static/quick-nav.js');
const window = {location: new URL('https://nav.test/navigation.html')};
const admin = {authenticated:true, user:{is_admin:true}};
const feature = (key, extra = {}) => ({key, label:key, href:'/' + key, ...extra});
const config = [
  {key:'desk', label:'默认', module:'staff', items:[
    feature('demo_a'), feature('demo_b'), feature('demo_move', {module:'edit'}),
    feature('demo_hide'), feature('demo_admin', {adminOnly:true})
  ]},
  {key:'aux', label:'其他', items:[feature('demo_aux')]}
];
// Use the real catalog loader and preview renderer. No network or persisted state.
vm.runInNewContext(readFileSync(file, 'utf8'), {
  window, location:window.location, URL,
  document:{createElement:()=>({}), head:{appendChild(){}}},
  localStorage:{setItem(){}},
  fetch:async path => {
    assert.equal(path, '/navigation.json');
    return {ok:true, json:async () => config};
  }
}, {filename:file});
const editor = window.QuickNav.editor;
function preview(layout, permissions) {
  const target = {classList:{add(){}}, querySelectorAll:()=>[], querySelector:()=>null};
  editor.preview(target, permissions ? {authenticated:true, user:{permissions}} : admin, layout);
  return target.innerHTML;
}
const keys = html => [...html.matchAll(/data-quick-nav-key="(demo_\w+)"/g)].map(m=>m[1]);
const saved = {groups:[
  {key:'pinned', label:'常用', items:[
    {key:'demo_move', label:'自定名称', description:'自定说明'}, {key:'demo_admin'}
  ]},
  {key:'desk', label:'我的工具', items:[
    {key:'demo_b'}, {key:'demo_a'}, {key:'demo_hide', hidden:true}, {key:'clipTemplates', hidden:true}
  ]},
  {key:'aux', label:'其他', hidden:true, items:[{key:'demo_aux'}]}
]};

(async () => {
  const original = JSON.stringify(saved);
  const initial = await editor.catalog(admin);
  const browser = 'data-quick-nav-key="browserIdentities"';
  const tools = initial.find(g => g.key === 'tools');
  assert.deepEqual(Array.from(tools.items.filter(i => i.key === 'browserIdentities'), i => i.href),
                   ['/browser-identities.html']);
  assert.ok(preview(null, {browser_identities:true}).includes(browser));
  assert.ok(!preview(null, {staff:true}).includes(browser));
  const hidden = {groups:[{key:'pinned', label:'常用', items:[{key:'browserIdentities',hidden:true}]}]};
  assert.ok(!preview(editor.mergeLayout(initial, hidden)).includes(browser));
  const first = editor.mergeLayout(initial, saved);
  assert.deepEqual(keys(preview(first)), ['demo_move','demo_admin','demo_b','demo_a']);
  assert.deepEqual(keys(preview(first, {edit:true})), []); // Moving does not remove the source group permission.
  assert.deepEqual(keys(preview(first, {staff:true})), ['demo_b','demo_a']);
  assert.deepEqual(keys(preview(first, {staff:true, edit:true})), ['demo_move','demo_b','demo_a']);

  // Save again while two entries are unavailable and a release introduces new features.
  config[0].items = [feature('demo_new'), feature('demo_a'), feature('demo_b'), feature('demo_admin', {adminOnly:true})];
  config.push({key:'new_section', label:'新增分组', items:[feature('demo_inbox')]});
  const second = editor.mergeLayout(await editor.catalog(admin), first);
  assert.deepEqual(keys(preview(second)), ['demo_admin','demo_b','demo_a','demo_new','demo_inbox']);
  assert.ok(second.groups.find(g=>g.key==='group_inbox').items.some(i=>i.key==='demo_inbox'));
  assert.equal(second.groups[0].items[0].key, 'demo_move');
  config[0].items.push(feature('demo_hide'), feature('demo_move', {href:'/v2', label:'开发默认', module:'edit'}));
  const catalog = await editor.catalog(admin);
  const restored = editor.mergeLayout(catalog, second);
  assert.deepEqual(restored, second, 'Restoring a key must reuse its exact saved slot and overrides');
  const html = preview(restored);
  assert.deepEqual(keys(html), ['demo_move','demo_admin','demo_b','demo_a','demo_new','demo_inbox']);
  assert.match(html, /我的工具/);
  assert.match(html, /href="\/v2"[^>]*><strong>自定名称<\/strong><span>自定说明<\/span>/);
  assert.doesNotMatch(html, /data-quick-nav-key="clipTemplates"/, 'Auto-registration cannot revive a hidden item');
  assert.equal(JSON.stringify(saved), original, 'Merging must not mutate the saved layout');
  // The layout groups are independent of the source groups used for permissions.
  config.push(
    {key:'drama', module:'drama_synthesis', items:[feature('tasks'), feature('screenshots', {module:'cover_synthesis'})]},
    {key:'voiceover', module:'voiceover_drama_tasks', items:[feature('voiceoverTasks')]},
    {key:'social_reports', module:'social_analytics', items:[
      feature('socialAnalytics', {order:10}), feature('moboreelsReport', {module:'moboreels_report', order:65})
    ]},
    {key:'drama_reports', items:[
      feature('dramaAdCopy', {module:'drama_ad_copy'}), feature('netshortReport', {module:'netshort_report', order:110})
    ]}
  );
  const menus = await editor.catalog(admin);
  const start = menus.findIndex(g => g.key === 'social_reports');
  const groups = Array.from(menus.slice(start, start + 7), g => [g.label, Array.from(g.items, i => i.key)]);
  assert.equal(groups[3][0], '剧库与选剧');
  groups.splice(3, 1);
  assert.deepEqual(groups, [
    ['社媒运营报表', ['socialAnalytics','socialkitAnalytics']],
    ['素材效果报表', ['xMaterialEffects','aiCutEffects']],
    ['合作方收益', ['moboreelsReport','netshortReport']],
    ['剧集与封面合成', ['tasks','screenshots']],
    ['视频剪辑', ['videoEditing','videoEditingAi','clipTemplates','clipBatches']],
    ['投放素材', ['dramaAdCopy','voiceoverTasks']]
  ]);
  const effects = preview(null, {x_material_effects:true});
  assert.match(effects, /data-quick-nav-key="xMaterialEffects"/);
  assert.doesNotMatch(effects, /aiCutEffects|合作方收益|投放素材/);
  assert.match(preview(null, {x_material_effects:true, moboreels_report:true}), /data-quick-nav-key="aiCutEffects"/);
  const copy = preview(null, {drama_ad_copy:true});
  assert.match(copy, /data-quick-nav-key="dramaAdCopy"/);
  assert.doesNotMatch(copy, /voiceoverTasks|社媒运营报表/);
  assert.doesNotMatch(preview(null, {cover_synthesis:true}), /data-quick-nav-key="screenshots"/);
  console.log('PASS sidebar layout, registration changes, visibility and permissions');
})().catch(error => { console.error(error); process.exitCode = 1; });
