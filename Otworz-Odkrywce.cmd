@echo off
cd /d "%~dp0"
"%LOCALAPPDATA%\DzikiRadar\python\Scripts\python.exe" -B "%~dp0radar_local.py" view
if errorlevel 1 pause
