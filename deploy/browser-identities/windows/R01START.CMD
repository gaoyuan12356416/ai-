@echo off
setlocal
set "FOX=%LOCALAPPDATA%\FirefoxTest"
if not exist "%FOX%" mkdir "%FOX%"
if not exist "D:\firefox.exe" (
  echo firefox-media-missing>COM1
  exit /b 1
)
echo firefox-start>COM1
start "" "D:\firefox.exe" -no-remote -profile "%FOX%" "file:///C:/ProgramData/R01/ready.htm"
exit /b 0
