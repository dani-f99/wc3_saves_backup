@echo off
rem Starts WC3 Save Backup in the background and opens it in your browser.
rem If it is already running, this just opens the page again.
cd /d "%~dp0"

where pyw >nul 2>nul
if %errorlevel%==0 (
  start "" pyw -3 "%~dp0wc3backup.py"
  exit /b
)
where pythonw >nul 2>nul
if %errorlevel%==0 (
  start "" pythonw "%~dp0wc3backup.py"
  exit /b
)
where python >nul 2>nul
if %errorlevel%==0 (
  python "%~dp0wc3backup.py"
  exit /b
)
echo Python 3 was not found.
echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
pause
