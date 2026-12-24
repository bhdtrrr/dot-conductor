@echo off
setlocal
cd /d "%~dp0" || goto :fail
".venv\Scripts\python.exe" -c "import sys" >nul 2>nul && goto :desktop
where.exe py >nul 2>nul && (
  py -3 -m venv .venv && goto :desktop
)
rem A Codex desktop installation can include Python without the py launcher.
for /f "delims=" %%I in ('powershell.exe -NoProfile -Command "(Get-AppxPackage -Name OpenAI.CodexPrimaryRuntime* | Sort-Object { [version]$_.Version } -Descending | Select-Object -First 1).InstallLocation"') do (
  "%%I\dependencies\python\python.exe" -m venv .venv && goto :desktop
)
echo Python 3.11 or newer is required.
goto :fail
:desktop
".venv\Scripts\python.exe" -c "import webview" 2>nul || (
  ".venv\Scripts\python.exe" -m pip install ".[desktop]" || goto :fail
)
where.exe codex >nul 2>nul || (
  for /f "delims=" %%I in ('powershell.exe -NoProfile -Command "(Get-AppxPackage -Name OpenAI.Codex).InstallLocation"') do set "PATH=%%I\app\resources;%PATH%"
)
where.exe codex >nul 2>nul || (
  echo Codex CLI not found. Install Codex and sign in first.
  goto :fail
)
".venv\Scripts\python.exe" -m conductor --local-codex --workspace "." || goto :fail
exit /b 0
:fail
echo See README.md for setup instructions.
pause
exit /b 1
