"""Loopback prepare-only random-overlay worker.

Only GET /health and POST /internal/fb-page-media/prepare exist.  The module has
no credential envelope, TikTok API, publish or reconcile dependency.
"""
from __future__ import annotations
import hashlib, hmac, ipaddress, json, math, os, re, shutil, subprocess, threading, time
from dataclasses import dataclass
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote, urlsplit
import requests
from features.random_gpu.profiles import base_profile, canvas, SD_PROFILES


from features.random_gpu.compositor import BACKEND, LEGACY, backend, fuse_command, preflight, validate_source_overlay
from .random_overlay import derive_recipe, load_asset_set, selected_asset_paths, sha256_file, validate_recipe
from .render_process import RenderStalled, run_render
from .source_cache import SourceCache, SourceDownloadError, observation as source_cache_observation
from features.random_gpu.gpu_compute import file_digest

PROFILE="tt-post-random-overlay-h264-720x1280-v3"
CPU_PROFILE="fb-post-random-overlay-libx264-720x1280-v1"
PREPARE_PATH="/internal/fb-page-media/prepare"; HEALTH_PATH="/health"
JOB_RE=re.compile(r"fb-page-[a-f0-9]{48}"); SHA_RE=re.compile(r"[a-f0-9]{64}")

class PrepareWorkerError(RuntimeError):
    def __init__(self,code,message,status=400): self.code,self.status=code,status; super().__init__(message)

def _absolute(value,name):
    path=Path(str(value or ""))
    if not path.is_absolute(): raise PrepareWorkerError("invalid_configuration",name+" must be absolute",500)
    return path
def _origin(value):
    parsed=urlsplit(str(value or "").rstrip("/"))
    if parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password or parsed.path not in ("","/") or parsed.query or parsed.fragment: raise PrepareWorkerError("invalid_configuration","public origin invalid",500)
    return "https://"+parsed.hostname.lower()

