@echo off
setlocal
cd /d "%USERPROFILE%\.dot-conductor" || goto :missing
if not exist "app\conductor\manage.py" goto :missing
"bridge\.venv\Scripts\python.exe" -I -c "import sys;sys.path.insert(0,'app');from conductor.manage import main;main()" open
if errorlevel 1 goto :missing
exit /b 0
:missing
echo See docs/online.md to configure Dot Conductor Live.
pause
exit /b 1
