"""Exercise both template editors through the real local API on a temporary database."""
import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'features'), str(ROOT)]
from clip_batches import recut_publish as pub
from clip_batches.api import api
from clip_batches.sources import Sources
from clip_batches.store import Store
from ai_video_editing.runtime import Fault


def run(browser, width):
    with tempfile.TemporaryDirectory() as tmp, patch.object(pub,'templates') as templates:
        page = browser.new_page(viewport={"width":width,"height":900})
        page.set_default_timeout(5500)
        errors, writes = [], []
        page.on("pageerror",lambda e:errors.append(str(e)))
        actor=dict(user_id="u",tenant_key="t",name='editor',admin=False)
        src = Sources(SimpleNamespace(platform=SimpleNamespace(DB_NAME="fake")))
        src.products=lambda a:[dict(id=2373,catalog="moboreels",name="MoboShort"),
                               dict(id=3214,catalog="dramawave",name="DramaWave")]
        store=Store(Path(tmp)/'db',src)
        def destinations(platform,who,lane,**kw):
            return [dict(id='55',name=lane+' destination',version=versions[lane],capacity=1,
                         minimum=60,maximum=130,active=False,limits=[])]
        templates.side_effect=destinations
        versions=dict(fb=1,x=2,tt=3)
        for product in src.products(actor):
            store.save(actor,dict(name=product['name']+' · 每日亲密戏前置',product_id=product['id'],
                catalog=product['catalog'],free_only=product['id']==2373,style="dw_romance",mode="independent",
                languages=[],intake="auto",distribution="total",enabled=True,max_materials=3,default_count=1,
                min_seconds=60,max_seconds=130,destination_versions=versions,
                recut=dict(source="romance_catalog",time="09:20",scheduled=True,
                           targets=[dict(channel=k,template="55") for k in ('x','fb')])))
        versions['fb']=2
        def route(r):
            path=urlsplit(r.request.url).path
            if path=='/api/ui/topbar':
                return r.fulfill(json=dict(authenticated=True,user=dict(actor,permissions=dict(video_editing=True))))
            if path.startswith('/api/clip-batches/'):
                data = {} if r.request.method=='GET' else r.request.post_data_json
                try:
                    result=api(store,actor,r.request.method,path[len('/api/clip-batches'):],data)
                except Fault as exc:
                    errors.append(exc.message)
                    return r.fulfill(status=exc.status,json=dict(message=exc.message))
                if data:
                    writes.append(result)
                return r.fulfill(json=result)
            if path[1:] in ("clip-batches.html","clip-batches.css","clip-batches.js",
                           "quick-nav.js","navigation.json","ui-topbar.css","ui-topbar.js"):
                return r.fulfill(path=str(ROOT/'static'/path[1:]))
            return r.abort()
        page.route("**/*",route)
        page.goto("https://test.invalid/clip-batches.html#templates")
        expect(page.locator('.card')).to_have_count(2)
        dialog=page.locator('#romanceEditor')
        row=page.locator('.card').filter(has_text='MoboShort')
        row.locator('[data-action=edit]').click()
        expect(page.locator('#romanceProduct')).to_have_value('2373')
        expect(page.locator('#romanceEpisodes')).to_be_disabled()
        page.select_option('#romanceProduct','3214')
        expect(page.locator('#romanceEpisodes')).to_be_enabled()
        expect(page.locator('#romancePublish input:checked')).to_have_count(0)
        expect(page.locator('#romanceSave')).to_have_text('保存并仅入库')
        page.click('#romanceEditor [data-close]')
        assert not writes
        for i,product in enumerate(['MoboShort','DramaWave']):
            row=page.locator('.card').filter(has_text=product)
            row.locator('[data-action=edit]').click()
            expect(dialog).to_be_visible()
            expect(page.locator('#romanceTotal')).to_have_value("3")
            expect(page.locator('#romanceTime')).to_have_value("09:20")
            expect(page.locator('#romanceChanges')).to_contain_text("v1")
            expect(page.locator('#romanceDest-x-55')).to_be_checked()
            assert dialog.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
            page.fill('#romanceTotal','5')
            page.fill('#romanceCopies','2')
            page.fill('#romanceTime','11:25')
            page.click('#romanceTiming [data-plus]')
            page.locator('#romanceTiming input[type=time]').last.fill('18:30')
            page.locator('#romanceTiming [data-day]').first.uncheck()
            page.locator('#romanceLanguages [data-lang=en]').click()
            page.locator('#romanceLane-fb').uncheck()
            if i:
                page.locator('#romanceLane-tt').check()
                page.locator('#romanceDest-tt-55').check()
            else:
                expect(page.locator('#romanceLane-tt')).to_have_count(0)
            expect(page.locator('#romanceChanges')).to_be_hidden()
            page.click('#romanceSave')
            expect(dialog).not_to_be_visible()
            expect(row).to_contain_text('每次 5 条')
            result=writes[-1]
            assert result['version']==2 and result['languages']==['en']
            assert result['intake']=='auto' and result['recut']['source']=='romance_catalog'
            assert result['recut']['times']==['11:25','18:30'] and result['recut']['weekdays']==[2,3,4,5,6,7]
            assert result['max_materials']==5 and result['recut']['copies']==2
            if i:
                assert set(result['destinations'])=={'x:55','tt:55'}
            else:
                assert result['recut']['channel']=='x' and result['destination']['version']==2
            row.locator('[data-action=plan]').click()
            expect(page.locator('#romanceTotal')).to_have_value("5")
            expect(page.locator('#romanceCopies')).to_have_value("2")
            expect(page.locator('#romanceDest-x-55')).to_be_checked()
            expect(page.locator('#romanceLane-fb')).not_to_be_checked()
            page.select_option('#romanceScheduleMode','random')
            page.fill('#romanceRuns','4')
            page.click('#romanceClear')
            page.click('#romanceSave')
            expect(dialog).not_to_be_visible()
            expect(row).to_contain_text('仅入库')
            assert writes[-1]['recut']['runs_per_day']==4 and not writes[-1]['recut']['channel']
            assert not writes[-1].get('destinations') and not writes[-1].get('destination')
            row.locator('[data-action=copy]').click()
            expect(page.locator('#romanceSchedule')).not_to_be_checked()
            page.click('#romanceEditor .close')
        assert len(writes)==4 and not errors,errors
        src.products=lambda a:[dict(id=i,catalog=cat,name=name) for i,cat,name in [
            (2373,'moboreels','MoboShort'),(3214,'dramawave','DramaWave'),(1479,'dramawave','DW'),
            (3360,'moboreels','MoboReels'),(3642,'moboreels','社媒moboreel'),(3731,'netshort','麦芽社媒素材')]]
        page.reload()
        row=page.locator('.card').filter(has_text='MoboShort')
        row.locator('[data-action=edit]').click()
        expect(page.locator('#romanceProduct option')).to_have_count(7)
        page.fill('#romanceName','产品切换 A')
        for pid in ('3360','3642','1479','3214'):
            page.select_option('#romanceProduct',pid)
            expect(page.locator('#romanceEpisodes')).to_be_enabled()
            expect(page.locator('#romanceLane-tt')).to_have_count(int(pid in ('1479','3214')))
        page.select_option('#romanceEpisodes','all')
        page.locator('#romanceLane-tt').check()
        page.locator('#romanceDest-tt-55').check()
        page.click('#romanceSave')
        expect(dialog).not_to_be_visible()
        assert (writes[-1]['product_id'],writes[-1]['catalog'],writes[-1]['free_only'])==(3214,'dramawave',False)
        assert writes[-1]['recut']['channel']=='tt' and writes[-1]['max_materials']==5
        row=page.locator('.card').filter(has_text='产品切换 A')
        row.locator('[data-action=edit]').click()
        expect(page.locator('#romanceProduct')).to_have_value('3214')
        expect(page.locator('#romanceDest-tt-55')).to_be_checked()
        page.select_option('#romanceProduct','3731')
        expect(page.locator('#romanceLane-tt')).to_have_count(0)
        expect(page.locator('#romancePublish input:checked')).to_have_count(0)
        expect(page.locator('#romanceEpisodes')).to_be_disabled()
        expect(page.locator('#romanceEpisodes')).to_have_value('free')
        assert dialog.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
        page.click('#romanceSave')
        expect(dialog).not_to_be_visible()
        assert writes[-1]['catalog']=='netshort' and writes[-1]['free_only'] and not writes[-1].get('destination')
        assert writes[-1]['recut']['source']=='romance_catalog' and writes[-1]['recut']['runs_per_day']==4
        row.locator('[data-action=copy]').click()
        expect(page.locator('#romanceProduct')).to_have_value('3731')
        page.select_option('#romanceProduct','3642')
        page.click('#romanceSave')
        expect(dialog).not_to_be_visible()
        assert writes[-1]['product_id']==3642 and writes[-1]['catalog']=='moboreels'
        assert writes[-1]['id']!=writes[-2]['id'] and not writes[-1]['recut']['scheduled']
        assert len(writes)==7 and not errors,errors
        print('Products, catalogs, targets, timing, copy, cancellation and reopen checked',width)
        page.close()


if __name__=='__main__':
    with sync_playwright() as pw:
        browser=pw.chromium.launch(channel="chrome",headless=True)
        try:
            for width in (1440,390):
                run(browser,width)
        finally:
            browser.close()
