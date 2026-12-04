@echo off
rem Starts the Jumping Coach and opens the dashboard in the browser.
rem Stop it with Ctrl+C in this window.
cd /d "%~dp0"
start "" cmd /c "timeout /t 14 >nul & start http://127.0.0.1:8000"
uv run python -m app.main %*
