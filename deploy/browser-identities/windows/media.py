"""Create one temporary, private answer ISO for an empty VM only."""
from pathlib import Path
import secrets, os, subprocess, json, tempfile, xml.etree.ElementTree as ET
base = Path(__file__).resolve().parent
out = Path("/vm")
os.umask(0o077)
if any((out / f).exists() for f in ("system.qcow2","firstboot.iso","local-accounts.json")):
    raise SystemExit("Already initialized, keep existing guest")
def password():
    return "W8!" + secrets.token_hex(16) + "z"
accounts = dict(admin=password(), user=password())
answer = (base / "autounattend.xml.in").read_text().replace("@ADMIN@",accounts["admin"]).replace("@USER@",accounts["user"])
ET.fromstring(answer)
with tempfile.TemporaryDirectory() as path:
    path = Path(path)
    (path/"Autounattend.xml").write_text(answer, newline="\r\n")
    for file in ("R01SET.CMD","R01START.CMD","SETDONE.CMD","R01EVAL.CMD","READY.HTM"):
        (path/file).write_text((base/file).read_text(), newline="\r\n")
    (out/"local-accounts.json").write_text(json.dumps(accounts))
    subprocess.run(["xorriso","-as","mkisofs","-quiet","-J","-r","-iso-level","3",
                    "-V","SETUP","-o",str(out/"firstboot.iso"),"-graft-points",
                    "/="+str(path),"/CHROME.MSI=/media/chrome.msi"],check=True)
subprocess.run(["qemu-img","create","-f","qcow2","-o","preallocation=metadata",
                str(out/"system.qcow2"),"64G"],check=True)
