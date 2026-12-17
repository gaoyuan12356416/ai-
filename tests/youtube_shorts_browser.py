"""Chromium smoke test with network requests routed exclusively to test fixtures."""
from pathlib import Path
import sys
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = '/api/youtube-auto-publish/shorts'
STATIC = Path(__file__).resolve().parents[1] / 'static'
CHANNELS = [dict(id=str(i), name=name, language=lang, language_label=label,
                 channel_id=f'UCExampleEnglishDrama{i:03d}', eligible=True)
            for i, (name, lang, label) in enumerate([
                ('Pocket Drama', 'en', '英语'), ('Stories Daily', 'en', '英语'),
                ('Drama de Hoy', 'es', '西班牙语'), ('Histoires en série', 'fr', '法语')], 1)]
CHANNELS.append(dict(id='5', channel_id='UCExampleCheckLanguage05', name='Drama Premiere',
                     language='', eligible=False, reason='授权待更新'))
CHANNELS.append(dict(id='6', channel_id='UCExampleUnsetLanguage06', name='Drama Studio',
                     language='', eligible=True))
TIMESTAMP = '2026-12-15T06:30:00Z'
CONFIG = dict(channel_ids=['1','2'], model='income', ai_copy='general', cover_mode='auto',
              drama_rule=dict(sort_by='roas', effect_channel='x', spend_min=30),
              material_rule=dict(sort_by='x_views', effect_channel='facebook'),
              schedule=dict(mode='fixed', times=['12:30','20:00'], daily_count=2))


