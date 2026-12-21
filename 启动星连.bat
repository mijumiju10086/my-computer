@echo off
chcp 65001 >nul
cd /d "%~dp0desktop"

netstat -ano | findstr ":19800 " | findstr "LISTENING" >nul 2>&1
if errorlevel 1 (
    if exist "D:\Python310\pythonw.exe" (
        start "" /B "D:\Python310\pythonw.exe" server.py
    ) else (
        start "" /B pythonw server.py 2>nul || start "" /B python server.py
    )
    timeout /t 1 /nobreak >nul
)

start "" msedge --app=http://127.0.0.1:19800 2>nul || start "" http://127.0.0.1:19800
