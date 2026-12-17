@echo off
chcp 65001 >nul
title 微农云智 - 停止演示
cd /d "%~dp0"
set "PY=D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" start_demo.py --stop
