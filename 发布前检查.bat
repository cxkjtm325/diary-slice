@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 发布前检查

set "PYEXE=C:\Users\mlllu\AppData\Local\Python\bin\python.exe"
if not exist "%PYEXE%" set "PYEXE=python"

"%PYEXE%" check_publish.py

pause >nul
