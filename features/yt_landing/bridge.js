  // YT accepts one first-party route. Incoming campaign fields cannot override it.
  async function resolve(q,source,signal,expected) {
    const args=new URLSearchParams({query:q,source});
    const channel=params.get('af_adset_id')||'';
    if(/^UC[\w-]{22}$/.test(channel))args.set('af_adset_id',channel);
    const payload=await json('/api/public/yt-code/resolve?'+args,signal,visit?{'X-YT-Visit':visit}:{});
    const item=payload.item;
    if(!payload.found || !item || !/^[\w-]{10,32}$/.test(item.content_id) ||
      (expected && item.content_id!==expected))throw Error('Invalid drama');
    const byCode=isCode(q),cid=item.content_id;
    if(byCode ? item.code!==q.toUpperCase() || item.route_mode!=='code_exact'
              : cid!==q || item.route_mode!=='generic_fallback')throw Error('Invalid selection');
    const url=new URL(item.target_url),fields=url.searchParams;
    if(url.origin+url.pathname!=='https://www.dramawavew2a.com/ads/101/2284/view' ||
      url.username||url.password||url.hash||fields.get('af_dp')!==cid||
      !fields.get('c')||!fields.get('af_c_id')||
      (byCode?!/^[1-9][0-9]*$/.test(fields.get('af_channel')):fields.get('af_channel')!==source))throw Error('Invalid YouTube route');
    let tl='';
    if(visit && window.crypto?.subtle){
      try{
        const key=[visit,source,item.route_mode,byCode?q.toUpperCase():'',cid].join('|');
        const digest=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(key));
        tl=Array.from(new Uint8Array(digest,0,12),x=>x.toString(16).padStart(2,'0')).join('');
        fields.set('af_adset',(fields.get('af_adset')||'')+'-yl1-'+tl);
      }catch(_){tl='';}
    }
    if(page.arm==='c'){
      const cfg=config.settings;
      if(cfg.source!==url.origin+url.pathname||String(cfg.row.stid)!=='2284')throw Error('Invalid site');
      const ua=navigator.userAgent,ip=page.viewer||'';
      const ios=ua.match(/(?:CPU (?:iPhone )?OS|iPhone OS) ([\d_]+)/i);
      const android=ua.match(/Android ([\d.]+)(?:;\s*(?:[a-z]{2}-[a-z]{2};\s*)?([^;)]+))?/i);
      const scheme=new URL('dramawave://dramawave.app');
      scheme.searchParams.set('redirect','/detail?id='+cid);
      const row={...cfg.row,dl:scheme.href,c:fields.get('c'),c_id:fields.get('af_c_id'),
        adset:fields.get('af_adset'),ads_id:fields.get('af_adset_id'),ad:fields.get('af_ad'),ad_id:fields.get('af_ad_id'),
        cl:fields.get('af_channel'),sub3:/^[0-9a-f:.]{3,45}$/i.test(ip)?ip:'',sub4:ua,
        ov:ios?ios[1].replace(/_/g,'.'):(android&&android[1]||''),
        md:ios?(/iPad/i.test(ua)?'ipad':'iphone'):(android&&android[2]||'').split(' Build/')[0].trim()};
      const direct=new URL(makeOneLink(row,cfg.pixel,fields,'',Date.now()));
      const deep=direct.searchParams.get('af_dp');
      if(!deep || deep!==direct.searchParams.get('deep_link_value') ||
          new URL(new URL(deep).searchParams.get('redirect'),'https://dramawave.app').searchParams.get('id')!==cid)throw Error('Invalid destination');
      return {...item,tl,target_url:direct.href};
    }
    return {...item,tl,target_url:url.href};
  }
