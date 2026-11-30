@echo off
rem Double-click to prepare this PC for the MiniDAQ GUI. Arguments are passed on, e.g. -CheckOnly.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup_new_pc.ps1" %*
pause
