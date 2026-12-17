@echo off
setlocal EnableExtensions
chcp 65001 >nul
set "KIT_DIR=%~dp0"
if "%KIT_DIR:~-1%"=="\" set "KIT_DIR=%KIT_DIR:~0,-1%"

rem ============================================================
rem  微农云智 · 演示宿主机启动脚本（Windows）
rem  功能：定位仓库 -> 建虚拟环境 -> 装依赖 -> 初始化 SQLite
rem        -> 启动 Flask(0.0.0.0) -> 启动电脑端模拟器面板/本地视频服务
rem  用法：双击运行，或 host-start.bat D:\path\to\micro-farm
rem  可选环境变量：
rem    REPO_DIR / PORT / DB_PATH / VENV_DIR / SKIP_INSTALL=1
rem    SIM_ARGS=--no-video --no-backfill
rem    CAM_IP=192.168.43.10（可选，同时启动真实摄像头中转 8100）
rem ============================================================

rem ---------- 1. 定位 micro-farm 仓库 ----------
if not defined REPO_DIR if not "%~1"=="" set "REPO_DIR=%~1"
if not defined REPO_DIR if exist "%KIT_DIR%\..\micro-farm\app\app.py" set "REPO_DIR=%KIT_DIR%\..\micro-farm"
if not defined REPO_DIR if exist "%KIT_DIR%\..\micro-farm-hntc0sh5\app\app.py" set "REPO_DIR=%KIT_DIR%\..\micro-farm-hntc0sh5"
if not defined REPO_DIR if exist "%KIT_DIR%\micro-farm\app\app.py" set "REPO_DIR=%KIT_DIR%\micro-farm"
if not defined REPO_DIR if exist "%KIT_DIR%\..\app\app.py" set "REPO_DIR=%KIT_DIR%\.."
if not defined REPO_DIR if exist "%CD%\app\app.py" set "REPO_DIR=%CD%"
if not defined REPO_DIR (
  echo [错误] 未找到 micro-farm 仓库（需要 app\app.py 与 simulator\computer_simulator.py）。
  echo 请把 demo-kit 与 micro-farm 仓库放在同一目录，或显式指定：
  echo   host-start.bat D:\path\to\micro-farm
  echo 或先执行：
  echo   set REPO_DIR=D:\path\to\micro-farm
  pause
  exit /b 1
)
for %%I in ("%REPO_DIR%") do set "REPO_DIR=%%~fI"
if not exist "%REPO_DIR%\app\app.py" (
  echo [错误] 仓库目录无效，缺少 app\app.py：%REPO_DIR%
  pause
  exit /b 1
)
if not exist "%REPO_DIR%\simulator\computer_simulator.py" (
  echo [错误] 仓库目录无效，缺少 simulator\computer_simulator.py：%REPO_DIR%
  pause
  exit /b 1
)

if not defined PORT set "PORT=5001"
if not defined DB_PATH set "DB_PATH=%KIT_DIR%\data\microfarm.db"
if not defined VENV_DIR set "VENV_DIR=%KIT_DIR%\.venv"

echo ============================================================
echo  微农云智 · 本地演示宿主机启动
echo  套件目录 : %KIT_DIR%
echo  仓库目录 : %REPO_DIR%
echo  后端端口 : %PORT% （监听 0.0.0.0，供 VM / 局域网访问）
echo  数据库   : %DB_PATH%
echo ============================================================

if not exist "%KIT_DIR%\data" mkdir "%KIT_DIR%\data"
if not exist "%KIT_DIR%\logs" mkdir "%KIT_DIR%\logs"
if not exist "%KIT_DIR%\run" mkdir "%KIT_DIR%\run"

rem ---------- 2. 检查 Python ----------
set "BASE_PY="
where py >nul 2>nul
if not errorlevel 1 set "BASE_PY=py -3"
if not defined BASE_PY (
  where python >nul 2>nul
  if not errorlevel 1 set "BASE_PY=python"
)
if not defined BASE_PY (
  echo [错误] 未找到 Python。请先安装 Python 3.10+ 并勾选 Add Python to PATH。
  pause
  exit /b 1
)

set "VPY=%VENV_DIR%\Scripts\python.exe"

rem ---------- 3. 创建虚拟环境 ----------
if exist "%VPY%" (
  echo [1/5] 复用已有虚拟环境：%VENV_DIR%
) else (
  echo [1/5] 创建虚拟环境：%VENV_DIR%
  %BASE_PY% -m venv "%VENV_DIR%"
  if errorlevel 1 (
    echo [错误] 创建虚拟环境失败，请检查 Python 安装是否完整。
    pause
    exit /b 1
  )
)

