@echo off
cd /d "%~dp0"
"%LOCALAPPDATA%\DzikiRadar\python\Scripts\python.exe" -B "%~dp0radar_local.py" discovery
if errorlevel 1 pause
