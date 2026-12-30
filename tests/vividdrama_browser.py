"""Local Chromium / OPFS smoke test. No external services, credentials or real video."""
import argparse
import csv
import hashlib
import json
import re
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs,urlsplit

from playwright.sync_api import sync_playwright, expect

ROOT=Path(__file__).resolve().parents[1]/"static"
TITLES=["Dinner Is Served, I'm Bleeding","A Mafia Godmother Is Never the Family's Sacrifice!",
        "Sorry, Luxury Queen Isn’t Your Nanny Now","I Choose To Save My Daughter, Not His Dynasty!",
        "The Useless Daughter Is a Top Michelin Chef!"]
CAT=[]
EP={}
for i,(cid,count) in enumerate([(414,19),(425,21),(428,20),(429,24),(436,21)]):
    app_id=3628 if cid==428 else 3620
    items=[dict(id=f"{cid*100+n:032x}",number=n,filename=f"original_{cid}_{n:03d}.mp4",version="1",cid=str(cid),app_id=app_id)
           for n in range(1,count+1)]
    EP.update({e["id"]:e for e in items})
    CAT.append(dict(cid=str(cid),app_id=app_id,key=str(cid),cover="/poster/"+str(i),language="en",
                    series=str(cid),name=TITLES[i],count=count,episodes=items,
                    description="A surprise invitation to dinner brings a chef home after years abroad. "
                    "When the family business is threatened, she has one night to decide who she can trust.",
                    created="2026-12-17 00:00:00",updated="2026-12-18 00:00:00"))
requests=[]
export_calls=[]
export_mode=""
lock=threading.Lock()
busy=set()
peak=[0,0]
fail=set()
outage=threading.Event()
class Site(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def reply(self,body,mime,status=200,extra=None):
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        for k,v in (extra or {}).items():self.send_header(k,v)
        self.end_headers()
        if self.command=="HEAD":return
        try:
            if self.path.startswith("/movie"):
                for pos in range(0,len(body),262144):
                    self.wfile.write(body[pos:pos+262144])
                    time.sleep(.013)
            else:self.wfile.write(body)
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):pass
    def handle_test(self):
        u=urlsplit(self.path)
        key=u.path.split("/")[-1]
        if u.path.startswith("/fixture/"):
            return self.reply(SAMPLE,"video/mp4")
        if u.path.startswith("/movie/"):
            number=EP[key]["number"]
            data=BIG if number in (1,2,3,5,6,7) else SAMPLE
            extra={"Accept-Ranges":"bytes","ETag":'"v1"'}
            if self.command=="HEAD":return self.reply(data,"video/mp4",extra=extra)
            extent=self.headers.get("Range")
            with lock:
                requests.append((key,extent))
                if number==5 and key not in fail:
                    fail.add(key);return self.reply(b'busy','text/plain',503)
            if number==8:return self.reply(b"#EXTM3U\n" + b"X"*60,"video/mp4")
            if number==9:return self.reply(b'Denied','text/plain',403)
            if extent and number!=3:
                left,right=re.fullmatch(r"bytes=(\d+)-(\d*)",extent).groups()
                start,end=int(left),int(right) if right else len(data)-1
                if number==7 and start>0 and outage.is_set():
                    return self.reply(b"unavailable","text/plain",503)
                extra["Content-Range"]=f"bytes {start}-{end}/{len(data)}"
                with lock:
                    busy.add((key,start))
                    peak[0]=max(peak[0],len(set(k for k,_ in busy)))
                    peak[1]=max(peak[1],sum(k==key for k,_ in busy))
                try:return self.reply(data[start:end+1],"video/mp4",206,extra)
                finally:
                    with lock:busy.discard((key,start))
            return self.reply(data,"video/mp4",extra=extra)
        if u.path.startswith("/poster/"):
            colors=["#275363","#543744","#475876","#885741","#395c52"]
            svg=('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 270 480"><rect width="270" height="480" fill="'+colors[int(key)]+
                 '"/><circle cx="133" cy="190" r="78" fill="#f7cc8b"/><path d="M0 272l90-91 125 131 55-40v208H0Z" fill="#111c39"/></svg>')
            return self.reply(svg.encode(),"image/svg+xml")
        if u.path=="/api/ui/topbar":
            result=dict(enabled=True,authenticated=True,user=dict(name="测试剪辑",permissions={"vividdrama_library":True}))
        elif u.path=="/api/vividdrama/catalog":result=dict(items=CAT,as_of=int(time.time()))
        elif u.path in ("/api/vividdrama/sources","/api/vividdrama/export"):
            ids=parse_qs(u.query)["ids"][0].split(",")
            if export_mode:
                assert u.path=="/api/vividdrama/export"
                export_calls.append(ids)
                if len(ids)>64:return self.reply(b"{}","application/json",400)
                if export_mode=="revoked" and len(ids)<64:return self.reply(b"{}","application/json",403)
                if export_mode=="partial":ids=ids[1:]
                result=dict(items=[dict(**EP[n],url=test_url(n)) for n in reversed(ids)])
                return self.reply(json.dumps(result).encode(),"application/json")
            result=dict(items=[dict(**EP[n],url="/movie/"+n) for n in ids])
        elif u.path=="/navigation.json":result=[dict(key="partner_libraries",label="合作方剧库",items=[])]
        elif re.fullmatch(r"(?:vividdrama-[a-z]+|quick-nav|ui-topbar)\.(js|css|html)",key):
            return self.reply((ROOT/key).read_bytes(),{"html":"text/html","css":"text/css","js":"application/javascript"}[key.split(".")[-1]])
        else:return self.reply(b"","text/plain",404)
        self.reply(json.dumps(result).encode(),"application/json")
    do_GET=do_HEAD=handle_test

