"""Scoped overlay for owner-projected account pool status. No ledger writes."""
import json
from pathlib import Path
import py_compile
import shutil
import subprocess


def switch(link, target):
    tmp=link.with_name(link.name+'.ports-repair');tmp.symlink_to(target);tmp.replace(link)


def main():
    source=Path(__file__).resolve().parents[1]
    commit=subprocess.check_output(['git','-C',str(source),'rev-parse','HEAD'],text=True).strip()
    assert not subprocess.check_output(['git','-C',str(source),'status','--porcelain'],text=True).strip()
    root=Path('/mnt/data-disk/x-api-alignment-20261207');release=root/'releases'/commit[:12]
    release.mkdir(mode=0o755)
    links={'owner':Path('/opt/x-post-automation/current'),'tag':Path('/opt/x-tag-publisher/current')}
    previous={key:str(link.resolve()) for key,link in links.items()}
    for key,link in links.items():
        subprocess.run(['cp','-a','--reflink=auto',str(link.resolve()),str(release/key)],check=True)
    oauth=release/'owner/features/x_accounts/oauth_service.py'
    text=oauth.read_text();a=text.index('def list_accounts(');b=text.index('\ndef find_account(',a)
    reference=(source/'features/x_accounts/oauth_service.py').read_text()
    x=reference.index('def list_accounts(');y=reference.index('\ndef find_account(',x)
    # Baseline list function must differ only in the two intended additions.
    old=text[a:b];new=reference[x:y]
    addition='''            try:
                personal_pool_ids = {int(row[0]) for row in conn.execute(
                    "SELECT DISTINCT account_id FROM x_video_publish_pool WHERE status='enabled'")}
            except sqlite3.Error:
                personal_pool_ids = None
'''
    field='''        item["personal_pool_enabled"] = (account_id in personal_pool_ids
                                         if personal_pool_ids is not None else None)
'''
    assert new.replace(addition,'').replace(field,'') == old
    oauth.write_text(text[:a]+new+text[b:])
    target=release/'tag/features/x_tag_publish/account_ports.py'
    shutil.copy2(source/'features/x_tag_publish/account_ports.py',target)
    for p in [oauth,target]:py_compile.compile(str(p),doraise=True)
    (root/'pool-ports-deployment.json').write_text(json.dumps({'commit':commit,'previous':previous,'release':str(release)},indent=2))
    subprocess.run(['systemctl','stop','x-post-automation.service'],check=True)
    try:
        switch(links['owner'],release/'owner')
        subprocess.run(['systemctl','start','x-post-automation.service'],check=True)
    except BaseException:
        switch(links['owner'],previous['owner'])
        subprocess.run(['systemctl','start','x-post-automation.service'],check=True)
        raise
    # Only the gateway imports account_ports; live publishers keep their modules.
    switch(links['tag'],release/'tag')
    subprocess.run(['systemctl','restart','x-tag-gateway.service'],check=True)
    rollback=root/'rollback-pool-ports.sh'
    rollback.write_text('#!/bin/sh\nset -eu\nsystemctl stop x-post-automation.service\nln -sfn '+previous['owner']+' '+str(links['owner'])+'\nsystemctl start x-post-automation.service\nln -sfn '+previous['tag']+' '+str(links['tag'])+'\nsystemctl restart x-tag-gateway.service\npython3 /opt/publish-scheduler-health/current/scripts/publish_scheduler_health.py restore --baseline '+str(root/'schedulers-before.json')+' --wait-seconds 25 --output '+str(root/'schedulers-pool-rollback.json')+'\n')
    rollback.chmod(0o700)
    print(json.dumps({'commit':commit,'release':str(release)}))


if __name__=='__main__':main()
