@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem The project needs Python 3.12: the system 3.13 on this machine has no numpy,
rem and Blender's bundled interpreter is not a general-purpose runtime.
set "PY=python"
py -3.12 -c "import numpy, fastapi, uvicorn, requests" >nul 2>nul
if not errorlevel 1 set "PY=py -3.12"
%PY% -c "import numpy, fastapi, uvicorn, requests" >nul 2>nul
if errorlevel 1 (
  echo.
  echo 缺少运行依赖。请用 Python 3.12 安装：
  echo     %PY% -m pip install -r requirements.txt
  echo.
  pause
  exit /b 1
)
%PY% run.py
if errorlevel 1 pause
