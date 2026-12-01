@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Updating TraceFlow Collector from GitHub...
git pull
python -m pip install --user -r requirements.txt
echo.
echo Update complete!
pause
