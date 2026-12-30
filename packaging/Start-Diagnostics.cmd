@echo off
setlocal
cd /d "%~dp0"
if not exist "EvoQuant.exe" (
  echo EvoQuant.exe is missing. Extract the entire official ZIP first.
  pause
  exit /b 1
)
if not exist "_internal\" (
  echo Runtime files are missing. Extract the entire official ZIP; keep _internal beside EvoQuant.exe.
  pause
  exit /b 1
)
set "report=%TEMP%\EvoQuant-startup-%RANDOM%-%RANDOM%.json"
start "" /wait "%~dp0EvoQuant.exe" --startup-check --receipt "%report%"
if not exist "%report%" (
  echo The executable could not create the local diagnostic report. Check the extraction or system error message.
  pause
  exit /b 2
)
start "" notepad.exe "%report%"
