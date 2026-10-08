@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" "desktop_gui.py" "%~1"
) else (
  python desktop_gui.py "%~1"
)
