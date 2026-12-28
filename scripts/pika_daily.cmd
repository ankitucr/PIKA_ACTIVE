@echo off
rem Run PIKA's daily routine from the project folder, using its virtualenv.
cd /d "%~dp0.."
if not exist data mkdir data
".venv\Scripts\python.exe" -m core.mind daily >> "data\pika_daily_console.log" 2>&1
