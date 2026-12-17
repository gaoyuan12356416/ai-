  // Build from the verified resolver output. Never merge browser attribution or click parameters.
  async function resolve(q, source, signal, expected, initial) {
    const yt = entry === '/yt' || entry === '/yt-code';
    const site = yt ? '2284' : '2250';
    const base = 'https://www.dramawavew2a.com/ads/101/'+site+'/view';
    const byCode = isCode(q);
    let item;
    const card = !yt && modern && initial && source === 'Search' &&
      config.pinned.find(c => q === c.code || q === c.content_id);
    if (card) {
      const type = byCode ? 'code' : 'content_id';
      const args = new URLSearchParams({af_c_id:card.routes[type].af_c_id,af_dp:card.content_id});
      item = {...card,query_type:type,route_mode:byCode?'code_exact':'published_clone',target_url:base+'?'+args};
    } else {
      const endpoint = '/api/public/'+(yt?'yt':'tt')+'-code/resolve?';
      const payload = await json(endpoint + new URLSearchParams({query:q,source}),signal,
        visit ? {[yt?'X-YT-Visit':'X-TT-Visit']:visit} : {});
      if (!payload || !payload.found || !payload.item) throw Error('No result');
      item = payload.item;
    }
    const cid = item.content_id;
    if (!/^[\w-]{10,32}$/.test(cid) || (expected && expected!==cid) ||
        !['Search','Featured'].includes(source) ||
        (byCode ? item.query_type!=='code' || item.code!==q.toUpperCase() || item.route_mode!=='code_exact'
                : item.query_type!=='content_id' || cid!==q ||
                  !(yt?['generic_fallback']:['generic_fallback','published_clone']).includes(item.route_mode))) {
      throw Error('Invalid selection');
    }
    const url = new URL(item.target_url), fields = url.searchParams;
    if (url.origin+url.pathname!==base || url.username || url.password || url.hash ||
        Array.from(fields).length!==2 || fields.get('af_dp')!==cid ||
        !/^[\w-]{1,128}$/.test(fields.get('af_c_id')||'')) throw Error('Invalid destination');
    let tl = '';
    if (visit && window.crypto?.subtle) {
      try {
        const key=[visit,source,item.route_mode,byCode?q.toUpperCase():'',cid].join('|');
        const hash=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(key));
        tl=Array.from(new Uint8Array(hash,0,12),x=>x.toString(16).padStart(2,'0')).join('');
        fields.set('af_adset',(yt?'-yl2-':'-tl2-')+tl);
      } catch (_) { tl=''; }
    }
    if (page.arm!=='c') return {...item,tl,target_url:url.href};
    const cfg=config.settings;
    if (cfg.source!==base || String(cfg.row.stid)!==site) throw Error('Invalid site');
    const direct=makeOneLink(cfg.row,cfg.pixel,fields,'',Date.now());
    return {...item,tl,target_url:direct};
  }
