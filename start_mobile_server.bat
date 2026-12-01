@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Starting TraceFlow Collector Mobile Server (HTTPS)...
python web_server.py --host 0.0.0.0 --port 8000 --https
pause