@dataclass(frozen=True)
class WorkerConfig:
    host:str; port:int; token:str; work_root:Path; asset_root:Path; asset_manifest_sha256:str; allowed_source_hosts:tuple[str,...]; cos_secret_id:str; cos_secret_key:str; cos_bucket:str; cos_region:str; cos_domain:str; cos_prefix:str; ffmpeg:str; ffprobe:str; max_source_bytes:int=2*1024*1024*1024; timeout:int=9000; failed_job_retention_seconds:int=172800; cleanup_max_jobs:int=100; cos_timeout_seconds:int=120; compositor_backend:str=LEGACY; max_jobs:int=1
    video_encoder:str="h264_nvenc"
    profile:str=PROFILE
    @classmethod
    def from_env(cls,env=None):
        source=os.environ if env is None else env; host=str(source.get("FB_PAGE_GPU_HOST","127.0.0.1")); port=int(source.get("FB_PAGE_GPU_PORT","8836")); token=str(source.get("FB_PAGE_GPU_INTERNAL_TOKEN", ""))
        try:
            if not ipaddress.ip_address(host).is_loopback: raise ValueError
        except ValueError: raise PrepareWorkerError("invalid_configuration","GPU host must be loopback",500) from None
        if port!=8836 or not re.fullmatch(r"[A-Za-z0-9._~-]{32,512}",token): raise PrepareWorkerError("invalid_configuration","GPU port or token invalid",500)
        encoder=str(source.get("FB_PAGE_GPU_VIDEO_ENCODER","h264_nvenc")); profile=str(source.get("FB_PAGE_GPU_PROFILE",PROFILE)); prepare_only=str(source.get("FB_PAGE_GPU_PREPARE_ONLY","1"))
        cpu = str(source.get("PIPELINE_RENDER_BACKEND", "gpu")) == "cpu"
        expected=("libx264",CPU_PROFILE) if cpu else ("h264_nvenc",PROFILE)
        if (encoder,base_profile(profile))!=expected:
            raise PrepareWorkerError("invalid_configuration","H264 prepare-only profile mismatch",500)
        if prepare_only!="1": raise PrepareWorkerError("invalid_configuration","prepare-only required",500)
        hosts=tuple(dict.fromkeys(item.strip().lower() for item in str(source.get("FB_PAGE_GPU_ALLOWED_SOURCE_HOSTS","")).split(",") if item.strip()))
        if not hosts or any(not re.fullmatch(r"[a-z0-9.-]+",item) for item in hosts): raise PrepareWorkerError("invalid_configuration","allowed source hosts required",500)
        manifest=str(source.get("FB_PAGE_GPU_RANDOM_OVERLAY_MANIFEST_SHA256","")).lower()
        if not SHA_RE.fullmatch(manifest): raise PrepareWorkerError("invalid_configuration","asset manifest fingerprint invalid",500)
        secret_id,secret_key,bucket,region=str(source.get("FB_PAGE_GPU_COS_SECRET_ID", "")),str(source.get("FB_PAGE_GPU_COS_SECRET_KEY", "")),str(source.get("FB_PAGE_GPU_COS_BUCKET", "")),str(source.get("FB_PAGE_GPU_COS_REGION", ""))
        domain=_origin(source.get("FB_PAGE_GPU_COS_DOMAIN")); prefix=str(source.get("FB_PAGE_GPU_COS_PREFIX","fb-page-random-overlay-h264-v3")).strip("/")
        if not secret_id or not secret_key or not re.fullmatch(r"[A-Za-z0-9._-]{3,128}",bucket) or not re.fullmatch(r"[a-z0-9-]{3,64}",region) or prefix not in ("fb-page-random-overlay-h264-v3", "ads-ai/fb-page-random-overlay-h264-v3"): raise PrepareWorkerError("invalid_configuration","COS configuration invalid",500)
        retention=int(source.get("FB_PAGE_GPU_FAILED_JOB_RETENTION_SECONDS","172800")); cleanup_max=int(source.get("FB_PAGE_GPU_CLEANUP_MAX_JOBS","100")); cos_timeout=int(source.get("FB_PAGE_GPU_COS_TIMEOUT","120"))
        if not 86400<=retention<=604800 or not 1<=cleanup_max<=1000 or not 30<=cos_timeout<=600: raise PrepareWorkerError("invalid_configuration","cleanup or COS timeout policy invalid",500)
        max_jobs=int(source.get("FB_PAGE_GPU_MAX_JOBS","1"))
        if not 1<=max_jobs<=2: raise PrepareWorkerError("invalid_configuration","prepare concurrency must be 1 or 2",500)
        compositor=backend(source.get("FB_PAGE_GPU_COMPOSITOR_BACKEND",LEGACY))
        if cpu and compositor!=LEGACY: raise PrepareWorkerError("invalid_configuration","CPU profile requires software compositor",500)
        return cls(host,port,token,_absolute(source.get("FB_PAGE_GPU_WORK_ROOT"),"work root"),_absolute(source.get("FB_PAGE_GPU_RANDOM_OVERLAY_ROOT"),"asset root"),manifest,hosts,secret_id,secret_key,bucket,region,domain,prefix,str(source.get("FB_PAGE_GPU_FFMPEG_BIN","/usr/bin/ffmpeg")),str(source.get("FB_PAGE_GPU_FFPROBE_BIN","/usr/bin/ffprobe")),int(source.get("FB_PAGE_GPU_MAX_SOURCE_BYTES",str(2*1024*1024*1024))),int(source.get("FB_PAGE_GPU_PREPARE_TIMEOUT","9000")),retention,cleanup_max,cos_timeout,compositor,max_jobs,encoder,profile)

def cleanup_stale_failed_jobs(config,*,now_fn=time.time,exclude_jobs=()):
    jobs=(config.work_root/"jobs").resolve(); jobs.mkdir(mode=0o700,parents=True,exist_ok=True); removed=0; now=float(now_fn())
    for child in sorted(jobs.iterdir(),key=lambda item:item.name):
        if removed>=config.cleanup_max_jobs: break
        if child.name in exclude_jobs or child.is_symlink() or not child.is_dir() or not JOB_RE.fullmatch(child.name) or (child/"manifest.json").is_file(): continue
        try:
            resolved=child.resolve(strict=True)
            if resolved.parent!=jobs: continue
            newest=max((item.stat().st_mtime for item in child.rglob("*") if item.is_file() and not item.is_symlink()),default=child.stat().st_mtime)
            if now-newest<config.failed_job_retention_seconds: continue
            if (child/"recipe.json").exists() or (child/"recipe.json").is_symlink():
                # Keep the frozen identity across cleanup and catalog/releases.
                # A retry may redownload media, but must match its recorded SHA.
                cleaned=False
                for item in child.iterdir():
                    scratch=item.name in {"source.mp4","source.download.tmp","source.normalized.tmp.mp4","output.tmp.mp4","recipe.tmp","manifest.tmp"} or re.fullmatch(r"compositor-[a-f0-9]{20}\.cl",item.name)
                    if scratch and item.is_file() and not item.is_symlink(): item.unlink(); cleaned=True
                removed+=int(cleaned)
                continue
            shutil.rmtree(resolved); removed+=1
        except (FileNotFoundError,OSError): continue
    return removed

