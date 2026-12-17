@echo off
cd /d "%~dp0"
if exist venv\Scripts\pythonw.exe ( start "" venv\Scripts\pythonw.exe updater.py ) else ( py -3 updater.py )
