@echo off
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0Install-Radar.ps1" %*
if errorlevel 1 echo Instalacja nie zostala zakonczona.
pause