def validate_request(value,config):
    if not isinstance(value,Mapping) or set(value)-{"page_pool", "nvenc_cq"}!={"job_id","content_id","source_url","source_trim_tail_seconds","video_template","expected_profile"} or ("page_pool" in value and value["page_pool"] is not True): raise PrepareWorkerError("invalid_request","prepare fields invalid")
    job=str(value.get("job_id") or ""); content=str(value.get("content_id") or ""); source=str(value.get("source_url") or "")
    parsed=urlsplit(source)
    if not JOB_RE.fullmatch(job) or not 1<=len(content)<=128 or value.get("video_template")!="random_overlay" or value.get("expected_profile")!=getattr(config,"profile",PROFILE) or value.get("source_trim_tail_seconds") not in (0,0.0): raise PrepareWorkerError("invalid_request","prepare identity/profile/trim invalid")
    page_pool = value.get("page_pool") is True
    if parsed.scheme not in (("http","https") if page_pool else ("https",)) or not parsed.hostname or (not page_pool and (parsed.hostname.lower() not in config.allowed_source_hosts and not (parsed.hostname == "img.tianmai.cn" and parsed.port in (None, 443)))) or parsed.username or parsed.password or parsed.fragment: raise PrepareWorkerError("invalid_request","source URL host invalid")
    # Only the new FB auto 480p NVENC request carries a CQ override. Keep
    # old validated identities byte-compatible with frozen recipes/manifests.
    encoding = {}
    if "nvenc_cq" in value:
        if (page_pool or type(value["nvenc_cq"]) is not int or value["nvenc_cq"] != 23
                or value["expected_profile"] != SD_PROFILES[PROFILE]
                or getattr(config, "video_encoder", "h264_nvenc") != "h264_nvenc"):
            raise PrepareWorkerError("invalid_request", "invalid Facebook NVENC quality")
        encoding["nvenc_cq"] = value["nvenc_cq"]
    return {"job_id":job,"content_id":content,"source_url":source, **encoding, **({"page_pool":True} if page_pool else {}), **({"expected_profile":value["expected_profile"]} if base_profile(value["expected_profile"])!=value["expected_profile"] else {})}

def _probe(config,path):
    try: result=subprocess.run([config.ffprobe,"-v","error","-show_streams","-show_format","-of","json",str(path)],capture_output=True,text=True,timeout=120,check=True); payload=json.loads(result.stdout)
    except Exception: raise PrepareWorkerError("fb_gpu_probe_failed","media probe failed",502) from None
    streams=payload.get("streams") if isinstance(payload,dict) else []; video=next((item for item in streams if item.get("codec_type")=="video"),{}); audio=next((item for item in streams if item.get("codec_type")=="audio"),None)
    try: duration=float((payload.get("format") or {}).get("duration") or video.get("duration") or 0)
    except Exception: duration=0
    if not math.isfinite(duration) or duration<=0: raise PrepareWorkerError("fb_gpu_probe_failed","media duration invalid",502)
    return {"duration":duration,"has_audio":audio is not None,"video":video,"audio":audio,"format":payload.get("format") or {}}

def native_command(config,source,output,info,recipe,assets,request):
    from features.random_gpu import native_pipeline
    options = None
    if "nvenc_cq" in request:
        options = dict(codec="h264", profile="high", preset="P5", rc="vbr",
                       cq=request["nvenc_cq"], bitrate=0, fps=30, gop=60, idrperiod=60)
    return native_pipeline.command(source, output, info, recipe, assets,
                                   encoder_options=options, canvas_size=canvas(config.profile))

