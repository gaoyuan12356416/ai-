@echo off
setlocal
echo setupcomplete-enter>COM1
powercfg /change standby-timeout-ac 0
powercfg /change monitor-timeout-ac 0
set "POL=HKLM\Software\Policies\Google\Chrome"
reg add "%POL%" /v ProxyMode /t REG_SZ /d fixed_servers /f
reg add "%POL%" /v ProxyServer /t REG_SZ /d "http://10.0.2.100:8118" /f
msiexec.exe /i "C:\Windows\Setup\Scripts\Chrome.msi" /qn /norestart /l*v "C:\Windows\Temp\r01-install.log"
set "RC=%errorlevel%"
echo chrome-install-%RC%>COM1
copy /Y "C:\ProgramData\R01\R01Start.cmd" "%ProgramData%\Microsoft\Windows\Start Menu\Programs\Startup\R01Start.cmd"
exit /b 0
