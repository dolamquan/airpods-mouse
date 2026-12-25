@echo off
title AirPods Mouse receiver
cd /d "%~dp0windows"
set "PCIP="
for /f "delims=" %%i in ('tailscale ip -4 2^>nul') do if not defined PCIP set "PCIP=%%i"
if defined PCIP (
  echo Starting AirPods Mouse. In the iPad app use IP %PCIP% ^(Tailscale^), port 5005.
) else (
  echo Starting AirPods Mouse. In the iPad app use this PC's IP address ^(see ipconfig^), port 5005.
)
echo F6 = slower   F7 = faster   F8 = pause/resume   F9 = cursor to middle   Close this window to stop.
echo.
python receiver.py %*
echo.
pause