def build_command(config,source,output,info,recipe,assets,*,nvenc_cq=21):
    width, height = canvas(getattr(config, "profile", None))
    source_overlay=validate_source_overlay(recipe)
    rotation=int(recipe["rotation_millidegrees"])/1000; scale=int(recipe["scale_bp"])/10000; opacity=int(recipe["tint_opacity_bp"])/10000
    command=[config.ffmpeg,"-y","-nostdin","-hide_banner","-loglevel","error","-i",str(source),"-loop","1","-i",str(assets["border"]),"-stream_loop","-1","-c:v","libvpx-vp9","-i",str(assets["opacity_video"]),"-stream_loop","-1","-c:v","libvpx-vp9","-i",str(assets["corners"]),"-loop","1","-i",str(assets["tint"])]
    if not info["has_audio"]: command += ["-f","lavfi","-i","anullsrc=channel_layout=stereo:sample_rate=48000"]
    audio="0:a:0" if info["has_audio"] else "5:a:0"
    graph=(f"[0:v]setpts=PTS-STARTPTS,fps=30,split=2[backraw][mainraw];[backraw]scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,crop={width}:{height},setsar=1,format=rgba[back];[mainraw]scale={width}:{height}:force_original_aspect_ratio=decrease:flags=lanczos,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black@0,setsar=1,format=rgba,scale=w='trunc(iw*%.4f/2)*2':h='trunc(ih*%.4f/2)*2':flags=lanczos,rotate=%.6f*PI/180:ow=rotw(iw):oh=roth(ih):c=black@0[main];[back][main]overlay=(W-w)/2:(H-h)/2:shortest=1:eof_action=repeat[base];[4:v]scale={width}:{height}:flags=lanczos,format=rgba,colorchannelmixer=aa=%.4f,fps=30,setpts=PTS-STARTPTS[tint];[2:v]scale={width}:{height}:flags=lanczos,format=rgba,fps=30,setpts=PTS-STARTPTS[opacity];[1:v]scale={width}:{height}:flags=lanczos,format=rgba,fps=30,setpts=PTS-STARTPTS[border];[3:v]scale={width}:{height}:flags=lanczos,format=rgba,fps=30,setpts=PTS-STARTPTS[corners];[base][tint]overlay=0:0:shortest=1:eof_action=repeat[o1];[o1][opacity]overlay=0:0:shortest=1:eof_action=repeat[o2];[o2][border]overlay=0:0:shortest=1:eof_action=repeat[o3];[o3][corners]overlay=0:0:shortest=1:eof_action=repeat,format=yuv420p[v]")%(scale,scale,rotation,opacity)
    if source_overlay is not None:
        graph=graph.replace("split=2[backraw][mainraw]","split=3[backraw][mainraw][sourceraw]",1)
        graph=graph.removesuffix(",format=yuv420p[v]")+"[composite];"
        graph+=(f"[sourceraw]scale={width}:{height}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={width}:{height},setsar=1,format=rgba,"
                "scale=w='trunc(iw*%.4f/2)*2':h='trunc(ih*%.4f/2)*2':flags=lanczos,"
                "colorchannelmixer=aa=%.4f[sourceghost];"
                "[composite][sourceghost]overlay=(W-w)/2:(H-h)/2:shortest=1:eof_action=repeat,format=yuv420p[v]")%(source_overlay["scale_bp"]/10000,source_overlay["scale_bp"]/10000,source_overlay["opacity_bp"]/10000)
    # The validated source duration already bounds output via -t; apad fills
    # short or missing audio. Output -shortest can stall before that bound with
    # padded audio, so retain the explicit duration as the output stop condition.
    command += ["-filter_complex",graph,"-map","[v]","-map",audio,"-af","aresample=48000:async=1:first_pts=0,apad","-c:v","h264_nvenc","-profile:v","high","-preset","p5","-rc","vbr","-cq",str(nvenc_cq),"-b:v","0","-pix_fmt","yuv420p","-fps_mode","cfr","-g","60","-keyint_min","60","-c:a","aac","-profile:a","aac_low","-ar","48000","-ac","2","-b:a","192k","-movflags","+faststart","-t","%.6f"%info["duration"],str(output)]
    if getattr(config,"video_encoder","h264_nvenc")=="libx264":
        command=software_command(command)
    return fuse_command(command,recipe,output,info,canvas_size=(width,height)) if config.compositor_backend==BACKEND else command

def software_command(command):
    """Explicit CPU backend; never invoked as an automatic GPU error fallback."""
    result=list(command)
    if "h264_nvenc" not in result: return result
    result[result.index("h264_nvenc")]="libx264"
    for flag in ("-rc","-cq","-spatial-aq","-temporal-aq","-aq-strength","-b_ref_mode"):
        while flag in result:
            pos=result.index(flag); del result[pos:pos+2]
    # NVENC's high-quality tune is not a libx264 tune; retain CPU-valid tunes.
    if "-tune" in result:
        pos=result.index("-tune")
        if pos+1<len(result) and result[pos+1]=="hq": del result[pos:pos+2]
    if "-preset" in result: result[result.index("-preset")+1]="veryfast"
    # Six simultaneous production renders were frame-identical with two
    # filter threads and one decoder thread per immutable template layer.
    # Bound all layer decoders; a leading -threads only applies to input zero.
    for index in reversed([i for i,value in enumerate(result) if value=="-i"][1:]):
        result[index:index]=["-threads","1"]
    result[1:1]=["-threads","4","-filter_complex_threads","2","-filter_threads","2"]
    # Input -threads does not constrain the output encoder in FFmpeg.
    result[-1:-1]=["-threads","4","-crf","21"]
    return result


