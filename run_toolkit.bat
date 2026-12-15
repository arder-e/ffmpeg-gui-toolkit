@echo off
setlocal
set "SCRIPT=%~dp0ffmpeg_toolkit.py"

set "PYW=%LOCALAPPDATA%\Programs\Python\Python312\pythonw.exe"
if exist "%PYW%" goto RUN

for /f "delims=" %%i in ('where pythonw 2^>nul') do (
  set "PYW=%%i"
  goto RUN
)

for /f "delims=" %%i in ('where python 2^>nul') do (
  set "PYW=%%i"
  goto RUN
)

echo Cannot find Python 3 with tkinter support.
powershell -NoProfile -ExecutionPolicy Bypass -Command "[void][System.Reflection.Assembly]::LoadWithPartialName('System.Windows.Forms'); [System.Windows.Forms.MessageBox]::Show('Python 3 with tkinter is required. Please install Python 3 and enable tkinter, or add pythonw.exe to PATH.','FFmpeg Toolkit - Environment',0,48)" >nul 2>&1
pause
exit /b 1

:RUN
start "" "%PYW%" "%SCRIPT%"
exit /b 0
