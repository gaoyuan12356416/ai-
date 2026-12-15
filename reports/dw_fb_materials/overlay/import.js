    async function importFromReport(){
      const match=/^#dwfb=(814[0-9]{10})$/.exec(location.hash);
      if(!match)return;
      const id=match[1], notice=document.createElement("div");
      notice.className="notice";
      notice.setAttribute("role","status");
      $("selectedMaterials").before(notice);
      if(pending||legacyDraft){
        notice.textContent="请先核对待确认的操作或转换旧草稿，再从 B 组报表带入。当前草稿已保留。";
        return;
      }
      notice.textContent="正在从广告预览准备 B 组素材，优先高清。校验完成后会自动选中。";
      $("publishFields").disabled=$("preflight").disabled=$("saveDraft").disabled=true;
      try {
        for(let n=0;n<180;n++){
          const r=await fetch("/reports/dw-fb-materials/asset-status",{method:"POST",credentials:"same-origin",
            headers:{"Content-Type":"application/json"},cache:"no-store",body:JSON.stringify({id})});
          if(!r.ok){
            if(r.status===403)throw Error("当前账号不属于 114 组，无法带入 B 组素材。");
            if(r.status===401)throw Error("登录已过期，请重新登录后从 B 组报表带入。");
            if([400,404,409].includes(r.status))throw Error(await r.text());
            throw Error("B 组素材暂不可用，请刷新重试。");
          }
          const data=await r.json();
          if(data.state==="ready"){
            const m=data.material;
            if(m?.material_id!==id)throw Error("素材编号不一致，请从报表重新选择。");
            if(processing!=="original" && selected.size && !confirm("私有素材使用原片发布。将本次草稿的加工方式切换为原片并带入素材？")){
              notice.textContent="已保留原草稿，未带入 B 组素材。";
              return;
            }
            processing="original";
            selected.set(id,m);
            touch();
            history.replaceState(null,"",location.pathname+location.search);
            notice.textContent="已带入 B 组素材 · "+m.quality+" · "+m.width+" × "+m.height+
              (m.has_audio?"":" · 无音轨")+"。请核对已选素材和 Page，确认后才会提交。";
            return;
          }
          await new Promise(resolve=>setTimeout(resolve,Math.min(5000,1600+n*400)));
        }
        throw Error("素材仍在准备，请刷新查看进度。");
      } catch(e) {
        notice.classList.add("warning");
        notice.textContent=e instanceof TypeError?"网络异常，请刷新重试。":e.message;
      } finally {
        render();
      }
    }
    await importFromReport();
