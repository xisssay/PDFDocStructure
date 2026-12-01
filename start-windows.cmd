@echo off
setlocal
set "pdf="
if not "%~1"=="" set "pdf=%~f1"
pushd "%~dp0" || exit /b 1
if not exist ".venv\Scripts\python.exe" (
  echo Complete the Windows setup in README.md first.
  pause
  exit /b 1
)
if defined pdf (
  ".venv\Scripts\python.exe" gui.py "%pdf%"
) else (
  ".venv\Scripts\python.exe" gui.py
)
if errorlevel 1 (
  pause
  exit /b 1
)
popd
