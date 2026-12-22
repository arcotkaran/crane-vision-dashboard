@echo off
setlocal
cd /d "%~dp0"
if not defined PORT set "PORT=8050"

echo Starting the log watcher (imports bundles, re-parses when logs change)...
start "" /b python dashboard\parser.py --watch

start "" cmd /c "timeout /t 4 /nobreak >nul & start http://127.0.0.1:%PORT%"

echo Dashboard on http://127.0.0.1:%PORT% - close this window to stop it.
python dashboard\app.py
endlocal
