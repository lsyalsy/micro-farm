@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not defined PY set "PY=D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe"
if not exist "%PY%" set "PY=python"
if not defined SERVER_URL set "SERVER_URL=http://8.210.39.250"
echo ============================================================
echo  Computer微农园 模拟器（双路视频：USB 直播 8200 外部 + 指派画面 8210 中枢）
echo  控制面板: http://127.0.0.1:8300
echo  USB 直播: http://127.0.0.1:8200 （外部 USB/摄像头服务，模拟器不占用、不重启）
echo  指派画面: http://127.0.0.1:8210 （模拟器视频中枢：上传/载入/指派）
echo  云端路径: USB 直播 =^> cam/cam1 ; 指派画面 =^> cam/cam2
echo  上报平台: %SERVER_URL%
echo  如需连接本地后端，请先 set SERVER_URL=http://你的后端地址
echo ============================================================
start "Computer微农园-模拟器" "%PY%" computer_simulator.py --url "%SERVER_URL%" --no-video --video-hub %*
timeout /t 2 /nobreak >nul
start "" "http://127.0.0.1:8300"
exit /b 0
