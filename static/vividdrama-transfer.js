/* A page owns its open files. No tokens or signed URLs are persisted. */
(() => {
  "use strict";
  // Do not wait for several MiB on one connection before starting parallel reads.
  const PROBE = 64 * 1024;
  const PART = 3 * 1024 * 1024;
  const LIMIT = 4;
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
  const aborted = () => new DOMException("已停止", "AbortError");
  const guard = signal => { if (signal.aborted) throw aborted(); };
  const permanent = message => Object.assign(new Error(message), { permanent: true });
  const mismatch = () => Object.assign(permanent("源文件已变化或不支持分段"), { restart: true });
  const conflict = () => Object.assign(permanent("已有同名文件，原文件已保留"), { conflict: true });

  // Keep the aggregate connection count bounded even with several large files.
  class Connections {
    constructor() { this.limit = 6; this.busy = 0; this.success = 0; this.waiters = []; }
    pump() {
      while (this.waiters.length && this.busy < this.limit) {
        const waiter = this.waiters.shift();
        if (waiter.signal.aborted) { waiter.reject(aborted()); continue; }
        this.busy++;
        waiter.resolve();
      }
    }
    async use(signal, request) {
      await new Promise((resolve,reject) => {
        this.waiters.push({signal, resolve, reject});
        this.pump();
      });
      try {
        guard(signal);
        const result = await request();
        if (++this.success >= 12) {
          this.limit = Math.min(this.limit + 1, 10);
          this.success = 0;
        }
        return result;
      } catch (error) {
        if (!signal.aborted && !error.permanent) {
          this.limit = Math.max(2, Math.floor(this.limit * .6));
          this.success = 0;
        }
        throw error;
      } finally {
        this.busy--;
        this.pump();
      }
    }
  }

  function checkHTTP(response) {
    if (response.ok) return;
    const status = response.status;
    const msg = "源站返回 HTTP " + status;
    if (status === 408 || status === 429 || status >= 500) throw new Error(msg);
    throw permanent(msg);
  }

  // A response can stall after headers. Time out idle reads, not long transfers.
  async function receive(job, signal, range, onData) {
    const control = new AbortController();
    const stop = () => control.abort();
    signal.addEventListener("abort", stop, {once:true});
    let timer;
    function arm() { clearTimeout(timer); timer = setTimeout(stop, 30000); }
    const headers = {};
    if (range) headers.Range = "bytes=" + range.start + "-" + range.end;
    arm();
    try {
      guard(signal);
      const res = await fetch(job.url, {headers, method:onData ? "GET" : "HEAD",
        signal:control.signal, credentials:"omit", referrerPolicy:"no-referrer", cache:"no-store"});
      if (!onData && [405,501].includes(res.status)) return {};
      if (range && [200,416].includes(res.status)) throw mismatch();
      checkHTTP(res);
      const size = Number(res.headers.get("Content-Length")) || 0;
      const tag = res.headers.get("ETag");
      if (!onData) return {size, tag};
      if (!res.body) throw new Error("未收到文件数据");
      if (/text\/|json|mpegurl/i.test(res.headers.get("Content-Type") || "")) throw permanent("返回的内容不是 MP4 文件");
      if (range) {
        const interval = res.headers.get("Content-Range");
        if (res.status !== 206 || tag !== job.tag || (size && size !== range.length) ||
            (interval && interval !== "bytes " + range.start + "-" + range.end + "/" + job.size)) throw mismatch();
      } else {
        if (res.status !== 200) throw permanent("未收到完整文件");
        job.size = size || job.size;
        if (job.tag && tag && tag !== job.tag) throw permanent("片源已更新，请刷新目录后重试");
      }
      const reader = res.body.getReader();
      let length = 0, first = [];
      for (;;) {
        arm();
        const {done,value} = await reader.read();
        clearTimeout(timer);
        guard(signal);
        if (done) break;
        if (!range || range.start === 0) {
          for (let i=0; i<value.length && first.length<12; i++) first.push(value[i]);
          if (first.length >= 12 && length < 12) {
            const box = String.fromCharCode(...first.slice(4,8));
            if (!["ftyp","styp","moov","mdat","free","wide","skip"].includes(box))
              throw permanent("文件头与 MP4 不符，已停止保存");
          }
        }
        if (range && length + value.length > range.length) throw mismatch();
        job.received += value.length;
        const write = onData(value, length);
        if (write) await write;
        length += value.length;
      }
      if (!length || (range && length !== range.length) || (!range && (length < 12 || (job.size && job.size !== length))))
        throw new Error("传输不完整");
      return length;
    } catch (err) {
      if (signal.aborted) throw aborted();
      if (control.signal.aborted) throw new Error("连接超时");
      throw err;
    } finally {
      clearTimeout(timer);
      signal.removeEventListener("abort", stop);
      control.abort();
    }
  }

  // Keep the full ID and episode suffix outside the title's length budget.
  const encoder = new TextEncoder();
  function safePart(value, chars, bytes) {
    const text=String(value??"").normalize("NFC")
      .replace(/[\\/:*?"<>|\u0000-\u001f\u007f\u2028-\u202e\u2066-\u2069]/g,"_")
      .replace(/\$\{HOME\}/g,"_HOME_").trim().slice(0,chars).replace(/[\uD800-\uDBFF]$/,"");
    const {read}=encoder.encodeInto(text,new Uint8Array(bytes));
    const part=text.slice(0,read).replace(/[ .]+$/,"");
    return /^(con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³]) *\./i.test(part)?"_"+part:part;
  }
  async function openFile(job) {
    if (job.writer) return;
    const dir = await job.root.getDirectoryHandle(job.folder, {create:true});
    const name = job.filename;
    try {
      await dir.getFileHandle(name);
      throw conflict();
    } catch (err) {
      if (err.name !== "NotFoundError") throw err;
    }
    job.dir = dir;
    job.handle = await dir.getFileHandle(name, {create:true});
    const entry = await job.handle.getFile();
    if (entry.size) {job.handle=null; throw conflict();}
    job.created = entry.lastModified;
    job.writer = await job.handle.createWritable({mode:"exclusive"});
  }

  async function discard(job) {
    if (job.writer) await job.writer.abort().catch(()=>{});
    job.writer = null;
    if (job.handle && job.created != null) {
      try {
        const file = await job.handle.getFile();
        if (!file.size && file.lastModified === job.created) await job.dir.removeEntry(job.filename);
      } catch (_) { /* Directory grant may have been revoked. */ }
    }
    job.handle = null;
    job.created = null;
    job.completed.clear();
    job.bytes = 0;
  }

  async function write(job, data, position) {
    try {
      await job.writer.write({type:"write",position,data});
    } catch (error) {
      throw permanent(error.name === "QuotaExceededError" ? "磁盘空间不足" : "文件写入失败，请检查目录权限和磁盘空间");
    }
  }

  class DownloadQueue {
    static destination(drama,ep) {
      const title=safePart(drama.name,110,170)||"未命名";
      const cid=safePart(drama.cid,58,58);
      const episode=String(Number(ep.number)).padStart(3,"0");
      const filename=title+"_"+cid+"_EP"+episode+".mp4";
      // Separate variants by directory so the filename stays identical across workflows.
      let folder=safePart(title,58,104)+"_"+cid;
      if (drama.hasVariants) {
        const variant=[drama.app_id,drama.language,drama.country,"音轨"+drama.audio].filter(Boolean).join("_");
        folder+="_"+safePart(variant,30,40);
      }
      if (drama.versions?.get(ep.number)>1) folder+="_片源"+safePart(ep.id,32,32);
      return {folder,filename};
    }
    constructor(resolveSource, change) {
      this.resolveSource = resolveSource;
      this.change = change;
      this.jobs = [];
      this.pool = new Connections();
      this.active = 0;
      this.counter = 0;
      window.addEventListener("online", () => {
        for (const job of this.jobs) {
          if (job.state==="paused" && job.offline) this.action(job,"resume");
        }
      });
    }
    add(pairs, root) {
      let added = 0;
      for (const {drama,ep} of pairs) {
        if (this.jobs.some(j => j.ep.id === ep.id && !["done","cancelled"].includes(j.state))) continue;
        const {folder,filename}=DownloadQueue.destination(drama,ep);
        this.jobs.push({key:++this.counter,root,folder,filename,drama,ep,state:"waiting",completed:new Set(),
          bytes:0,pendingBytes:0,size:0,received:0,speed:0,attempts:0,error:"",busy:false});
        added++;
      }
      this.schedule();
      return added;
    }
    schedule() {
      for (const j of this.jobs) {
        if (this.active >= LIMIT) break;
        if (j.state !== "waiting" || j.busy) continue;
        j.busy=true;
        j.state="active";
        this.active++;
        j.control = new AbortController();
        this.run(j,j.control.signal).finally(()=>{
          j.busy=false;
          this.active--;
          j.control=null;
          this.schedule();
        });
      }
      this.change();
    }
    async action(job, command, root) {
      const j=job;
      if (command==="pause" && ["waiting","active"].includes(j.state)) {
        j.state="paused";
        j.control?.abort();
      } else if (command==="cancel" && ["waiting","active","paused","error","conflict"].includes(j.state)) {
        j.state="cancelling";
        j.control?.abort();
        if (!j.busy) { await discard(j); j.state="cancelled"; }
      } else if (command==="resume" && ["paused","error","conflict"].includes(j.state) && !j.busy) {
        if (root) j.root=root;
        j.offline=false;
        j.error="";
        j.state="waiting";
      }
      this.schedule();
    }
    async retry(j, signal, task) {
      for (let i=0;;i++) {
        guard(signal);
        try {return await this.pool.use(signal,task);}
        catch (error) {
          if (signal.aborted || error.permanent || i>=2) throw error;
          j.attempts++;
          await delay((i+1)*600);
        }
      }
    }
    async full(j,signal) {
      j.completed.clear();
      await this.retry(j,signal,async()=>{
        j.bytes=0;
        await j.writer.truncate(0);
        const size=await receive(j,signal,null,async(value,offset)=>{
          await write(j,value,offset);
          j.bytes=offset+value.length;
        });
        j.size=size;
      });
    }
    async parts(j,signal) {
      const count=1+Math.ceil((j.size-PROBE)/PART);
      let next=0, failure;
      const batch=new AbortController();
      const stop=()=>batch.abort();
      signal.addEventListener("abort",stop,{once:true});
      const partSignal=batch.signal;
      async function block(k, queue) {
        const start=k===0?0:PROBE+(k-1)*PART;
        const length=Math.min(k===0?PROBE:PART,j.size-start);
        const end=start+length-1;
        const buffer=new Uint8Array(length);
        let loaded=0;
        try {
          await queue.retry(j,partSignal,async()=>{
            try {
              await receive(j,partSignal,{start,end,length},(value,offset)=>{
                buffer.set(value,offset);
                loaded+=value.length;
                j.pendingBytes+=value.length;
              });
            } catch(error) {
              j.pendingBytes-=loaded;
              loaded=0;
              throw error;
            }
          });
          guard(partSignal);
          await write(j,buffer,start);
          j.completed.add(k);
          j.bytes+=length;
        } finally {
          // Only completed writes can be reused on resume.
          j.pendingBytes-=loaded;
        }
      }
      const worker=async()=>{
        while (next<count && !partSignal.aborted) {
          const k=next++;
          if (j.completed.has(k)) continue;
          try {await block(k,this);}
          catch (err) {if (!failure) failure=err;stop();}
        }
      };
      try {
        guard(signal);
        // Probe one range first: a 200 response must never be appended as a part.
        if (!j.completed.size) await block(next++,this);
        await Promise.all(Array.from({length:Math.min(5,count)},worker));
        guard(signal);
        if (failure) throw failure;
      } finally {
        signal.removeEventListener("abort",stop);
      }
    }
    async run(j,signal) {
      try {
        const info=await this.resolveSource(j.ep);
        guard(signal);
        j.url=info.url;
        await openFile(j);
        guard(signal);
        const head=await this.retry(j,signal,()=>receive(j,signal,null,null));
        guard(signal);
        if (!head.tag || head.tag!==j.tag || head.size!==j.size) {
          j.completed.clear();
          j.bytes=0;
          await j.writer.truncate(0);
        }
        j.size=head.size||0;
        j.tag=head.tag;
        if (j.size>PART && j.tag && !/^W\//.test(j.tag)) {
          try {await this.parts(j,signal);}
          catch (err) {
            guard(signal);
            if (!err.restart) throw err;
            await this.full(j,signal);
          }
        } else {
          await this.full(j,signal);
        }
        guard(signal);
        if (!j.size || j.bytes!==j.size) throw permanent("文件大小校验未通过");
        j.state="saving"; this.change();
        await j.writer.close();
        j.writer=null;
        const saved=await j.handle.getFile();
        if (saved.size!==j.size) throw permanent("本地文件大小不符，请检查文件");
        j.state="done";
        j.completed.clear();
      } catch (error) {
        if (j.state==="paused") return;
        // Retain the open temporary file across outages longer than the retry budget.
        // A fresh HEAD verifies its strong ETag and size before resuming.
        if (j.state==="active" && !error.permanent && (j.completed.size || !navigator.onLine)) {
          j.state="paused";
          j.offline=!navigator.onLine;
          j.error=j.offline?"网络中断，联网后继续":"连接中断，已保留有效分段，可继续";
          return;
        }
        await discard(j);
        if (j.state==="cancelling") j.state="cancelled";
        else {
          j.state=error.conflict?"conflict":"error";
          j.error=error.name==="NotAllowedError"?"请重新授权目录":
            error.name==="TypeError"?"无法连接片源，请检查网络或跨域访问":error.message||"下载失败";
        }
      } finally {
        j.url=null;
        j.speed=0;
      }
    }
  }
  window.VividQueue=DownloadQueue;
})();
