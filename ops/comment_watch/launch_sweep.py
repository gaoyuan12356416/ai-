"""Start separate resumable units from a pinned release. No shared service restart."""
from install import SRC,BASE,BACK,FILES,POLICY,source,run,output,sp,shutil,sqlite3,sys
from backfill import RUN

def launch(k):
    assert k in ('fb','youtube')
    name='comment-watch-'+RUN+'-'+k
    if sp.call(['systemctl','is-active','--quiet',name])==0:
        print(name,'already active');return
    dest=BACK/RUN
    dest.mkdir(mode=0o700,exist_ok=True)
    if not (dest/'rules.json').exists():shutil.copyfile(POLICY,dest/'rules.json')
    db=dest/(k+'-before.sqlite3')
    if not db.exists():
        with source(BASE/k/'events.sqlite3') as src,sqlite3.connect(str(db)+'.part') as dst:
            src.backup(dst)
        (dest/(db.name+'.part')).replace(db)
    cmd=['systemd-run','--unit='+name,'--collect','--property=WorkingDirectory='+str(SRC),
        '--property=SupplementaryGroups=comment-watch','--property=UMask=0027','--property=Restart=on-failure',
        '--property=RestartSec=35s','--property=TimeoutStopSec=infinity','--property=NoNewPrivileges=yes',
        '--property=ProtectSystem=full','--property=PrivateTmp=yes','--property=Nice=8']
    for f in FILES[k]:cmd+=['--property=EnvironmentFile='+f]
    run(*cmd,'/usr/bin/python3','-B','-u',SRC/'backfill.py',k)

if __name__=='__main__':
    for key in sys.argv[1:]:launch(key)