class Fixture:
    def __init__(self):
        self.templates = [dict(id=3-i, name=name, config=config, enabled=i!=2,
                               version=2, updated_at=TIMESTAMP, notice=notice)
                          for i,(name,config,notice) in enumerate([
                              ('英语 · 晚间追剧', CONFIG, '已提交 2 条'),
                              ('西语 · 热门剧集', dict(CONFIG,channel_ids=['3'], model='rules',
                                   schedule=dict(mode='random', daily_count=3, times=[]),
                                   drama_rule=dict(sort_by='x_revenue',effect_channel='youtube'),
                                   material_rule=dict(sort_by='spend')), '已提交 1 条'),
                              ('法语 · 新剧测试', dict(CONFIG, channel_ids=['4'], cover_mode='review'),'')])]
        self.inventory = {3:[dict(material_id='8200234',status='available')]}
        self.polls, self.runs, self.log, self.external = {}, [], [], []
        self.history, self.writes = [], []
        self.reject_once = None

    def route(self, route):
        req=route.request
        url=urlsplit(req.url)
        path=url.path
        if req.method not in ('GET','HEAD'):
            self.writes.append((req.method,path,req.post_data_json))
        if url.netloc != 'localhost:38889':
            self.external.append(req.url)
            return route.abort()
        if path=='/api/ui/topbar':
            return route.fulfill(json=dict(authenticated=True,user=dict(name='模拟运营', is_admin=True, role='admin', tenant_key='demo')))
        if path=='/navigation.json':  # QuickNav's embedded defaults reflect the live YouTube group.
            return route.fulfill(status=404)
        if path.startswith(BASE+'/'):
            data=req.post_data_json if req.post_data else {}
            suffix=path[len(BASE):]
            self.log.append((suffix,data))
            if data and self.reject_once==suffix:
                self.reject_once=None
                return route.fulfill(json=dict(message='模拟保存失败'),status=422)
            return route.fulfill(json=self.api(suffix,data))
        if path.startswith('/') and path.count('/')==1 and (STATIC / path[1:]).is_file():
            return route.fulfill(path=STATIC / path[1:])
        return route.fulfill(status=404)

    def api(self, path, data):
        if path=='/channels':
            return dict(channels=CHANNELS)
        if path=='/templates':
            if data:
                t=dict(id=len(self.templates)+1, enabled=False, updated_at=TIMESTAMP, version=0)
                self.templates.insert(0,t)
                return self.api('/templates/'+str(t['id']),data)
            return dict(items=self.templates)
        if path.startswith('/templates/') and path.count('/')==2:
            t=next(x for x in self.templates if x['id']==int(path.split('/')[2]))
            t.update(name=data['name'],config=data['config'],version=t['version']+1)
            changes=self.api(path+'/inventory',dict(material_ids=data.get('material_ids',[])))
            return dict(template=t,added=changes['added'] if 'material_ids' in data else None)
        if path.endswith(('/disable','/enable')):
            t=next(x for x in self.templates if x['id']==int(path.split('/')[2]))
            t.update(version=t['version']+1, enabled=path.endswith('/enable'))
            return dict(template=t)
        if path.endswith('/inventory'):
            t=next(x for x in self.templates if x['id']==int(path.split('/')[2]))
            items=self.inventory.setdefault(t['id'],[])
            mids=data.get('material_ids',[])
            old=len(items)
            if data.get('action')=='remove':
                items[:]=[r for r in items if r['material_id'] not in mids or r['status']!='available']
            else:
                for mid in mids:
                    if not any(r['material_id']==mid for r in items):
                        items.append(dict(material_id=mid,status='published' if mid=='800' else 'available'))
            t.update(inventory_total=len(items),inventory_available=sum(r['status']=='available' for r in items))
            return dict(items=items,added=max(0,len(items)-old),removed=max(0,old-len(items)))
        if path.startswith('/requests/'):
            return self.polls[path.split('/')[-1]]
        if path.endswith('/publish-now'):
            t=next(x for x in self.templates if x['id']==int(path.split('/')[2]))
            return self.api(path.removesuffix('/publish-now')+'/run',dict(data,mode='template',publish_at='',channel_ids=t['config']['channel_ids']))
        if path.endswith(('/preview','/run')):
            commit=path.endswith('/run')
            code='W9F3' if commit else 'DEMO'
            rows=[dict(channel_name=CHANNELS[int(cid)-1]['name'], language='en',
                       material_name='English · Cut 0'+cid, material_id=data.get('material_id',f'820023{cid}'),
                       code=code, title=f'【{code}】👈The Key To Full Series Right Here!',
                       description='🔍 【'+code+'】\n\n💬 What would you do next?\n\n▶️ Watch the rest on DramaWave\n① Tap the channel picture.\n② Open the first link.\n③ Enter code '+code+'.\n\n#FromTheHeart',
                       drama_name='The Last Train Home',content_id='example101', source_duration_seconds=483,
                       status='review' if commit else 'pending', scheduled_at=data['publish_at'],
                       task_id='test-task' if commit else '', has_task=commit,
                       drama_metrics=dict(roas=56.3, spend=100),material_metrics=dict(x_views=3307))
                  for cid in data['channel_ids']]
            t=next(x for x in self.templates if x['id']==int(path.split('/')[2]))
            result=dict(template_id=t['id'], template_name=t['name'], version=t['version'], rows=rows,
                        mode=data['mode'],total=len(rows), skipped=0,preview_hash='example-hash')
            if data['mode']=='template' and t['config']['model']=='pool':
                result.update(mode='profile_pool')
            if commit:
                result.update(id=10, created_at=TIMESTAMP, status='review', published=0, failed=0)
                self.runs.append(result)
            token=str(len(self.polls)+1)
            self.polls[token]=result
            return dict(pending=True, request_id=token)
        if path=='/runs':
            return dict(items=self.runs+self.history)
        if path in ('/runs/10/retry','/runs/10/release'):
            batch=self.runs[-1]
            row=batch['rows'][0]
            status='pending' if path.endswith('/retry') else 'cancelled'
            row.update(status=status,reason='',can_retry=False,can_release=False,
                       scheduled_at=data.get('publish_at',row['scheduled_at']))
            batch.update(status=status,failed=0)
            return batch
        if path=='/runs/10':
            return self.runs[-1]
        raise AssertionError(path)


