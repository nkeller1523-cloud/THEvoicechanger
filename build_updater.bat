@echo off
cd /d "%~dp0"
title Build updater.exe
if not exist venv\Scripts\python.exe (
  where py >nul 2>nul && (py -3 -m venv venv) || (python -m venv venv)
)
venv\Scripts\python.exe -m pip install --upgrade pyinstaller
venv\Scripts\python.exe -m PyInstaller --onefile --noconsole --name updater --distpath "%~dp0." --workpath "%~dp0build\updater" --specpath "%~dp0build" "%~dp0updater.py"
if exist updater.exe (echo. & echo updater.exe is ready in this folder.) else (echo. & echo Build failed - read the messages above.)
pause
