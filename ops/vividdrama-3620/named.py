"""Issue expiring VividDrama URLs using the existing authorized source lookup."""
import hashlib
import hmac
import http.client
import json
import re
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote

HOST = "ai.yingliangads.com"
OSS = "dra-video.oss-ap-southeast-1.aliyuncs.com"
PATH = r"/episode-videos/[0-9]+/origin/[a-zA-Z0-9-]+\.mp4"
TTL = 7 * 86400
PREFIX = "/vivid-file/"


def safe(value, chars, size):
    text = unicodedata.normalize("NFC", str(value or ""))
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f\x7f\u2028-\u202e\u2066-\u2069]', "_", text)
    text = text.replace("$"+"{HOME}", "_HOME_").strip().encode("utf-16le")[:chars*2].decode("utf-16le","ignore")
    part = text.encode()[:size].decode("utf8","ignore").rstrip(" .")
    return ("_" if re.match(r"^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³]) *\.",part,re.I) else "") + part


def issue(item, key, expires):
    base = "https://" + OSS
    if not re.fullmatch(re.escape(base)+PATH, item["url"]):
        return ""
    title = safe(item["name"],110,170) or "未命名"
    name = f"{title}_{safe(item['cid'],58,58)}_EP{int(item['number']):03d}.mp4"
    payload = str(expires)+item["url"][len(base):-4]+"/"+name
    sig = hmac.new(key,payload.encode(),hashlib.sha256).hexdigest()
    return "https://"+HOST+PREFIX+sig+"/"+quote(payload)


def verify(path, key):
    match = re.fullmatch(PREFIX+r"([0-9a-f]{64})/([0-9]{10})(/episode-videos/[0-9]+/origin/[a-zA-Z0-9-]+)/([^/]+\.mp4)",unquote(path))
    if not match:
        return None
    sig, expires, origin, name = match.groups()
    payload = expires+origin+"/"+name
    if int(expires)<=time.time() or not hmac.compare_digest(sig,hmac.new(key,payload.encode(),hashlib.sha256).hexdigest()):
        return None
    return origin+".mp4",name


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def reply(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(raw)))
        self.send_header("Cache-Control","private, no-store")
        self.end_headers()
        if self.command=="GET":
            self.wfile.write(raw)

    def do_GET(self):
        if self.path.startswith(PREFIX):
            target = verify(self.path,self.server.key)
            if not target:
                return self.reply(403,{"error":"invalid_or_expired"})
            origin,name=target
            fallback=re.sub(r"[^a-zA-Z0-9_. ,'()-]","_",name)
            self.send_response(200)
            self.send_header("Content-Disposition",f"""attachment; filename="{fallback}"; filename*=UTF-8''{quote(name)}""")
            self.send_header("X-Accel-Redirect","/_vivid_origin"+origin)
            self.end_headers()
            return
        m=re.fullmatch(r"/api/vividdrama/export\?ids=([a-fA-F0-9]{32}(?:,[a-fA-F0-9]{32}){0,63})",self.path)
        if not m:
            return self.reply(400,{})
        conn=http.client.HTTPConnection("127.0.0.1",8787,timeout=20)
        try:
            conn.request("GET","/api/vividdrama/sources?ids="+m[1],
                         headers={"Host":HOST,"Cookie":self.headers.get("Cookie",""),"X-Forwarded-Proto":"https"})
            response=conn.getresponse()
            if response.status!=200:
                return self.reply(response.status if response.status in (401,403,400) else 503,{})
            items=json.loads(response.read(2**20))["items"]
            expires=int(time.time())+TTL
            for item in items:
                item["url"]=issue(item,self.server.key,expires)
            return self.reply(200,{"items":items})
        except (OSError,http.client.HTTPException,ValueError,KeyError,TypeError):
            return self.reply(503,{})
        finally:
            conn.close()

    do_HEAD=do_GET


if __name__=="__main__":
    server=ThreadingHTTPServer(("127.0.0.1",18964),Handler)
    server.key=Path("/etc/vivid-named/key").read_bytes()
    if len(server.key)!=32:
        raise RuntimeError("Invalid signing key")
    server.serve_forever()