def check(page, fixture, out):
    page.set_default_timeout(6000)
    def click(a):
        if a in ('copy','records','serial','material','drama','execute'):
            page.locator('#list .more summary:visible').first.click()
        page.locator(f'[data-action="{a}"]:visible').first.click()

    def shot(name):
        if out is not None:
            page.screenshot(path=out/(name+'.png'), animations='disabled', full_page=False)

    field=lambda k: page.locator(f'[name="{k}"]')
    at=lambda k: page.locator('#'+k)
    editor_stock=at('edit-form').locator('[name=pool_ids],[name=material_ids],#editor-pool')
    automatic=page.get_by_role('radio',name='自动发布',exact=True)
    from_pool=page.get_by_role('radio',name='素材池发布',exact=True)
    # Keep previous batches separate from tasks created during this test.
    fixture.history=[dict(id=i,template_id=2,template_name='西语 · 热门剧集',version=2,
                          status=status,mode='template',created_at=TIMESTAMP,
                          total=1,published=int(status=='published'),failed=int(status=='failed'),skipped=0)
                     for i,status in enumerate(('published','review','failed','unknown'),1)]
    page.goto('http://localhost:38889/youtube-shorts.html')
    cards=at('list').locator('[data-template]')
    expect(cards).to_have_count(3)
    expect(cards.first.get_by_role('button',name='手动发布',exact=True)).to_be_visible()
    expect(cards.first.locator('.more [data-action=execute]')).to_be_hidden()
    expect(cards.first).to_contain_text('Pocket Drama')
    expect(at('totals').locator('[data-action=issues] strong')).to_have_text('3')
    expect(at('totals').locator('[data-action=active-plans] strong')).to_contain_text('7 条')
    expect(page.locator('[data-quick-nav-key=youtubeShorts]')).to_have_class('nav-item active')
    shot('01  模板列表')
    expect(at('density')).to_have_attribute('aria-pressed','true')
    expect(at('list').locator('thead')).to_contain_text('发布类型')
    expect(cards.first.locator('[data-name=发布类型]')).to_contain_text('自动发布')
    expect(cards.nth(1).locator('[data-name=发布类型]')).to_contain_text('模板规则')
    expect(cards.first.locator('.facts')).to_be_hidden()
    click('expand')
    expect(cards.first.locator('.facts')).to_be_visible()
    expect(cards.nth(1).locator('.facts')).to_be_hidden()
    click('density')
    expect(cards.nth(1).locator('.facts')).to_be_visible()
    click('density')

    # Searching by a secondary channel must find the card even if only the first name is shown.
    at('search').fill('stories daily')
    expect(cards).to_have_count(1)
    expect(cards).to_have_attribute('data-template','3')
    click('channels')
    channel_rows=at('dialog-body').locator('tbody tr')
    expect(channel_rows).to_have_count(2)
    expect(channel_rows).to_contain_text(['Pocket Drama','Stories Daily'])
    expect(at('dialog-body').locator('[data-action=link]')).to_have_count(2)
    click('close')
    at('search').fill(CHANNELS[2]['channel_id'])
    expect(cards).to_have_count(1)
    expect(cards).to_have_attribute('data-template','2')
    at('enabled').select_option('off')
    expect(cards).to_have_count(0)
    click('reset')
    expect(cards).to_have_count(3)
    click('status-filter')
    expect(cards).to_have_count(2)
    click('active-plans')
    expect(at('dialog-body').locator('tbody tr')).to_contain_text(['4 条','3 条'])
    click('close')
    click('reset')

    for category,total,example in [('ready',4,'Pocket Drama'),('language',1,'Drama Studio'),
                                   ('blocked',1,'Drama Premiere')]:
        legend=at('channel-stats').locator(f'[data-action=open-links][data-key="{category}"]')
        expect(legend.locator('b')).to_have_text(str(total))
        legend.click()
        expect(at('links')).to_be_visible()
        expect(at('directory').locator('tbody tr')).to_have_count(total)
        expect(at('directory')).to_contain_text(example)
        page.locator('[data-view=templates]').click()

    click('issues')
    expect(at('run-status')).to_have_value('attention')
    expect(at('history').locator('tbody tr')).to_have_count(3)
    expect(at('history').locator('tbody tr')).to_contain_text(['待审封面','失败','待核对'])
    click('reset-runs')
    expect(at('history').locator('tbody tr')).to_have_count(4)
    page.locator('[data-view=templates]').click()

    click('guide')
    demo=at('dialog').locator('.guide-demo')
    expect(demo).to_be_visible()
    steps=at('dialog').locator('[data-action=guide-step]')
    expect(steps).to_have_count(4)
    scenes=[('记住追剧码','DEMO'),('进入频道主页','点我的头像'),
            ('打开首条链接','在这里继续追剧'),('输入四位码','搜索短剧')]
    for index,(title,preview) in enumerate(scenes):
        step=at('dialog').locator(f'[data-action=guide-step][data-key="{index}"]')
        if index:
            step.click()
        expect(step).to_have_attribute('aria-pressed','true')
        expect(at('dialog').locator('[data-action=guide-step][aria-pressed=true]')).to_have_count(1)
        expect(step).to_contain_text(title)
        expect(demo.locator('#scene')).to_contain_text(preview)
    shot('05  引导演示')
    click('close')
    assert not fixture.writes, fixture.writes
    assert not fixture.runs and not fixture.polls

    click('edit')
    expect(page.get_by_label('视频标题示例')).to_have_value('【DEMO】👈The Key To Full Series Right Here!')
    expect(at('edit-form').locator('[name=caption_template], [data-action=macro]')).to_have_count(0)
    expect(at('summary')).to_contain_text('4 条')
    expect(automatic).to_be_checked()
    expect(field('model')).to_have_value('income')
    expect(field('model').locator('option')).to_have_count(2)
    expect(editor_stock).to_have_count(0)
    expect(page.locator('[data-mark="5"]')).to_be_disabled()
    shot('02  模板设置')
    click('back')
    # An existing rules template can move between types without losing the unsaved selection.
    cards.nth(1).locator('[data-action=edit]').click()
    expect(automatic).to_be_checked()
    expect(field('model')).to_have_value('rules')
    from_pool.check()
    expect(field('model')).to_be_disabled()
    expect(at('summary')).to_contain_text('素材池发布')
    expect(at('save-hint')).to_contain_text('已创建的任务不变')
    automatic.check()
    expect(field('model')).to_have_value('rules')
    expect(at('summary')).to_contain_text('模板规则')
    click('back')
    at('proceed').click()
    # The shortcut only changes the editor. Opening it must never save or enable the template.
    click('stock')
    click('edit-pool')
    expect(from_pool).to_be_checked()
    expect(editor_stock).to_have_count(0)
    click('back')
    at('proceed').click()
    assert not fixture.writes
    page.locator('[data-view=links]').click()
    expect(at('directory')).to_contain_text('https://ai.yingliangads.com/yt?af_adset_id=UCExampleEnglishDrama001')
    shot('03  频道主页链接')
    page.locator('[data-view=templates]').click()
    click('stock')
    field('material_ids').fill('123，456 789')
    at('add-stock').locator('[type=submit]').click()
    expect(at('stock-list')).to_contain_text('库存 4 条')
    click('pool')
    expect(field('mode')).to_have_value('pool')
    click('close')
    click('serial')
    expect(field('material_ids')).to_be_visible()
    expect(at('mode-hint')).to_contain_text('集序')
    click('close')
    click('drama')
    expect(field('content_ids')).to_be_visible()
    click('close')
    click('execute')
    expect(field('mode')).to_have_value('template')
    expect(field('mode').locator('option')).to_have_count(5)
    expect(field('mode')).to_be_hidden()
    page.locator('[data-mode=material]').click()
    expect(field('material_id')).to_be_visible()
    page.locator('[data-mode=template]').click()
    expect(field('material_id')).to_be_hidden()
    at('execute-form').locator('[type=submit]').click()
    expect(at('dialog-status')).to_contain_text('请勿重复操作')
    expect(at('preview')).to_contain_text('可执行 2 条')
    expect(at('preview')).to_contain_text('当前显示备用互动问题')
    expect(at('preview')).to_contain_text('【DEMO】👈The Key To Full Series Right Here!')
    shot('04  发布前预演')
    field('when').select_option('at')
    expect(at('preview')).to_be_hidden()
    click('close')
    click('material')
    field('material_id').fill('987654')
    at('pick-scope').locator('summary').click()
    page.locator('[data-mark="2"]').uncheck()
    field('when').select_option('at')
    field('publish_at').fill('2038-01-01T18:00')
    at('execute-form').locator('[type=submit]').click()
    expect(at('preview')).to_contain_text('可执行 1 条')
    at('run-now').click()
    at('cancel').click()
    assert not fixture.runs
    at('run-now').click()
    at('proceed').click()
    expect(at('dialog-title')).to_contain_text('批次 #10')
    assert len(fixture.runs)==1
    data=next(v for k,v in fixture.log if k.endswith('/run'))
    assert data['channel_ids']==['1'] and data['material_id']=='987654'
    assert data['publish_at']=='2038-01-01T10:00:00Z'
    assert data['preview_hash']=='example-hash' and data['operation_id']
    click('close')
    click('records')
    expect(at('history').locator('tbody tr')).to_have_count(1)
    expect(at('history')).to_contain_text('英语 · 晚间追剧')
    click('detail')
    expect(at('dialog-body')).to_contain_text('W9F3')
    expect(at('dialog-body').locator('a')).to_have_attribute('href','/youtube-publish.html?task_id=test-task')
    expect(at('dialog-body').locator('[data-action=release]')).to_have_count(0)
    batch=fixture.runs[-1]
    batch.update(status='failed', failed=1)
    row=batch['rows'][0]
    row.update(has_task=False,status='failed',scheduled_at='2001-04-03T08:00:00Z',
               can_retry=True, can_release=True, reason='已错过预约时间')
    at('dialog-body').locator('[data-action=detail]').click()
    expect(at('dialog-body')).to_contain_text('已错过预约时间')
    click('retry')
    at('proceed').click()
    expect(at('confirm')).to_be_visible()
    at('retry-at').fill('2020-01-01T08:00')
    at('proceed').click()
    expect(at('confirm')).to_be_visible()
    assert not any(k.endswith('/retry') for k,v in fixture.log)
    at('retry-at').fill('2039-01-01T08:05')
    at('proceed').click()
    expect(at('dialog-body').locator('[data-action=retry]')).to_have_count(0)
    expect(at('dialog-body')).to_contain_text('待执行')
    assert fixture.writes[-1]==('POST',BASE+'/runs/10/retry',dict(task_id='test-task',publish_at='2039-01-01T00:05:00Z'))
    row.update(status='failed',can_retry=True)
    at('dialog-body').locator('[data-action=detail]').click()
    click('retry')
    expect(at('retry-at')).to_have_count(0)
    at('proceed').click()
    expect(at('dialog-body').locator('[data-action=retry]')).to_have_count(0)
    expect(at('dialog-body')).to_contain_text('待执行')
    assert fixture.writes[-1]==('POST',BASE+'/runs/10/retry',dict(task_id='test-task'))
    row.update(status='reserved',can_release=True)
    at('dialog-body').locator('[data-action=detail]').click()
    click('release')
    expect(at('confirm')).to_contain_text('不影响已创建的发布任务')
    at('cancel').click()
    assert not any(k.endswith('/release') for k,v in fixture.log)
    click('release')
    at('proceed').click()
    expect(at('dialog-body')).to_contain_text('已取消')
    assert fixture.writes[-1]==('POST',BASE+'/runs/10/release',dict(task_id='test-task'))
    click('close')
    page.locator('[data-view=templates]').click()
    click('new')
    field('template_name').fill('创建草稿')
    expect(automatic).to_be_checked()
    field('model').select_option('rules')
    page.locator('#edit-form [data-language]').select_option('en')
    page.locator('[data-select=add]').click()
    field('schedule').select_option('random')
    field('daily_count').fill('3')
    field('material_effect_channel').select_option('youtube')
    assert field('material_sort_by').locator('option[value=x_views]').evaluate('x=>x.disabled && x.hidden')
    field('material_sort_by').select_option('x_visits')
    page.locator('[data-level=material] summary').click()
    field('material_x_visits_min').fill('10')
    at('edit-form').locator('[type=submit]').click()
    expect(at('list')).to_contain_text('创建草稿')
    cfg=fixture.templates[0]['config']
    assert cfg['model']=='rules'
    assert cfg['channel_ids']==['1','2']
    assert cfg['material_rule']['x_visits_min']==10 and cfg['material_rule']['sort_by']=='x_visits'
    assert cfg['schedule']==dict(mode='random',daily_count=3,times=[])
    click('toggle')
    at('proceed').click()
    expect(at('list').locator('[data-template="4"]')).to_contain_text('已启用')
    assert 'material_ids' not in next(data for path,data in fixture.log if path=='/templates' and data)
    click('new')
    field('template_name').fill('英语追剧频道')
    page.locator('#edit-form [data-language]').select_option('en')
    page.locator('[data-select=add]').click()
    from_pool.check()
    expect(at('summary')).to_contain_text('素材池发布')
    expect(field('model')).to_be_hidden()
    expect(at('save-hint')).to_contain_text('启用后才会到点')
    expect(at('pool-timing')).to_be_visible()
    expect(editor_stock).to_have_count(0)
    expect(at('save-hint')).to_contain_text('保存后在列表点击「添加素材」')
    page.evaluate('window.scrollTo(0,0)')
    expect(page.locator('.toast')).to_have_count(0)
    shot('pool-editor')
    fixture.reject_once='/templates'
    at('edit-form').locator('[type=submit]').click()
    expect(at('save-error')).to_contain_text('模拟保存失败')
    expect(from_pool).to_be_checked()
    at('edit-form').locator('[type=submit]').click()
    card=at('list').locator('[data-template="5"]')
    expect(card.locator('[data-name=发布类型]')).to_contain_text('素材池发布')
    expect(card).to_contain_text('已停用')
    expect(card).to_contain_text('可用 0 条 · 共 0 条')
    payload=fixture.writes[-1][2]
    assert payload['config']['model']=='pool' and 'material_ids' not in payload['config']
    assert 'material_ids' not in payload
    assert payload['config']['schedule']['mode']=='fixed'
    # Repeated batches share the dialog but never save the template or enable it.
    previous=list(fixture.inventory[3])
    version=fixture.templates[0]['version']
    writes=len(fixture.writes)
    card.get_by_role('button',name='添加素材',exact=True).click()
    expect(at('dialog-title')).to_contain_text('添加素材 · 英语追剧频道')
    expect(at('stock-count')).to_have_text('库存 0 条 · 可用 0 条')
    entry=at('stock-ids')
    add=at('add-stock').locator('[type=submit]')
    expect(entry).to_be_focused()
    for invalid,hint in [('001 201 invalid','格式错误'),(' '.join(map(str,range(1,1002))),'最多添加 1000')]:
        entry.fill(invalid)
        expect(at('stock-feedback')).to_contain_text(hint)
        expect(add).to_be_disabled()
        entry.press('Control+Enter')
        assert len(fixture.writes)==writes
    entry.fill('8200231，8200232\n8200231 800')
    expect(at('stock-feedback')).to_contain_text('已去重 1 个')
    add.click()
    expect(at('stock-count')).to_have_text('库存 3 条 · 可用 2 条')
    expect(at('stock-feedback')).to_contain_text('本次新增 3 条')
    expect(entry).to_have_value('')
    expect(entry).to_be_focused()
    expect(add).to_be_disabled()
    entry.fill('8200232 8200233')
    entry.press('Control+Enter')
    expect(at('stock-count')).to_have_text('库存 4 条 · 可用 3 条')
    expect(at('stock-feedback')).to_contain_text('本次新增 1 条，跳过已有 1 条')
    expect(entry).to_have_value('')
    expect(entry).to_be_focused()
    expect(card).to_contain_text('可用 3 条 · 共 4 条')
    assert fixture.writes[writes:]==[
        ('POST',BASE+'/templates/5/inventory',dict(material_ids=['8200231','8200232','800'])),
        ('POST',BASE+'/templates/5/inventory',dict(material_ids=['8200232','8200233']))]
    assert fixture.inventory[3]==previous and fixture.templates[0]['version']==version
    assert not fixture.templates[0]['enabled']
    expect(page.locator('.toast')).to_have_count(0)
    shot('pool-batches')
    click('close')
    click('edit')
    expect(from_pool).to_be_checked()
    expect(editor_stock).to_have_count(0)
    field('schedule').select_option('random')
    at('edit-form').locator('[type=submit]').click()
    expect(card).to_contain_text('可用 3 条 · 共 4 条')
    assert fixture.writes[-1][1]==BASE+'/templates/5'
    assert 'material_ids' not in fixture.writes[-1][2]
    assert fixture.templates[0]['config']['schedule']['mode']=='random'
    click('toggle')
    expect(at('confirm-text')).to_contain_text('素材池发布')
    expect(at('confirm-text')).to_contain_text('每天到排期时间再选材')
    at('cancel').click()
    click('copy')
    expect(from_pool).to_be_checked()
    expect(at('save-hint')).to_contain_text('副本不复制库存')
    expect(editor_stock).to_have_count(0)
    click('back')
    expect(page.locator('.toast')).to_have_count(0)
    shot('pool-card')
    click('stock')
    expect(at('stock-list')).to_contain_text('库存 4 条')
    expect(at('stock-table').locator('input')).to_have_count(3)
    at('stock-filter').select_option('used')
    expect(at('stock-table')).to_contain_text('800')
    expect(at('stock-table').locator('input')).to_have_count(0)
    at('stock-filter').select_option('available')
    at('stock-search').fill('8200233')
    at('stock-table').locator('input').check()
    at('stock-remove').click()
    at('cancel').click()
    expect(at('stock-table').locator('input')).to_be_checked()
    at('stock-remove').click()
    at('proceed').click()
    expect(at('stock-list')).to_contain_text('库存 3 条 · 可用 2 条')
    assert fixture.writes[-1][2]==dict(action='remove',material_ids=['8200233'])
    field('material_ids').fill('8200231；8200234 8200234')
    fixture.reject_once='/templates/5/inventory'
    at('add-stock').locator('[type=submit]').click()
    expect(at('stock-feedback')).to_contain_text('模拟保存失败')
    expect(entry).to_be_focused()
    expect(field('material_ids')).to_have_value('8200231；8200234 8200234')
    at('add-stock').locator('[type=submit]').click()
    expect(at('add-stock')).to_contain_text('本次新增 1 条，跳过已有 1 条')
    expect(at('stock-list')).to_contain_text('库存 4 条 · 可用 3 条')
    expect(page.locator('.toast')).to_have_count(0)
    shot('pool-dialog')
    click('pool')
    expect(field('mode')).to_have_value('template')
    expect(at('mode-hint')).to_contain_text('只从本模板素材池')
    at('execute-form').locator('[type=submit]').click()
    expect(at('preview')).to_contain_text('素材池发布 · 频道画像')
    assert fixture.writes[-1][1]==BASE+'/templates/5/preview'
    assert fixture.writes[-1][2]['mode']=='template'
    assert len(fixture.runs)==1
    click('close')
    # The scheduler starts preparation at the slot. This is not the public release timestamp.
    batch=fixture.runs[-1]
    batch.update(template_id=5,template_name='英语追剧频道',mode='profile_pool',status='pending')
    batch['rows'][0].update(status='pending',scheduled_at='',pool_trigger_at=TIMESTAMP)
    click('records')
    at('run-mode').select_option('profile_pool')
    expect(at('history')).to_contain_text('素材池发布 · 频道画像')
    click('detail')
    expect(at('dialog-body')).to_contain_text('素材池发布 · 频道画像')
    expect(at('dialog-body')).to_contain_text('尽快公开')
    expect(at('dialog-body')).to_contain_text('计划选材 12/15 14:30')
    click('close')
    page.locator('[data-view=templates]').click()
    page.set_viewport_size(dict(width=390,height=844))
    click('stock')
    expect(at('stock-count')).to_be_visible()
    assert at('dialog').evaluate('d=>d.scrollWidth<=d.clientWidth')
    shot('pool-dialog-mobile')
    click('close')
    for action in (None,'edit'):
        if action:
            click(action)
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    expect(from_pool).to_be_checked()
    shot('pool-type-mobile')
    automatic.check()
    expect(field('model')).to_be_visible()
    expect(editor_stock).to_have_count(0)
    at('edit-form').locator('[type=submit]').click()
    expect(card.locator('[data-name=发布类型]')).to_contain_text('自动发布')
    expect(card).to_contain_text('可用 3 条 · 共 4 条')
    assert fixture.templates[0]['config']['model']=='income'
    assert 'material_ids' not in fixture.writes[-1][2]
    assert not fixture.templates[0]['enabled']
    assert not fixture.external, fixture.external


