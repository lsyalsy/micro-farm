@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not defined PY set "PY=D:\SoftWare\Anaconda\anaconda\envs\microfarm_env\python.exe"
if not exist "%PY%" set "PY=python"
if not defined SERVER_URL set "SERVER_URL=http://8.210.39.250"
echo ============================================================
echo  Computer微农园 本地模拟器（含模拟器面板 + 本地视频摄像头）
echo  面板地址: http://127.0.0.1:8300
echo  本地视频服务: http://127.0.0.1:8200 （供本机调试或 VM 边缘推流拉取）
echo  上传到平台服务器: %SERVER_URL%
echo  如需连接远程服务器，请先 set SERVER_URL=http://你的服务器地址
echo ============================================================
start "Computer微农园-模拟器" "%PY%" computer_simulator.py --url "%SERVER_URL%" %*
timeout /t 2 /nobreak >nul
start "" "http://127.0.0.1:8300"
exit /b 0
