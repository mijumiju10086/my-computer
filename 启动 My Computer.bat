@echo off
chcp 65001 >nul
cd /d "%~dp0desktop"

netstat -ano | findstr ":19800 " | findstr "LISTENING" >nul 2>&1
if errorlevel 1 (
    if exist "%~dp0runtime\pythonw.exe" (
        start "" /B "%~dp0runtime\pythonw.exe" server.py
    ) else (
        where pyw >nul 2>&1 && (
            start "" /B pyw -3 server.py
        ) || (
            start "" /B pythonw server.py 2>nul || start "" /B python server.py
        )
    )
    timeout /t 1 /nobreak >nul
)

start "" msedge --app=http://127.0.0.1:19800 2>nul || start "" http://127.0.0.1:19800
