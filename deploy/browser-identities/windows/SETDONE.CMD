@echo off
setlocal
echo setupcomplete-enter>COM1
powercfg /change standby-timeout-ac 0
powercfg /change monitor-timeout-ac 0
powercfg /setacvalueindex SCHEME_CURRENT SUB_BUTTONS PBUTTONACTION 3
powercfg /setactive SCHEME_CURRENT
set "POL=HKLM\Software\Policies\Google\Chrome"
reg add "%POL%" /v ProxyMode /t REG_SZ /d fixed_servers /f
reg add "%POL%" /v ProxyServer /t REG_SZ /d "http://10.0.2.100:8118" /f
msiexec.exe /i "C:\Windows\Setup\Scripts\Chrome.msi" /qn /norestart /l*v "C:\Windows\Temp\r01-install.log"
set "RC=%errorlevel%"
>COM1 echo chrome-install-%RC%
copy /Y "C:\ProgramData\R01\R01Start.cmd" "%ProgramData%\Microsoft\Windows\Start Menu\Programs\Startup\R01Start.cmd"
rem Setup is offline. Only the next boot has the private proxy.
schtasks /create /tn R01Evaluate /sc ONSTART /delay 0001:00 /ru SYSTEM /tr C:\Windows\Setup\Scripts\R01Eval.cmd
>COM1 echo activation-task-%errorlevel%
exit /b 0
