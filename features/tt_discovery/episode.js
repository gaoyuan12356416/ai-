function createEpisodePlayer($, video, site) {
  const chinese=/^zh/i.test(document.documentElement.lang);
  const words=chinese
    ? ['试看第 1 集','第 1 集','首帧','卡顿','次','点此继续播放','重新加载','准备播放…','兼容模式']
    : ['Play Ep. 1','Episode 1','First frame','Stalls','','Tap to play','Retry','Loading…','MP4'];
  const meter=document.createElement('div');
  meter.id='episodeMeters';
  meter.hidden=true;
  const values=Array.from({length:3},()=>{
    const cell=document.createElement('span');
    meter.append(cell);
    return cell;
  });
  const retry=document.createElement('button');
  retry.type='button';
  retry.id='episodeRetry';
  retry.hidden=true;
  video.after(meter,retry);
  const style=document.createElement('style');
  style.textContent=[
    '#episodeMeters:not([hidden]){display:flex;justify-content:space-between;align-items:center;gap:5px;direction:ltr;font-variant-numeric:tabular-nums;color:#cfccd6;margin:11px 0 2px;font-size:clamp(11px,3.3vw,13px)}',
    '#episodeMeters span:first-child{color:#ffadc0;font-weight:650}',
    '#episodeRetry:not([hidden]){display:block;color:white;font-size:14px;font-weight:650;margin:10px auto;padding:9px 22px;border-radius:22px;background:#c42657}',
    '#movie.episode #video{height:min(54dvh,155vw);max-height:54dvh;aspect-ratio:9/16}',
    '#movie.episode #movieTitle{margin:12px 0 5px;white-space:nowrap;text-overflow:ellipsis;overflow:hidden}',
    '#sheet:has(#movie.episode:not([hidden])) .sheetHead{margin-bottom:12px}',
    '@media(max-height:640px){#movie.episode #video{height:46dvh}}'
  ].join('\n');
  document.head.append(style);
  let library=null, active=null;
  function playerScript(){
    if(!library) library=new Promise(resolve=>{
      const script=document.createElement('script');
      script.src=site.base+'hls.light.min.js';
      script.onload=()=>resolve(window.Hls);
      script.onerror=()=>resolve(null);
      document.head.append(script);
    });
    return library;
  }
  function supports(id){return site.ids.includes(id);}
  function warm(q){
    const i=site.codes.indexOf(q.toUpperCase());
    const id=i<0?q:site.ids[i];
    if(supports(id))prepare(id);
  }
  function clear(){
    const old=active;
    active=null;
    if(old){
      old.ac.abort();
      if(old.frameId!=null && video.cancelVideoFrameCallback) video.cancelVideoFrameCallback(old.frameId);
      if(old.hls) old.hls.destroy();
      video.onplaying=null;
      video.pause();
      video.removeAttribute('src');
      video.load();
    }
    meter.hidden=true;
    retry.hidden=true;
    $('movie').classList.remove('episode');
    video.preload='none';
  }
  function draw(s){
    if(active!==s || !s.tapped)return;
    const short=Math.min(video.videoWidth,video.videoHeight);
    values[0].textContent=short ? short+'p'+(s.mode==='mp4'?' · '+words[8]:'') : words[7];
    values[1].textContent=words[2]+' '+(s.frame==null?'—':(s.frame/1000).toFixed(2)+'s');
    values[2].textContent=words[3]+' '+s.stalls+words[4];
    meter.dataset.mode=s.mode;
    meter.dataset.stalls=String(s.stalls);
    meter.dataset.firstFrameMs=s.frame==null?'':String(s.frame);
  }
  function retryButton(s,message,action){
    if(s!==active || !s.tapped)return;
    retry.textContent=message;
    retry.hidden=false;
    retry.onclick=()=>{if(s===active){retry.hidden=true;action();}};
  }
  function play(s){
    if(active!==s || !s.tapped || !s.ready)return;
    if(s.hls){
      s.hls.loadLevel=-1;
      s.hls.autoLevelCapping=-1;
      s.hls.config.maxBufferLength=18;
      s.hls.config.maxMaxBufferLength=24;
      s.hls.config.maxBufferSize=4*1024*1024;
    }
    if(!s.frameId && s.frame==null && video.requestVideoFrameCallback){
      s.frameId=video.requestVideoFrameCallback(()=>{
        if(active!==s)return;
        s.frame=Math.max(0,Math.round(performance.now()-s.tapped));
        draw(s);
      });
    }
    const mode=s.mode;
    video.play().catch(e=>{
      if(active!==s || mode!==s.mode || e.name==='AbortError')return;
      if(e.name==='NotAllowedError') retryButton(s,words[5],()=>play(s));
      else fallback(s);
    });
  }
  function fallback(s){
    if(active!==s)return;
    if(s.mode==='mp4'){
      retryButton(s,words[6],()=>{video.load();play(s);});
      return;
    }
    const resume=video.currentTime;
    s.mode='mp4';
    if(s.hls){s.hls.destroy();s.hls=null;}
    video.preload='metadata';
    if(resume>0)video.addEventListener('loadedmetadata',()=>{
      if(active===s && resume<video.duration)video.currentTime=resume;
    },{once:true,signal:s.ac.signal});
    video.src=s.path+'mobile.mp4';
    s.ready=true;
    draw(s);
    play(s);
  }
  function prepare(id){
    if(active && active.id===id)return;
    clear();
    if(!supports(id))return;
    const s=active={id,path:site.base+id+'/',ac:new AbortController(),ready:false,
      mode:'loading',hls:null,tapped:0,frame:null,playing:false,waiting:false,stalls:0,seeking:false};
    const on=(evt,fn)=>video.addEventListener(evt,()=>{if(active===s)fn();},{signal:s.ac.signal});
    on('playing',()=>{
      s.waiting=false;s.playing=true;s.seeking=false;retry.hidden=true;
      if(!video.requestVideoFrameCallback && s.tapped && s.frame==null)s.frame=Math.round(performance.now()-s.tapped);
      draw(s);
    });
    on('resize',()=>draw(s));
    on('seeking',()=>{s.seeking=true;s.waiting=false;});
    on('seeked',()=>{s.seeking=false;});
    on('waiting',()=>{
      if(!s.playing || s.waiting || s.seeking || video.seeking || video.paused || video.ended)return;
      s.waiting=true;s.stalls++;draw(s);
    });
    on('error',()=>{if(video.error)fallback(s);});
    const native=video.canPlayType('application/vnd.apple.mpegurl') &&
      (/iPhone|iPad|iPod/.test(navigator.userAgent) ||
       (navigator.vendor==='Apple Computer, Inc.' && !/Chrome|Chromium/.test(navigator.userAgent)));
    if(native){
      s.mode='native';
      video.preload='auto';
      video.src=s.path+'master.m3u8';
      s.ready=true;
      return;
    }
    // Warm at most the opening two segments on MSE until the user taps Play.
    const lib=playerScript();
    // Preload only after the page is interactive. Avoid serial playlist RTTs.
    for(const file of ['master.m3u8','360/stream.m3u8','360/s0000.ts']){
      const link=document.createElement('link');
      link.rel='preload';link.as='fetch';link.crossOrigin='anonymous';
      link.fetchPriority='low';link.href=s.path+file;
      document.head.append(link);
      s.ac.signal.addEventListener('abort',()=>link.remove(),{once:true});
    }
    lib.then(Hls=>{
      if(s!==active)return;
      if(!Hls || !Hls.isSupported()){
        if(video.canPlayType('application/vnd.apple.mpegurl')){
          s.mode='native';video.preload='auto';video.src=s.path+'master.m3u8';
          s.ready=true;play(s);return;
        }
        fallback(s);return;
      }
      s.mode='hls';
      const h=s.hls=new Hls({enableWorker:true,startLevel:0,backBufferLength:12,
        maxBufferLength:3,maxMaxBufferLength:3,maxBufferSize:120000,
        abrEwmaDefaultEstimate:400000,abrBandWidthUpFactor:0.65,
        abrBandWidthFactor:0.85,startFragPrefetch:true});
      h.on(Hls.Events.ERROR,(_e,data)=>{
        if(active===s && s.hls===h && data.fatal)fallback(s);
      });
      h.on(Hls.Events.MANIFEST_PARSED,()=>{
        if(active!==s || s.hls!==h)return;
        if(!s.tapped){h.autoLevelCapping=0;h.loadLevel=0;}
        s.ready=true;
        play(s);
      });
      h.loadSource(s.path+'master.m3u8');
      h.attachMedia(video);
    }).catch(()=>fallback(s));
  }
  function open(id){
    prepare(id);
    const s=active;
    s.tapped=performance.now();
    meter.hidden=false;
    $('movie').classList.add('episode');
    draw(s);
    play(s);
    if(s.mode==='mp4' && video.error)retryButton(s,words[6],()=>{video.load();play(s);});
  }
  return {clear,prepare,warm,open,supports,label:words[0],title:words[1]};
}