rem ---------- 4. 安装依赖 ----------
if "%SKIP_INSTALL%"=="1" (
  echo [2/5] SKIP_INSTALL=1，跳过依赖安装
) else (
  echo [2/5] 安装后端依赖（app\requirements.txt）...
  "%VPY%" -m pip install --disable-pip-version-check -q -r "%REPO_DIR%\app\requirements.txt"
  if errorlevel 1 (
    echo [错误] 依赖安装失败，请检查网络或 pip 源。
    pause
    exit /b 1
  )
  echo       安装本地视频解码依赖 opencv-python-headless ...
  "%VPY%" -m pip install --disable-pip-version-check -q opencv-python-headless
  if errorlevel 1 echo       [警告] opencv 安装失败：面板上传/解码本地视频不可用，其余功能正常。
)

rem ---------- 5. 初始化 SQLite ----------
echo [3/5] 初始化 SQLite（建表 + 演示数据 + 双微农园分组）...
set "DB_BACKEND=sqlite"
"%VPY%" "%KIT_DIR%\bootstrap_sqlite.py"
if errorlevel 1 (
  echo [错误] SQLite 初始化失败。
  pause
  exit /b 1
)

rem 端口占用预检：若已有微农云智实例在运行则直接提示
curl -fsS -m 2 "http://127.0.0.1:%PORT%/api/screen/farms" >nul 2>nul
if not errorlevel 1 (
  echo [错误] 端口 %PORT% 上已有微农云智服务在运行。
  echo 请先关闭旧的后端窗口，或执行 set PORT=5002 后重新运行本脚本。
  pause
  exit /b 1
)

rem ---------- 6. 启动 Flask 后端（app.py 内固定 host=0.0.0.0） ----------
echo [4/5] 启动 Flask 后端（新窗口显示日志）...
start "micro-farm-backend" /D "%REPO_DIR%\app" "%VPY%" app.py %PORT%
powershell -NoProfile -ExecutionPolicy Bypass -Command "$u='http://127.0.0.1:%PORT%/api/screen/farms'; for($i=0;$i -lt 60;$i++){ try { $r=Invoke-WebRequest -UseBasicParsing -Uri $u -TimeoutSec 2; if($r.StatusCode -eq 200){ exit 0 } } catch {}; Start-Sleep -Milliseconds 500 }; exit 1"
if errorlevel 1 (
  echo [错误] 后端 30 秒内未就绪，请查看 backend 窗口中的报错信息。
  pause
  exit /b 1
)
echo       后端已就绪：http://127.0.0.1:%PORT%

rem ---------- 7. 启动电脑端模拟器（面板 8300 + 本地视频 8200） ----------
echo [5/5] 启动电脑端模拟器（面板 8300 / 本地视频 8200）...
start "micro-farm-simulator" /D "%REPO_DIR%\simulator" "%VPY%" computer_simulator.py --url http://127.0.0.1:%PORT% %SIM_ARGS%
powershell -NoProfile -ExecutionPolicy Bypass -Command "$u='http://127.0.0.1:8300/'; for($i=0;$i -lt 30;$i++){ try { $r=Invoke-WebRequest -UseBasicParsing -Uri $u -TimeoutSec 2; if($r.StatusCode -eq 200){ exit 0 } } catch {}; Start-Sleep -Milliseconds 500 }; exit 1"
if errorlevel 1 echo [警告] 模拟器面板 8300 尚未就绪（可能端口被占用），请查看模拟器窗口提示。

rem ---------- 8. 可选：真实 ESP32 摄像头中转（本机 8100） ----------
if defined CAM_IP (
  echo [可选] 启动真实 ESP32 摄像头中转：%CAM_IP% -^> 127.0.0.1:8100
  start "micro-farm-camera" /D "%REPO_DIR%\simulator" "%VPY%" camera_service.py --source esp32 --host %CAM_IP% --listen 8100
)

timeout /t 1 /nobreak >nul
start "" "http://127.0.0.1:%PORT%"
start "" "http://127.0.0.1:8300"

echo.
echo ==================== 启动完成 ====================
echo  大屏首页     : http://127.0.0.1:%PORT%/
echo  管理控制台   : http://127.0.0.1:%PORT%/dashboard
echo  模拟器面板   : http://127.0.0.1:8300/
echo  本地视频服务 : http://127.0.0.1:8200/health
echo  VM 访问后端  : http://宿主机局域网IP:%PORT%  （用 ipconfig 查看桥接网卡 IPv4）
echo  数据库文件   : %DB_PATH%
echo  停止服务     : 直接关闭 backend 与 simulator 两个命令行窗口
echo.
echo 如 VM/局域网访问不到后端，请以管理员身份运行 CMD 执行：
echo   netsh advfirewall firewall add rule name="micro-farm-%PORT%" dir=in action=allow protocol=TCP localport=%PORT%
echo.
echo 下一步：在 Ubuntu VM 运行 ./vm-simulator.sh http://宿主机局域网IP:%PORT%
echo ==================================================
exit /b 0