def test_url(key):
    return "https://media.example/"+key+".mp4?asset=abc%2B1&v=123"

def export_doc(p,fmt):
    with p.expect_download(timeout=4500) as download:
        p.locator("#link"+fmt.title()).click()
    item=download.value
    assert item.suggested_filename.startswith("掌阅短剧库_")
    assert item.suggested_filename.endswith(".csv" if fmt=="csv" else ".txt")
    if fmt=="aria2":assert "aria2" in item.suggested_filename
    return item.path().read_bytes()

def expected_name(i,n):
    return f"{TITLES[i]}_{CAT[i]['cid']}_EP{n:03d}.mp4"

def check_names(p):
    samples=p.evaluate(r"""()=>{
        const dest=VividQueue.destination, ep={number:1000,id:"9".repeat(32)};
        const d={name:"剧名",cid:"0042",app_id:3620,language:"en",country:"US",audio:0};
        const many={...d,hasVariants:true,versions:new Map([[1000,2]])};
        return [
          dest(d,ep),dest({...d,name:'CON.剧/名:\n"测试"? '},{number:7}),
          dest({...d,name:"🎬剧名".repeat(100)},ep),
          dest(many,ep),dest({...many,language:"es"},ep),dest(many,{...ep,id:"8".repeat(32)}),
          dest({...many,app_id:3628},ep)
        ];
    }""")
    assert samples[0]["filename"]=="剧名_0042_EP1000.mp4"
    assert samples[1]["filename"].startswith("_CON.") and samples[1]["filename"].endswith("_0042_EP007.mp4")
    for path in samples:
        for part in path.values():
            assert 0<len(part.encode())<=255 and not re.search(r'[\\/:*?"<>|\x00-\x1f]',part)
    assert len({s["folder"] for s in samples[3:]})==4
    assert all(s["filename"]==samples[0]["filename"] for s in samples[3:])
    assert samples[2]["filename"].endswith("_0042_EP1000.mp4")