class CosObjectStore:
    def __init__(self,config,client=None):
        self.config=config
        if client is None:
            try:
                from qcloud_cos import CosConfig,CosS3Client
                client=CosS3Client(CosConfig(Region=config.cos_region,SecretId=config.cos_secret_id,SecretKey=config.cos_secret_key,Scheme="https",Timeout=config.cos_timeout_seconds,KeepAlive=False),retry=0)
            except Exception: raise PrepareWorkerError("invalid_configuration","COS SDK initialization failed",500) from None
        self.client=client
    @staticmethod
    def _status(exc):
        for name in ("get_status_code","status_code","status"):
            value=getattr(exc,name,None)
            try: return int(value() if callable(value) else value)
            except (TypeError,ValueError): pass
        return 0
    @staticmethod
    def _head_matches(head,size,sha):
        lowered={str(key).lower():value for key,value in (head or {}).items()}
        try: remote_size=int(lowered.get("content-length",lowered.get("content_length",-1)))
        except (TypeError,ValueError): return False
        remote_sha=str(lowered.get("x-cos-meta-sha256",lowered.get("sha256",""))).lower()
        return remote_size==int(size) and hmac.compare_digest(remote_sha,sha)
    def _head(self,key):
        try:
            return self.client.head_object(Bucket=self.config.cos_bucket,Key=key)
        except Exception as exc:
            if self._status(exc)==404: return None
            raise PrepareWorkerError("fb_gpu_cos_head_failed","COS object verification failed",502) from None
    def upload(self,path,job_id,sha256,size):
        del job_id
        key=f"{self.config.cos_prefix}/{sha256[:2]}/{sha256}.mp4"
        head=self._head(key)
        if head is not None:
            if not self._head_matches(head,size,sha256): raise PrepareWorkerError("fb_gpu_cos_identity_conflict","COS object identity conflict",409)
            reused=True
        else:
            try:
                with Path(path).open("rb") as body:
                    self.client.put_object(Bucket=self.config.cos_bucket,Key=key,Body=body,ACL="public-read",ContentType="video/mp4",Metadata={"x-cos-meta-sha256":sha256,"x-cos-meta-profile":getattr(self.config,"profile",PROFILE)})
            except PrepareWorkerError: raise
            except Exception: raise PrepareWorkerError("fb_gpu_cos_upload_failed","COS upload failed",502) from None
            head=self._head(key)
            if head is None or not self._head_matches(head,size,sha256): raise PrepareWorkerError("fb_gpu_cos_upload_invalid","COS upload verification mismatch",502)
            reused=False
        url=self.config.cos_domain+"/"+"/".join(quote(part,safe="-._~") for part in key.split("/"))
        parsed=urlsplit(url)
        if parsed.scheme!="https" or parsed.hostname!=urlsplit(self.config.cos_domain).hostname: raise PrepareWorkerError("fb_gpu_cos_url_invalid","COS public URL invalid",500)
        return {"url":url,"key":key,"reused":reused}
    def verify_result(self,result):
        sha=str(result.get("output_sha256") or result.get("sha256") or "")
        size=int(result.get("output_size") or result.get("size") or 0)
        if not SHA_RE.fullmatch(sha) or size<=0: raise PrepareWorkerError("fb_gpu_manifest_invalid","prepared identity is invalid",409)
        key=f"{self.config.cos_prefix}/{sha[:2]}/{sha}.mp4"
        if not self._head_matches(self._head(key),size,sha): raise PrepareWorkerError("fb_gpu_output_missing","prepared object verification failed",409)

