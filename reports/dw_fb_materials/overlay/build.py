"""Reproducible overlays on the checked, currently deployed FB sources only."""
from pathlib import Path
import hashlib

HERE = Path(__file__).resolve().parent
PREFIX = 'features/fb_video_publish/'
BASE = {
    PREFIX+'service.py':'7a589171216ed67890257a0e31e7eb2c30ae7bcd5b2c86eab417054767cc9ff1',
    PREFIX+'worker.py':'423c5fe3f36187c9dbf150590d0db42c6ab1d0cd611489f4844cdda7f596c810',
    PREFIX+'core.py':'a2bdfa66231ee210e1d53c7c3a2f466b49a2efbf2e455e40d811950cc571de5e',
    'static/fb-video-publish.js':'4c4632bd6902ac35904c0229e761f04531d776a4e155b291c9ae63f8a1c4d8da',
    'static/fb-video-publish.html':'917515113b64b184098c38a3552ff4581a5a8e5c99ea6b7477dd9dd45377b301',
}
ASSETS = ['fb-video-publish.js','fb-video-publish.html']


def edit(name,raw):
    if name==PREFIX+'dw_assets.py':
        if raw:
            raise RuntimeError('new file exists')
        return (HERE/'dw_assets.py').read_bytes()
    if hashlib.sha256(raw).hexdigest()!=BASE[name]:
        raise RuntimeError('source changed: '+name)
    text = raw.decode()

    def replace(before,after):
        nonlocal text
        if text.count(before)!=1:
            raise RuntimeError('missing or ambiguous hunk '+name)
        text = text.replace(before,after)

    if name==PREFIX+'service.py':
        replace('from .moboreels import contains','from .moboreels import contains\nfrom . import dw_assets')
        replace('        materials = self.resolve_pair_materials(actor, request["pairs"], request["material_ids"])',
                '''        ids = request["material_ids"]
        private = [mid for mid in ids if dw_assets.private(mid)]
        if private:
            if request["processing_mode"]!="original":
                raise DomainError("dw_original_only", "私有 B 组视频请使用原片发布", 409)
            configs = self.store.configs(actor)
            for pair in request["pairs"]:
                if dw_assets.private(pair["material_id"]) and contains(*manual_text(pair, configs.get(pair["page_id"], {}))):
                    raise DomainError("dw_wrong_product", "B 组 DramaWave 素材不可使用 Moboreels 推广链接", 409)
            materials = {mid:dw_assets.fetch(actor,mid)[0] for mid in private}
            regular = [mid for mid in ids if mid not in materials]
            if regular:
                materials.update(self.resolve_pair_materials(actor,request["pairs"],regular,configs=configs))
        else:
            materials = self.resolve_pair_materials(actor,request["pairs"],ids)''')
        replace('return self.store.draft(actor)\n','''result = self.store.draft(actor)
                return dict(result,draft=dw_assets.draft(result.get("draft"),actor))
''')
        replace('return self.store.draft(actor, payload["draft"])','return self.store.draft(actor, dw_assets.draft(payload["draft"]))')
    elif name==PREFIX+'worker.py':
        replace('from . import moboreels\n','from . import moboreels\nfrom . import dw_assets\n')
        replace('            snap, prepared = json.loads(task["snapshot_json"]), json.loads(task["prepared_json"])',
                '''            snap, prepared = json.loads(task["snapshot_json"]), json.loads(task["prepared_json"])
            delivery = ""
            private = dw_assets.private(task["material_id"])
            if private and (self.sources is None or task.get("source_kind")!="manual"):
                raise DomainError("dw_asset_scope","无法验证 B 组素材的发布权限",403)''')
        old = '''                fresh = self.sources.get_materials([task["material_id"]], need_desc=False,
                                                   enforce_blacklist=enforce_blacklist, manual=manual,
                                                   **material_policy)[task["material_id"]]'''
        replace(old,'''                if private:
                    fresh,delivery = dw_assets.for_execution(task,snap)
                else:
'''+ '\n'.join('    '+line for line in old.splitlines()))
        replace('self.graph.publish_video(task["page_id"], credential, media_url, task["caption"],',
                'self.graph.publish_video(task["page_id"], credential, delivery or media_url, task["caption"],')
    elif name==PREFIX+'core.py':
        replace('        return {**{k: row[k] for k in allowed}, "page": snap["page"], "material": snap["material"],',
                '''        prepared = json.loads(row["prepared_json"])
        if snap["material"].get("dw_private"):
            snap["material"].pop("media_url",None)
            prepared.pop("media_url",None)
        return {**{k: row[k] for k in allowed}, "page": snap["page"], "material": snap["material"],''')
        replace('"prepared": json.loads(row["prepared_json"]), "can_cancel":','"prepared": prepared, "can_cancel":')
    elif name.endswith('.js'):
        at = '    render();if(pending)await queryOperation();'
        replace(at,at+'\n'+(HERE/'import.js').read_text(encoding='utf-8').rstrip())
        replace('      renderPairs();renderCaption();', '''      renderPairs();renderCaption();
      const restricted=[...selected.keys()].some(id=>/^814[0-9]{10}$/.test(id));
      const random=document.querySelector('[name="processing"][value="random_overlay"]');
      random.disabled=restricted;
      const label=random.closest("label").querySelector("small");
      if (!label.dataset.original)label.dataset.original=label.textContent;
      label.textContent=restricted?"B 组私有素材使用原片发布，移除后可选随机加工":label.dataset.original;''')
    else:
        replace('fb-video-publish.js?v=20261214-page-ids-v1','fb-video-publish.js?v=20261215-dw-private-1')
    return text.encode()
