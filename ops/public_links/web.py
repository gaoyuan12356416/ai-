"""Stage TT snapshot builds and YT bundles without changing either public page."""
import json
import os
from pathlib import Path
import shutil
import sys
from integrate import HERE,ROOTS,install,once,replace,sha

BASE=Path('/mnt/data-disk/tt-resource-discovery')


def patch_tt_build(s):
    i=s.index('def resolver_guard(')
    s=s[:i]+s[s.index('def experiment(',i):]
    s=once(s,"    return dict(settings=cfg,episodes=",'''    from features.public_link_ids import pinned_id
    for card in pinned:
        card['routes']={k:{'af_c_id':pinned_id('2250',f,card['content_id'])} for k,f in card['routes'].items()}
    return dict(settings=cfg,episodes=''')
    s=once(s,"[resolver_guard(bridge_files[0]),(STATIC/'onelink.js').read_bytes(),","[(STATIC/'onelink.js').read_bytes(),")
    return once(s,'''viewer=' data-viewer="__TT_VIEWER__"' if arm=='c' else ''\n''',"viewer=''\n")


def transformed(tag,rel,text):
    resolver=(HERE/'resolver.js').read_text()
    if rel.endswith('/client.js'):
        return text[:text.index('  function bridge()')]+resolver+text[text.index('  function closeSuggest()'):]
    if rel.endswith('/build.py'):
        return patch_tt_build(text)
    if rel.endswith('/onelink.js'):
        return (HERE/'direct.js').read_text()
    if rel.endswith('/bridge.js'):
        return resolver
    if rel.endswith('/pages.py'):
        # Never print a visitor address in the public document.
        return once(text,".replace('__YT_VIEWER__',viewer)",".replace('__YT_VIEWER__','')")
    raise ValueError(rel)


def prepare(folder,tag,root):
    stage=folder/tag
    if (stage/'manifest.json').exists():
        raise FileExistsError(stage)
    targets=['features/tt_discovery/onelink.js']
    if tag=='tt':
        targets+=['features/tt_discovery/client.js','features/tt_discovery/build.py']
    else:
        targets+=['features/yt_landing/bridge.js','features/yt_landing/pages.py']
    manifest={}
    for rel in targets:
        path=root/rel
        old=path.read_bytes()
        body=transformed(tag,rel,old.decode().replace('\r\n','\n')).encode()
        if rel.endswith('.py'):compile(body,rel,'exec')
        for new,data in [('old',old),('new',body)]:
            file=stage/new/rel
            file.parent.mkdir(parents=True,exist_ok=True)
            file.write_bytes(data)
        manifest[rel]=[sha(old),sha(body)]
    (stage/'manifest.json').write_text(json.dumps(dict(root=str(root),files=manifest),indent=2))
    candidate=stage/'candidate'
    candidate.mkdir()
    # Overlay the staged changes on copies of the three small source folders. No business data.
    (candidate/'features').mkdir()
    for p in (root/'features').iterdir():
        if p.name=='__pycache__':continue
        target=candidate/'features'/p.name
        if p.name in ('tt_discovery','yt_landing'):
            shutil.copytree(p,target,ignore=shutil.ignore_patterns('__pycache__'))
        else:
            target.symlink_to(p)
    (candidate/'static').symlink_to(root/'static')
    for rel in targets:shutil.copy2(stage/'new'/rel,candidate/rel)
    shutil.copyfile(HERE/'public_link_ids.py',candidate/'features'/'public_link_ids.py') if not (candidate/'features'/'public_link_ids.py').exists() else None
    print(tag,'candidate',candidate)


def flip(folder,version):
    import re
    if not re.fullmatch('[0-9a-f]{24}',version):
        raise ValueError('snapshot version')
    target=BASE/'snapshots'/version
    manifest=json.loads((target/'manifest.json').read_text())
    if manifest['version']!=version or not (target/'html'/'a-en.html').exists():
        raise ValueError('bad snapshot')
    previous=(BASE/'current').resolve()
    if not (folder/'previous').exists():
        (folder/'previous').write_text(previous.name)
    tmp=BASE/('.activate-'+str(os.getpid()))
    tmp.symlink_to(target)
    tmp.replace(BASE/'current')
    print('snapshot',previous.name,'->',version)


if __name__=='__main__':
    mode,location,*tags=sys.argv[1:]
    folder=Path(location)
    if mode=='flip':
        flip(folder,tags[0])
    else:
        for tag in tags or ('tt','yt'):
            root=Path(ROOTS[tag]).resolve()
            if mode=='prepare':prepare(folder,tag,root)
            elif mode in ('activate','rollback'):install(folder,tag,root,mode=='rollback')
            else:raise ValueError('operation')