class PrepareProcessor:
    def __init__(self,config,*,session_factory=requests.Session,runner=run_render,object_store=None):
        self.config=config; self.assets=load_asset_set(config.asset_root,config.asset_manifest_sha256); self.session_factory=session_factory; self.runner=runner; self.object_store=object_store or CosObjectStore(config); self.lock=threading.Lock(); (config.work_root/"jobs").mkdir(parents=True,exist_ok=True); cleanup_stale_failed_jobs(config); self.last_cleanup_at=time.monotonic()
        self.slots=threading.BoundedSemaphore(config.max_jobs)
        self.job_locks=[threading.Lock() for _ in range(64)]
        self.active_jobs=set()
    @contextmanager
    def job_slot(self,job):
        # Same-job retries serialize; unrelated jobs share a strictly bounded pool.
        with self.slots,self.job_locks[int(hashlib.sha256(job.encode()).hexdigest(),16)%64]:
            with self.lock:
                SourceCache(self.config.work_root/"source-cache-v1").trim_if_low_disk(check=getattr(self,"execution_check",lambda:None))
                if shutil.disk_usage(self.config.work_root).free<32*1024**3:
                    raise PrepareWorkerError("fb_gpu_disk_reserve","GPU free disk below 32 GiB reserve",503)
                if time.monotonic()-self.last_cleanup_at>=3600:
                    cleanup_stale_failed_jobs(self.config,exclude_jobs=self.active_jobs|{job})
                    self.last_cleanup_at=time.monotonic()
                self.active_jobs.add(job)
            try: yield
            finally:
                with self.lock: self.active_jobs.discard(job)
    def _download(self,url,path):
        try:
            receipt=SourceCache(self.config.work_root/"source-cache-v1").fetch(
                url,path,session_factory=self.session_factory,max_source_bytes=self.config.max_source_bytes,
                check=getattr(self,"execution_check",lambda:None))
            SourceCache._write_json(Path(path).parent/"source-cache.json",receipt)
            return receipt["sha256"]
        except SourceDownloadError as exc:
            status=413 if exc.code=="fb_gpu_source_too_large" else 502
            raise PrepareWorkerError(exc.code,"source download failed",status) from None
    def _recipe_for_job(self,root,request,source_sha):
        path=root/"recipe.json"
        if path.is_symlink(): raise PrepareWorkerError("fb_gpu_recipe_invalid","frozen recipe path invalid",409)
        if path.exists():
            try:
                frozen=json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(frozen,dict) or set(frozen)!={"version","request","source_sha256","asset_root","recipe"} or type(frozen["version"]) is not int or frozen["version"]!=1:
                    raise ValueError("frozen recipe contract invalid")
            except Exception: raise PrepareWorkerError("fb_gpu_recipe_invalid","frozen recipe unreadable",409) from None
            if frozen["request"]!=request: raise PrepareWorkerError("fb_gpu_job_conflict","job identity conflict",409)
            if frozen["source_sha256"]!=source_sha: raise PrepareWorkerError("fb_gpu_source_conflict","source changed since recipe was frozen",409)
            try:
                recipe=frozen["recipe"]
                # The old immutable catalog remains authoritative after changing
                # the worker default. Never silently derive a replacement recipe.
                assets=self.assets if recipe["asset_set_sha256"]==self.assets["manifest_sha256"] else load_asset_set(Path(frozen["asset_root"]),recipe["asset_set_sha256"])
                validate_recipe(recipe,assets)
            except Exception: raise PrepareWorkerError("fb_gpu_recipe_invalid","frozen recipe or catalog invalid",409) from None
            return recipe,assets
        assets=self.assets
        recipe=derive_recipe(job_id=request["job_id"],content_id=request["content_id"],profile=getattr(self.config,"profile",PROFILE),source_url_sha256=hashlib.sha256(request["source_url"].encode()).hexdigest(),asset_set=assets)
        frozen={"version":1,"request":request,"source_sha256":source_sha,"asset_root":str(assets.get("root",self.config.asset_root)),"recipe":recipe}
        temporary=path.with_suffix(".tmp")
        try:
            with temporary.open("w",encoding="utf-8") as handle:
                json.dump(frozen,handle,sort_keys=True,separators=(",",":")); handle.flush(); os.fsync(handle.fileno())
            os.replace(temporary,path)
            if os.name=="posix":
                directory=os.open(root,os.O_RDONLY)
                try: os.fsync(directory)
                finally: os.close(directory)
        finally: temporary.unlink(missing_ok=True)
        return recipe,assets
    def prepare(self,raw):
        request=validate_request(raw,self.config); job=request["job_id"]; root=self.config.work_root/"jobs"/job; manifest=root/"manifest.json"
        with self.job_slot(job):
            if manifest.is_file():
                stored=json.loads(manifest.read_text(encoding="utf-8"))
                if stored.get("request")!=request: raise PrepareWorkerError("fb_gpu_job_conflict","job identity conflict",409)
                if isinstance(self.object_store,CosObjectStore): self.object_store.verify_result(stored["result"])
                return {**stored["result"],"reused":True}
            root.mkdir(mode=0o700,parents=True,exist_ok=True); source=root/"source.mp4"; download_tmp=root/"source.download.tmp"
            if source.is_file(): source_sha,_=sha256_file(source)
            else:
                try: source_sha=self._download(request["source_url"],download_tmp); os.replace(download_tmp,source)
                except Exception:
                    download_tmp.unlink(missing_ok=True); raise
            recipe,assets=self._recipe_for_job(root,request,source_sha)
            source_info=_probe(self.config,source)
            output=root/"output.tmp.mp4"; output.unlink(missing_ok=True)
            render_started=time.monotonic()
            qualified_output=False
            try:
                try:
                    paths=selected_asset_paths(recipe,assets)
                    try:
                        from features.random_gpu import native_pipeline
                        native = native_pipeline.enabled() and getattr(self.config,"video_encoder","h264_nvenc")=="h264_nvenc"
                        render_command = (native_command(self.config,source,output,source_info,recipe,paths,request) if native
                                          else build_command(self.config,source,output,source_info,recipe,paths,nvenc_cq=request.get("nvenc_cq",21)))
                        self.runner(render_command,capture_output=True,text=True,timeout=self.config.timeout,check=True)
                    except RenderStalled:
                        if native:
                            # A failed native job must never silently change
                            # source pixels/recipe through the old normalizer.
                            raise
                        # Some source timestamp/interleaving combinations stall
                        # multi-input framesync. Normalize only after a proven
                        # stall, retaining the frozen source hash and recipe.
                        normalized=root/"source.normalized.tmp.mp4"
                        try:
                            video=source_info["video"]
                            width,height=int(video["width"]),int(video["height"])
                            sar=str(video.get("sample_aspect_ratio") or "1:1")
                            if not re.fullmatch(r"[1-9][0-9]*:[1-9][0-9]*",sar): sar="1:1"
                            normalize=[self.config.ffmpeg,"-y","-nostdin","-hide_banner","-loglevel","error","-i",str(source),"-map","0:v:0","-map","0:a:0?","-vf",f"scale={width}:{height}:eval=frame,setsar={sar.replace(':','/')},fps=30","-c:v","h264_nvenc","-preset","p5","-cq","18","-b:v","0","-pix_fmt","yuv420p","-c:a","aac","-af","aresample=48000:async=1:first_pts=0","-t","%.6f"%source_info["duration"],str(normalized)]
                            if getattr(self.config,"video_encoder","h264_nvenc")=="libx264": normalize=software_command(normalize)
                            self.runner(normalize,capture_output=True,text=True,timeout=self.config.timeout,check=True)
                            normalized_info=_probe(self.config,normalized)
                            if abs(normalized_info["duration"]-source_info["duration"])>1:
                                raise PrepareWorkerError("fb_gpu_normalized_duration_invalid","normalized duration mismatch",502)
                            output.unlink(missing_ok=True)
                            self.runner(build_command(self.config,normalized,output,normalized_info,recipe,paths,nvenc_cq=request.get("nvenc_cq",21)),capture_output=True,text=True,timeout=self.config.timeout,check=True)
                        finally:
                            normalized.unlink(missing_ok=True)
                except Exception as exc:
                    if getattr(exc, "code", "") == "pipeline_lease_lost":
                        raise
                    from features.pipeline_dispatch.diagnostics import safe_failure_message
                    stderr = getattr(exc, "stderr", "")
                    tail = "\n".join(stderr.splitlines()[-3:]) if isinstance(stderr, str) else ""
                    detail = safe_failure_message(tail or type(exc).__name__)
                    raise PrepareWorkerError("fb_gpu_transcode_failed","random-overlay transcode failed: " + detail,502) from None
                render_seconds=round(time.monotonic()-render_started,3)
                output_info=_probe(self.config,output); video=output_info["video"]
                if abs(output_info["duration"]-source_info["duration"])>1.5:
                    raise PrepareWorkerError("fb_gpu_output_duration_invalid","prepared duration mismatch",502)
                if video.get("codec_name")!="h264" or str(video.get("profile") or "").lower()!="high" or (int(video.get("width") or 0),int(video.get("height") or 0))!=canvas(getattr(self.config,"profile",None)): raise PrepareWorkerError("fb_gpu_output_contract_invalid","H264 output contract invalid",502)
                output_sha,size=sha256_file(output)
                callback=getattr(self,"qualified_artifact",None)
                if callback is not None:
                    key=f"{self.config.cos_prefix}/{output_sha[:2]}/{output_sha}.mp4"
                    url=self.config.cos_domain+"/"+"/".join(quote(part,safe="-._~") for part in key.split("/"))
                    callback({"job_id":job,"content_id":request["content_id"],"profile":getattr(self.config,"profile",PROFILE),"output_url":url,"output_sha256":output_sha,"output_size":size,"source_sha256":source_sha,"source_size":source.stat().st_size,"probe":{"codec":"h264","duration":output_info["duration"],"width":video["width"],"height":video["height"]},"random_overlay_recipe":recipe,"storage_key":key,"status":"ready","render_seconds":render_seconds},key)
                qualified_output=callback is not None
                stored=self.object_store.upload(output,job,output_sha,size)
                qualified_output=False
                result={"job_id":job,"content_id":request["content_id"],"profile":getattr(self.config,"profile",PROFILE),"output_url":stored["url"],"output_sha256":output_sha,"output_size":size,"source_sha256":source_sha,"source_size":source.stat().st_size,"probe":{"codec":"h264","duration":output_info["duration"],"width":video["width"],"height":video["height"]},"random_overlay_recipe":recipe,"storage_key":stored["key"],"status":"ready","render_seconds":render_seconds}
                renderer="cuda_native_v1" if native else self.config.compositor_backend
                tmp=manifest.with_suffix(".tmp"); tmp.write_text(json.dumps({"request":request,"source_sha256":source_sha,"result":result,"compositor_backend":renderer,"render_seconds":render_seconds,"source_cache":source_cache_observation(root)},sort_keys=True,separators=(",",":")),encoding="utf-8"); os.replace(tmp,manifest); source.unlink(missing_ok=True); return {**result,"reused":False}
            finally:
                if not qualified_output: output.unlink(missing_ok=True)

