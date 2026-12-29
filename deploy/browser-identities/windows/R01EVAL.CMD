@echo off
setlocal
rem One online activation attempt using only the official evaluation license.
cd /d "%SystemRoot%\System32"
schtasks.exe /delete /tn R01Evaluate /f >nul
echo evaluation-start>COM1
netsh.exe winhttp set proxy 10.0.2.100:8118 >nul
if errorlevel 1 (
  echo evaluation-proxy-failed>COM1
  exit /b 1
)
cscript.exe //nologo "%SystemRoot%\System32\slmgr.vbs" /ato >C:\Windows\Setup\Scripts\R01Eval.log 2>&1
set "RC=%errorlevel%"
netsh.exe winhttp reset proxy >nul
>COM1 echo evaluation-proxy-reset-%errorlevel%
>COM1 echo evaluation-result-%RC%
powershell.exe -NoProfile -NonInteractive -Command "$l = Get-CimInstance SoftwareLicensingProduct -Filter 'PartialProductKey IS NOT NULL' | Where-Object { $_.ApplicationID -eq '55c92734-d682-4d71-983e-d6ec3f16059f' -and $_.LicenseStatus -eq 1 }; if ($l) { exit 0 } else { exit 1 }"
if errorlevel 1 (
  echo evaluation-unconfirmed>COM1
) else (
  echo evaluation-licensed>COM1
)
exit /b 0
