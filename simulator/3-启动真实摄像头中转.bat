@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not defined PY set "PY=D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe"
if not exist "%PY%" set "PY=python"
set "CAMIP=%~1"
if "%CAMIP%"=="" set /p CAMIP=请输入 ESP32 摄像头 IP（直接回车默认 192.168.43.10）: 
if "%CAMIP%"=="" set "CAMIP=192.168.43.10"
echo ============================================================
echo  SMU 真实摄像头中转：http://%CAMIP%:81/stream + :80/capture -^> 本机 127.0.0.1:8100
echo ============================================================
"%PY%" camera_service.py --source esp32 --host "%CAMIP%" --listen 8100
pause
