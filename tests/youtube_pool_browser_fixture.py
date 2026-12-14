"""Local UI fixture. Temporary accounts and library, no credentials or network writes."""
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
import json
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit, parse_qs

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from features.youtube_auto_publish.pool_routes import dispatch
import test_youtube_channel_pool as fixtures


class Handler(SimpleHTTPRequestHandler):
    def __init__(self,*args,**kw):
        super().__init__(*args,directory=str(Path(__file__).resolve().parents[1]/'static'),**kw)

    def reply(self, code, obj, no_store=True):
        self.send_response(code)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(json.dumps(obj,ensure_ascii=False).encode())

    def _youtube_auto_json(self, size):
        return json.loads(self.rfile.read(min(size,int(self.headers['Content-Length']))))

    def do_GET(self):
        parsed = urlsplit(self.path)
        path = parsed.path
        if path == '/favicon.ico':
            self.send_response(204)
            self.end_headers()
            return
        if path in ('/quick-nav.js','/ui-topbar.js'):
            self.send_response(200)
            self.send_header('Content-Type','text/javascript')
            self.end_headers()
            self.wfile.write(b'window.QuickNav={render(){}};window.UiTopbar={render(){}};')
            return
        if path=='/api/ui/topbar':
            return self.reply(200,dict(authenticated=True))
        if not path.startswith('/api/'):
            return super().do_GET()
        if path.endswith('/channel-list'):
            return self.reply(200,fixture.w.channel_list(fixture.actor))
        if self.command=='POST' and path in ('/api/youtube-auto-publish/channel-list/delete',
                                            '/api/youtube-auto-publish/channel-list/restore'):
            return self.reply(200,fixture.w.change_channel_list(fixture.actor,self._youtube_auto_json(262144),
                                                               remove=path.endswith('/delete')))
        template = re.fullmatch(r'/api/youtube-auto-publish/channels/([1-9]\d*)/template',path)
        if template and self.command=='GET':
            return self.reply(200,fixture.w.get_channel_template(fixture.actor,template.group(1)))
        if path.endswith('/material-cards'):
            query=parse_qs(parsed.query)
            search=query.get('search',[''])[0]
            cards=[fixture.catalog.get(str(i)) for i in range(1,9) if search in str(i)]
            for card in cards:
                card.update(url='',uploader_name='测试运营')
            return self.reply(200,dict(items=cards,uploaders=[dict(id='25',name='测试运营')]))
        match=re.fullmatch(r'/api/youtube-auto-publish/channels/([1-9]\d*)/pool(?:/([a-z/]+))?',path)
        match = match or re.fullmatch(r'/api/youtube-auto-publish/(global-pool)(?:/([a-z/]+))?',path)
        match = match or re.fullmatch(r'/api/youtube-auto-publish/channels/([1-9]\d*)/(profile)',path)
        if match:
            return dispatch(self,parsed,fixture.actor,match,dict(json_response=Handler.reply,get_youtube_auto_service=lambda:fixture.w))
        self.send_error(404)

    do_POST=do_GET

    def log_message(self,*args):
        pass


if __name__=='__main__':
    fixture=fixtures.ChannelPools()
    fixture.setUp()
    try:
        for channel in fixture.options:
            channel.update(auth_status='verified',reason='授权有效',checked_at='2026-12-14T02:15:00Z')
        from test_youtube_global_pool import portrait
        with fixture.w.db(True) as c:
            c.execute("INSERT INTO youtube_pool_profile VALUES('t',?,?)",
                      (fixture.options[0]['channel_id'],json.dumps(portrait())))
        fixture.options[0]['name']='Story Studio'
        fixture.options[1]['name']='Mini Drama'
        with ThreadingHTTPServer(('127.0.0.1',18743),Handler) as server:
            server.serve_forever()
    finally:
        fixture.doCleanups()
