@echo off
cd /d "%~dp0"
echo V2.9 local preview: http://127.0.0.1:8080/?year=2024^&month=10
echo Keep this window open. Open the above URL in Chrome or Edge.
where py >nul 2>&1
if %errorlevel% equ 0 (py -m http.server 8080 --bind 127.0.0.1 --directory site) else (python -m http.server 8080 --bind 127.0.0.1 --directory site)
pause
