@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 日记切片

set "PYEXE=C:\Users\mlllu\AppData\Local\Python\bin\python.exe"
if not exist "%PYEXE%" set "PYEXE=python"

echo 正在启动日记切片，浏览器会自动打开...
"%PYEXE%" app.py

echo.
echo 程序已停止。按任意键关闭窗口。
pause >nul
