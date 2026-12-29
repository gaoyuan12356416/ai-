@echo off
setlocal
set "SRC=%~dp0"
mkdir C:\Windows\Setup\Scripts 2>nul
mkdir C:\ProgramData\R01 2>nul
copy /Y "%SRC%SETDONE.CMD" C:\Windows\Setup\Scripts\SetupComplete.cmd
copy /Y "%SRC%R01EVAL.CMD" C:\Windows\Setup\Scripts\R01Eval.cmd
copy /Y "%SRC%READY.HTM" C:\ProgramData\R01\ready.htm
copy /Y "%SRC%R01START.CMD" C:\ProgramData\R01\R01Start.cmd
copy /Y "%SRC%CHROME.MSI" C:\Windows\Setup\Scripts\Chrome.msi
echo specialize-complete>COM1
exit /b 0
