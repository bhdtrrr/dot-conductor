@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv || goto :fail
)
".venv\Scripts\python.exe" -c "import webview" 2>nul || (
  ".venv\Scripts\python.exe" -m pip install ".[desktop]" || goto :fail
)
".venv\Scripts\python.exe" -m conductor || goto :fail
exit /b 0
:fail
echo Install Python 3.11+ and WebView2 Runtime. See README.md.
pause
exit /b 1
