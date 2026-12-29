@echo off
setlocal
set "CHROME=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if not exist "%CHROME%" (
  echo chrome-missing>COM1
  exit /b 1
)
echo desktop-ready>COM1
start "" "%CHROME%" --no-first-run --no-default-browser-check --start-maximized --proxy-server=http://10.0.2.100:8118 "file:///C:/ProgramData/R01/ready.htm"
exit /b 0
