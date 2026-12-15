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
        self.inventory = [dict(material_id='8200234',status='available')]
        self.polls, self.runs, self.log, self.external = {}, [], [], []

    def route(self, route):
        req=route.request
        url=urlsplit(req.url)
        path=url.path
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
            return route.fulfill(json=self.api(suffix,data))
        if path.startswith('/') and path.count('/')==1 and (STATIC / path[1:]).is_file():
            return route.fulfill(path=STATIC / path[1:])
        return route.fulfill(status=404)

    def api(self, path, data):
        if path=='/channels':
            return dict(channels=CHANNELS)
        if path=='/templates':
            if data:
                t=dict(data, id=4, enabled=False, updated_at=TIMESTAMP, version=1)
                self.templates.insert(0,t)
                return dict(template=t)
            return dict(items=self.templates)
        if path.endswith(('/disable','/enable')):
            t=next(x for x in self.templates if x['id']==int(path.split('/')[2]))
            t.update(version=t['version']+1, enabled=path.endswith('/enable'))
            return dict(template=t)
        if path.endswith('/inventory'):
            self.inventory.extend(dict(material_id=i, status='available') for i in data.get('material_ids',[]))
            return dict(items=self.inventory)
        if path.startswith('/requests/'):
            return self.polls[path.split('/')[-1]]
        if path.endswith(('/preview','/run')):
            commit=path.endswith('/run')
            code='W9F3' if commit else 'DEMO'
            rows=[dict(channel_name=CHANNELS[int(cid)-1]['name'], language='en',
                       material_name='English · Cut 0'+cid, material_id=data.get('material_id',f'820023{cid}'),
                       code=code, title=f'【{code}】The Last Train Home',
                       description='🔍 【'+code+'】\n#Shorts #FromTheHeart',
                       drama_name='The Last Train Home',content_id='example101', source_duration_seconds=483,
                       status='review' if commit else 'pending', scheduled_at=data['publish_at'],
                       task_id='test-task' if commit else '', has_task=commit,
                       drama_metrics=dict(roas=56.3, spend=100),material_metrics=dict(x_views=3307))
                  for cid in data['channel_ids']]
            result=dict(template_id=3, template_name='英语 · 晚间追剧', version=2, rows=rows,
                        mode=data['mode'],total=len(rows), skipped=0,preview_hash='example-hash')
            if commit:
                result.update(id=10, created_at=TIMESTAMP, status='review', published=0, failed=0)
                self.runs.append(result)
            token=str(len(self.polls)+1)
            self.polls[token]=result
            return dict(pending=True, request_id=token)
        if path=='/runs':
            return dict(items=self.runs)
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
        page.locator(f'[data-action="{a}"]:visible').first.click()

    def shot(name):
        if out is not None:
            page.screenshot(path=out/(name+'.png'), animations='disabled', full_page=False)

    field=lambda k: page.locator(f'[name="{k}"]')
    at=lambda k: page.locator('#'+k)
    page.goto('http://localhost:38889/youtube-shorts.html')
    expect(at('list').locator('tbody tr')).to_have_count(3)
    expect(page.locator('[data-quick-nav-key=youtubeShorts]')).to_have_class('nav-item active')
    shot('01  模板列表')
    click('edit')
    expect(at('summary')).to_contain_text('4 条')
    expect(page.locator('[data-mark="5"]')).to_be_disabled()
    shot('02  模板设置')
    click('back')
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
    at('execute-form').locator('[type=submit]').click()
    expect(at('dialog-status')).to_contain_text('请勿重复操作')
    expect(at('preview')).to_contain_text('可执行 2 条')
    expect(at('preview')).to_contain_text('当前显示备用文案')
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
    assert fixture.log[-1]==('/runs/10/retry',dict(task_id='test-task',publish_at='2039-01-01T00:05:00Z'))
    row.update(status='failed',can_retry=True)
    at('dialog-body').locator('[data-action=detail]').click()
    click('retry')
    expect(at('retry-at')).to_have_count(0)
    at('proceed').click()
    expect(at('dialog-body').locator('[data-action=retry]')).to_have_count(0)
    expect(at('dialog-body')).to_contain_text('待执行')
    assert fixture.log[-1]==('/runs/10/retry',dict(task_id='test-task'))
    row.update(status='reserved',can_release=True)
    at('dialog-body').locator('[data-action=detail]').click()
    click('release')
    expect(at('confirm')).to_contain_text('不影响已创建的发布任务')
    at('cancel').click()
    assert not any(k.endswith('/release') for k,v in fixture.log)
    click('release')
    at('proceed').click()
    expect(at('dialog-body')).to_contain_text('已取消')
    assert fixture.log[-1]==('/runs/10/release',dict(task_id='test-task'))
    click('close')
    page.locator('[data-view=templates]').click()
    click('new')
    field('template_name').fill('创建草稿')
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
    assert cfg['channel_ids']==['1','2']
    assert cfg['material_rule']['x_visits_min']==10 and cfg['material_rule']['sort_by']=='x_visits'
    assert cfg['schedule']==dict(mode='random',daily_count=3,times=[])
    click('toggle')
    at('proceed').click()
    expect(at('list').locator('tbody tr').first).to_contain_text('已启用')
    page.set_viewport_size(dict(width=390,height=844))
    for action in (None,'edit'):
        if action:
            click(action)
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
    assert not fixture.external, fixture.external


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
            assert not errors, errors
        except Exception:
            print('Page errors:',errors, 'last requests:',fixture.log[-2:])
            raise
        finally:
            browser.close()
    print('Shorts browser fixture passed')