def check_manual(page,fixture,out):
    """The primary action posts exactly one batch. A fresh preview stays behind More."""
    at=page.locator
    t=fixture.templates[0]
    t.update(name='素材池发布',version=6,enabled=False,inventory_available=1,inventory_total=1,
             config=dict(CONFIG,model='pool',channel_ids=['1']))
    page.set_viewport_size(dict(width=1536,height=990))
    page.reload()
    row=at('#list [data-template="3"]')
    publish=row.get_by_role('button',name='手动发布',exact=True)
    expect(publish).to_be_visible()
    if out:
        page.screenshot(path=out/'manual-list.png')
    for entry in (t,fixture.templates[1]):
        tid=entry['id']
        target=at(f'#list [data-template="{tid}"]')
        original=(entry['version'],entry['enabled'],entry['config']['schedule'].copy())
        n=len(fixture.writes)
        ctrl=target.locator('[data-action=publish-now]')
        ctrl.dblclick()
        expect(ctrl).to_be_disabled()
        expect(target).to_contain_text('后台处理中')
        expect(at('dialog[open],.toast')).to_have_count(0)
        if tid==3:
            if out:
                page.screenshot(path=out/'background.png')
            expect(at('#list [data-template="2"] [data-action=publish-now]')).to_be_enabled()
            target.locator('[data-action=stock]').click()
            expect(at('#stock-count')).to_be_visible()
        expect(target).to_contain_text('已创建 1 条任务，跳过 0 个频道',timeout=8000)
        expect(ctrl).to_be_enabled()
        if tid==3:
            expect(at('#stock-count')).to_be_visible()
            at('#dialog [data-action=close]').click()
        expect(at('dialog[open],.toast')).to_have_count(0)
        send,=fixture.writes[n:]
        assert send[:2]==('POST',BASE+f'/templates/{tid}/publish-now')
        assert send[2]['operation_id'] and send[2]==dict(version=entry['version'],operation_id=send[2]['operation_id'])
        assert original==(entry['version'],entry['enabled'],entry['config']['schedule'])
    assert len(fixture.runs)==2 and fixture.runs[0]['mode']=='profile_pool'
    assert len({d['operation_id'] for _,url,d in fixture.writes if url.endswith('/publish-now')})==2
    # Reopening the page only observes a pending submission, never resubmits it.
    n=len(fixture.writes)
    t['pending_publish']='skip'
    fixture.polls['skip']=dict(status='skipped',skipped=1,reason='素材池为空')
    page.reload()
    expect(publish).to_be_disabled()
    expect(row).to_contain_text('素材池为空')
    expect(publish).to_be_enabled()
    del t['pending_publish']
    assert len(fixture.writes)==n
    run=BASE+'/templates/3/publish-now'
    page.route('**'+run,lambda route:route.fulfill(status=409,json=dict(error='preview_changed',message='候选变化')),times=1)
    publish.click()
    expect(row).to_contain_text('本次未创建任务')
    page.route('**'+run,lambda route:route.abort(),times=1)
    publish.click()
    expect(row).to_contain_text('避免重复发布')
    expect(at('dialog[open],.toast')).to_have_count(0)
    assert len(fixture.runs)==2 and not fixture.external


if __name__=='__main__':
    out=Path(sys.argv[1]) if len(sys.argv)>1 else None
    if out:
        out.mkdir(exist_ok=True, parents=True)
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True)
        page=browser.new_page(viewport=dict(width=1536,height=990),locale='zh-CN',timezone_id='Asia/Shanghai')
        errors=[]
        fixture=Fixture()
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.route('**/*', fixture.route)
        try:
            check(page,fixture,out)
            page.unroute('**/*')
            fixture=Fixture()
            page.route('**/*',fixture.route)
            check_manual(page,fixture,out)
            assert not errors, errors
        except Exception:
            print('Page errors:',errors, 'last requests:',fixture.log[-2:])
            raise
        finally:
            browser.close()
    print('Shorts browser fixture passed')
