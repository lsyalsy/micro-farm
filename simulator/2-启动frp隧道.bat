@echo off
chcp 65001 >nul
cd /d "%~dp0frp"
echo ============================================================
echo  启动 frp 隧道：本机 8200(本地视频) / 8100(ESP32摄像头) -^> 云端 127.0.0.1
echo  看到 start proxy success 即表示隧道已连通
echo ============================================================
frpc.exe -c frpc.toml
pause
