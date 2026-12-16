@echo off
chcp 65001 >nul
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 goto try_py

python backend\server.py --open
goto done

:try_py
py -3 backend\server.py --open

:done
echo.
echo Сервер остановлен.
pause