def check_aria2(document,paths):
    # Use the exported options against loopback only, never real media links.
    with tempfile.TemporaryDirectory() as tmp:
        root=Path(tmp)
        inputs=root/"list.txt"
        assert all(url.startswith("https://media.example/") for url in document.splitlines()[::4])
        inputs.write_bytes(document.replace("https://media.example/",f"http://127.0.0.1:{srv.server_port}/fixture/").encode())
        cmd=[opts.aria2c,"--no-conf","--no-proxy=127.0.0.1","--summary-interval=0","--console-log-level=warn",
             "--download-result=hide","-d",str(root),"-i",str(inputs)]
        result=subprocess.run(cmd,cwd=tmp,capture_output=True,timeout=45)
        assert result.returncode==0,(result.returncode,result.stdout[-1000:],result.stderr[-1000:])
        assert {f.relative_to(root).as_posix() for f in root.rglob("*.mp4")}==set(paths)
        assert all((root/path).read_bytes()==SAMPLE for path in paths)
        print("PASS aria2 loopback: 105 named files under their drama folders",flush=True)

def check_exports(p,folder):
    global export_mode
    find=p.locator
    export_mode="ok"
    expect(find("#exportLinks")).to_be_disabled()
    find("#checkAll").check()
    find("#addAll").click()
    expect(find("#summaryHint")).to_contain_text("剧名_剧ID_EP001.mp4")
    find("#exportLinks").click()
    expect(find("#linkScope")).to_contain_text("5 部剧 · 105 集")
    p.screenshot(path=folder/"links.png")
    txt=export_doc(p,"txt").decode("utf-8").splitlines()
    expected=[test_url(e["id"]) for d in CAT for e in d["episodes"]]
    assert txt==expected and [len(x) for x in export_calls]==[64,41]
    find("#linkDialog [data-close]").click()
    find("#review").click()
    names=[expected_name(i,e["number"]) for i,d in enumerate(CAT) for e in d["episodes"]]
    paths=[f"{d['name']}_{d['cid']}/"+expected_name(i,e["number"]) for i,d in enumerate(CAT) for e in d["episodes"]]
    assert find("#tasks .name small").all_text_contents()==names
    p.screenshot(path=folder/"names.png")
    find("#drawerBottom button",has_text="导出下载链接").click()
    rows=list(csv.reader(export_doc(p,"csv").decode("utf-8-sig").splitlines()))
    assert len(rows)==106 and all(len(row)==8 for row in rows)
    assert rows[0][-3:]==["原文件名","下载文件名","下载链接"]
    assert rows[1][0]==TITLES[0] and rows[1][5]=="original_414_001.mp4"
    assert [r[-2] for r in rows[1:]]==names
    assert [r[-1] for r in rows[1:]]==expected
    aria=export_doc(p,"aria2").decode()
    assert aria.splitlines()==[line for url,path in zip(expected,paths) for line in
                              (url,"  out="+path,"  auto-file-renaming=false","  allow-overwrite=false")]
    if opts.aria2c:check_aria2(aria,paths)
    export_mode="partial"
    partial=export_doc(p,"txt").decode().splitlines()
    assert partial==expected[1:64]+expected[65:]
    expect(find("#linkResult")).to_contain_text("2 集未导出")
    expect(find("#linkFailures li")).to_have_count(2)
    export_mode="revoked"
    files=[]
    def ondownload(item):files.append(item)
    p.on("download",ondownload)
    find("#linkTxt").click()
    expect(find("#linkResult")).to_contain_text("未导出。")
    p.remove_listener("download",ondownload)
    assert files==[] and not requests
    find("#linkDialog [data-close]").click()
    expect(find("#summary")).to_have_text("已选 5 部剧 · 105 集")
    find("#drawerActions button").first.click()
    find("#unmark").click()
    export_mode=""
    print("PASS TXT/CSV/aria2: 105 rows, two batches, partial batch and revoked access",flush=True)

