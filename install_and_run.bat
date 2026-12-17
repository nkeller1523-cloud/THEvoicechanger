@echo off
setlocal
cd /d "%~dp0"
title THE VOICE CHANGER - setup

set PY=
where py >nul 2>nul && set PY=py -3
if "%PY%"=="" (where python >nul 2>nul && set PY=python)
if "%PY%"=="" (
  echo.
  echo Python 3.10 or newer was not found.
  echo Install it from https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^), then run this file again.
  pause
  exit /b 1
)

if not exist venv\Scripts\python.exe (
  echo Creating virtual environment...
  %PY% -m venv venv
  if errorlevel 1 ( echo Could not create the venv. & pause & exit /b 1 )
)

if not exist venv\.installed (
  echo Installing packages ^(first run only^)...
  venv\Scripts\python.exe -m pip install --upgrade pip
  venv\Scripts\python.exe -m pip install -r requirements.txt
  if errorlevel 1 ( echo Package install failed. Check your internet connection and run again. & pause & exit /b 1 )
  echo done> venv\.installed
)

echo Launching...
venv\Scripts\python.exe main.py
if errorlevel 1 ( echo. & echo The app closed with an error - read the message above. & pause )
endlocal
