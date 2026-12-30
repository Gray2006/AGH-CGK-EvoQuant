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
start "" "%~dp0EvoQuant.exe" --native-page dashboard
