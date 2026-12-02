@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 测试连接

set "PYEXE=C:\Users\mlllu\AppData\Local\Python\bin\python.exe"
if not exist "%PYEXE%" set "PYEXE=python"

"%PYEXE%" test_connection.py

pause >nul