def test(browser,folder):
    global export_mode
    p=browser.new_page(viewport={"width":1440,"height":900})
    errors=[]
    p.on("pageerror",lambda error:errors.append(str(error)))
    p.set_default_timeout(8500)
    p.add_init_script("window.showDirectoryPicker=async()=>navigator.storage.getDirectory()")
    p.goto(f"http://127.0.0.1:{srv.server_port}/vividdrama-library.html")
    find=p.locator
    try:
        find(".drama").first.wait_for()
    except Exception:
        print("Fixture startup failed:",errors,find("body").inner_text()[-350:],flush=True)
        raise
    expect(find(".drama")).to_have_count(5)
    expect(find("h1")).to_have_text("掌阅短剧库")
    expect(find("[data-quick-nav-key=vividDramaLibrary]")).to_be_visible()
    expect(find("[data-quick-nav-key=vividDramaLibrary]")).to_contain_text("掌阅短剧库")
    find("#toggleFilters").click()
    find("#appId").select_option("3628")
    expect(find(".drama")).to_have_count(1)
    expect(find("#metadata")).to_contain_text("来源 3628")
    expect(find("#title")).to_have_text(TITLES[2])
    find("#appId").select_option("3620")
    expect(find(".drama")).to_have_count(4)
    find("#reset").click()
    expect(find(".drama")).to_have_count(5)
    find("#toggleFilters").click()
    for w,h in [(1440,900),(1280,720),(1024,760),(390,844),(320,720)]:
        p.set_viewport_size({"width":w,"height":h})
        p.wait_for_timeout(100)
        assert p.evaluate("document.body.scrollWidth<=innerWidth"),w
        if w in (1440,1280,390):p.screenshot(path=folder/f"library-{w}.png",full_page=True)
    p.set_viewport_size({"width":1440,"height":900})
    p.set_default_timeout(15000)
    check_names(p)
    check_exports(p,folder)
    p.locator("#search").fill("chef home")
    expect(find(".drama")).to_have_count(5)
    find("#openIds").click()
    find("#idText").fill("414\n425\n436\n436\n999")
    find("#idApply").click()
    expect(find("#matchNote")).to_contain_text("未找到 999")
    find("#checkAll").check()
    find("#first").fill("5")
    find("#addFirst").click()
    find("#addFirst").click()
    expect(find("#summary")).to_have_text("已选 3 部剧 · 15 集")
    find("#addAll").click()
    expect(find("#summary")).to_have_text("已选 3 部剧 · 61 集")
    find("#review").click()
    find("#drawerActions button").first.click()
    find("#unmark").click()
    find("#reset").click()
    find("#toggleFilters").click()
    find("#minCount").fill("22")
    expect(find(".drama")).to_have_count(1)
    find("#reset").click()
    find("#toggleFilters").click()
    find("#search").fill("425")
    find("#episodes button").nth(3).click()
    try:
        p.wait_for_function('document.getElementById("video").currentTime>0',timeout=5500)
    except Exception:
        print(p.locator("#video").evaluate("v=>[v.error?.message,v.currentSrc,v.readyState,v.canPlayType('video/mp4; codecs=\\\"avc1.42E01E\\\"')]"))
        raise
    p.evaluate('document.getElementById("video").pause()')
    find("#pickCurrent").click()
    find("#search").fill("414")
    find("#pickRange").click()
    find("#range").fill("1-3,5")
    find("#rangeForm .primary").click()
    expect(find("#summary")).to_have_text("已选 2 部剧 · 5 集")
    find("#start").click()
    expect(find(".task")).to_have_count(5)
    expected_files=[expected_name(1,4)]+[expected_name(0,n) for n in (1,2,3,5)]
    assert [s.split(" / ")[-1] for s in find(".task .name small:last-child").all_text_contents()]==expected_files
    p.wait_for_function("Array.from(document.querySelectorAll('.task progress')).some(b=>b.value>=6291456&&b.value<b.max)")
    find("#drawerActions button",has_text="全部暂停").click()
    expect(find(".task small",has_text="已暂停").first).to_be_visible()
    p.wait_for_timeout(600)
    find("#drawerActions button",has_text="全部继续").click()
    try:
        p.wait_for_function("document.querySelector('#drawerInfo').textContent.includes('完成 5 / 5') || document.querySelector('.task small.fail')",timeout=30000)
        expect(find("#drawerInfo")).to_contain_text("完成 5 / 5",timeout=1000)
    except Exception:
        print(find("#tasks").inner_text(),requests,errors,flush=True)
        raise
    p.screenshot(path=folder/"download.png")
    assert peak[0]>=2 and peak[1]>=2,peak
    assert fail
    pause_key=CAT[0]["episodes"][0]["id"]
    assert requests.count((pause_key,"bytes=0-65535"))==1,requests
    result=p.evaluate("""async()=>{const root=await navigator.storage.getDirectory(),out={};
    for await(const dir of root.values()){for await(const entry of dir.values()){
    const data=await(await entry.getFile()).arrayBuffer();const digest=await crypto.subtle.digest('SHA-256',data);
    out[entry.name]=[...new Uint8Array(digest)].map(b=>b.toString(16).padStart(2,'0')).join('')}}return out}""")
    assert set(result)==set(expected_files),result.keys()
    for k,v in result.items():assert v==hashlib.sha256(SAMPLE if k.endswith("004.mp4") else BIG).hexdigest()
    find("#drawer [data-close]").click()
    find("#pickRange").click()
    find("#range").fill("1,8,9,10")
    find("#rangeForm .primary").click()
    find("#start").click()
    expect(find("#drawerInfo")).to_contain_text("完成 6 / 9")
    expect(find(".task small.fail")).to_have_count(3)
    expect(find("#tasks")).to_contain_text("已有同名文件")
    expect(find("#tasks")).to_contain_text("文件头与 MP4 不符")
    find("#drawer [data-close]").click()
    find("#pickRange").click()
    find("#range").fill("6")
    find("#rangeForm .primary").click()
    find("#start").click()
    find(".task").last.get_by_role("button",name="取消",exact=True).click()
    expect(find(".task").last).to_contain_text("已取消")
    find("#drawer [data-close]").click()
    outage.set()
    find("#pickRange").click()
    find("#range").fill("7")
    find("#rangeForm .primary").click()
    find("#start").click()
    expect(find(".task").last).to_contain_text("已保留有效分段")
    outage.clear()
    find(".task").last.get_by_role("button",name="继续",exact=True).click()
    expect(find(".task").last).to_contain_text("已完成")
    assert requests.count((CAT[0]["episodes"][6]["id"],"bytes=0-65535"))==1
    saved=p.evaluate("""async()=>{const root=await navigator.storage.getDirectory(),out=[];
    for await(const d of root.values())for await(const f of d.values())out.push(f.name);return out}""")
    assert sorted(saved)==sorted(expected_files+[expected_name(0,7),expected_name(0,10)]),saved
    export_mode="ok"
    find("#exportQueue").click()
    exported=export_doc(p,"txt").decode().splitlines()
    assert len(exported)==9 and test_url(CAT[0]["episodes"][5]["id"]) not in exported
    rows=list(csv.reader(export_doc(p,"csv").decode("utf-8-sig").splitlines()))
    assert rows[1][-2]==expected_name(1,4) and [r[-1] for r in rows[1:]]==exported
    expect(find("#linkScope")).to_contain_text("不含已取消任务")
    find("#linkDialog [data-close]").click()
    export_mode=""
    assert not errors,errors
    print("PASS catalog, search, preview, selection, OPFS, pause/resume, ignored Range, transient retry, conflicts, cancellation, invalid media, five SHA-256 checks. Concurrent files / ranges:",peak)
    p.close()

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path)
    parser.add_argument("--channel")
    parser.add_argument("--aria2c",type=Path,help="Optional path to aria2c for loopback import testing")
    opts=parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        base=Path(work)
        target=opts.output or base
        target.mkdir(exist_ok=True,parents=True)
        subprocess.run(["ffmpeg","-loglevel","error","-f","lavfi","-i","testsrc2=s=360x640:r=24:d=3",
                        "-an","-c:v","libx264","-preset","ultrafast","-pix_fmt","yuv420p","-movflags","+faststart",str(base/"sample.mp4")],check=True)
        SAMPLE=(base/"sample.mp4").read_bytes()
        length=21*1024*1024-len(SAMPLE)
        BIG=SAMPLE+length.to_bytes(4,"big")+b"free"+bytes(length-8)
        srv=ThreadingHTTPServer(("127.0.0.1",0),Site)
        srv.request_queue_size=24
        threading.Thread(target=srv.serve_forever,daemon=True).start()
        try:
            with sync_playwright() as pw:
                chromium=pw.chromium.launch(headless=True,channel=opts.channel)
                test(chromium,target)
                chromium.close()
        finally:srv.shutdown()
