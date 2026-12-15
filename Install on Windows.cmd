@echo off
rem Cymate copy terminal: one-time setup on Windows. Double-click it. Safe to run again.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1"