class Server(ThreadingHTTPServer):
    def __init__(self,address,processor,token): super().__init__(address,Handler); self.processor,self.token=processor,token
class Handler(BaseHTTPRequestHandler):
    server_version="FBPrepareGPU/1"
    def log_message(self,*_args): pass
    def _json(self,status,payload):
        raw=json.dumps(payload,separators=(",",":")).encode(); self.send_response(status); self.send_header("Content-Type","application/json"); self.send_header("Cache-Control","no-store"); self.send_header("Content-Length",str(len(raw))); self.end_headers(); self.wfile.write(raw)
    def do_GET(self):
        try: loopback=ipaddress.ip_address(self.client_address[0]).is_loopback
        except ValueError: loopback=False
        if not loopback: self._json(404,{"ok":False,"code":"not_found"}); return
        if self.path==HEALTH_PATH: self._json(200,{"ok":True,"service":"fb-page-prepare-gpu","profile":PROFILE,"prepare_only":True,"compositor_backend":self.server.processor.config.compositor_backend,"source_overlay_version":1})
        else: self._json(404,{"ok":False,"code":"not_found"})
    def do_POST(self):
        try: loopback=ipaddress.ip_address(self.client_address[0]).is_loopback
        except ValueError: loopback=False
        if not loopback: self._json(404,{"ok":False,"code":"not_found"}); return
        if self.path!=PREPARE_PATH: self._json(404,{"ok":False,"code":"not_found"}); return
        if not hmac.compare_digest(str(self.headers.get("Authorization") or ""),"Bearer "+self.server.token): self._json(403,{"ok":False,"code":"forbidden"}); return
        if self.headers.get("Transfer-Encoding") or str(self.headers.get("Content-Type") or "").split(";",1)[0].strip().lower()!="application/json": self._json(400,{"ok":False,"code":"invalid_request"}); return
        try:
            length=int(self.headers.get("Content-Length",""));
            if not 0<length<=65536: raise PrepareWorkerError("invalid_request","body length invalid")
            raw=json.loads(self.rfile.read(length).decode()); result=self.server.processor.prepare(raw); self._json(200,{"ok":True,"item":result})
        except PrepareWorkerError as exc: self._json(exc.status,{"ok":False,"code":exc.code,"message":str(exc)})
        except Exception: self._json(500,{"ok":False,"code":"fb_gpu_internal_error","message":"prepare worker internal error"})
def serve(env=None):
    config=WorkerConfig.from_env(env)
    if config.compositor_backend==BACKEND: preflight(config.ffmpeg,"h264_nvenc",config.work_root)
    processor=PrepareProcessor(config); Server((config.host,config.port),processor,config.token).serve_forever()

__all__=["PROFILE","Handler","PrepareProcessor","PrepareWorkerError","Server","WorkerConfig","build_command","cleanup_stale_failed_jobs","serve","validate_request"]
