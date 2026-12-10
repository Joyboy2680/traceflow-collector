@echo off
cd /d "%~dp0"
echo Starting Work Order Dashboard Server...
start "" "http://127.0.0.1:8000/work-order"
python web_server.py --host 0.0.0.0 --port 8000
pause
