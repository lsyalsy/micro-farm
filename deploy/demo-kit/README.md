# 微农云智（micro-farm）· 本地演示启动套件（demo-kit）

用于「今晚本地电脑 + Ubuntu 虚拟机」演示的可直接使用启动套件。**不修改仓库任何业务代码**，只调用仓库现有的 `app/app.py`、`app/tools/setup_groups.py`、`simulator/computer_simulator.py`、`simulator/camera_service.py`。

## 演示拓扑

```text
┌──────────────── 宿主机（Windows，估计）────────────────┐
│  host-start.bat / host-start.sh                          │
│   ├─ Flask 后端 app/app.py     监听 0.0.0.0:5001         │
│   ├─ 模拟器面板                127.0.0.1:8300（现有面板）│
│   ├─ 本地视频摄像头服务        127.0.0.1:8200（/stream） │
│   └─ SQLite 数据库             demo-kit/data/microfarm.db│
│            ▲                                             │
│            │ TCP 5001（设备主动出站 HTTP）               │
└────────────┼─────────────────────────────────────────────┘
             │ 桥接网络（同一局域网）或 host-only
┌────────────┴──── Ubuntu 虚拟机 ──────────────────────────┐
│  vm-simulator.sh                                         │
│   └─ simulator/computer_simulator.py --url http://宿主机IP:5001
│      心跳 /api/devices/heartbeat、遥测 /api/telemetry/batch│
└──────────────────────────────────────────────────────────┘
```

- 设备上报是**模拟器主动出站**，不需要在 VM 上开放任何入站端口。
- 摄像头服务（8200/8201~8203）只绑定宿主机 `127.0.0.1`，由宿主机 Flask 同源代理给浏览器；VM 只负责传感器节点上报，不需要摄像头。
- 演示数据源：`Computer微农园`（Farm 1，节点 `N-01/N-02/N-03`，传感器 `S-01~S-14`）与 `SMU微农园`（Farm 2，预留真实硬件）。

## 套件文件与放置方式

| 文件 | 作用 |
|---|---|
| `host-start.bat` | Windows 宿主机启动脚本（优先使用） |
| `host-start.sh` | Linux / macOS 宿主机启动脚本（逻辑与 .bat 一致） |
| `vm-simulator.sh` | Ubuntu VM 模拟器节点启动脚本 |
| `bootstrap_sqlite.py` | 初始化/自检 SQLite（建表 + 演示数据 + 双微农园分组），供宿主机脚本调用 |
| `README.md` | 本演示清单 |

**推荐目录布局**（zip 解压后与 micro-farm 仓库放到同一级目录）：

```text
D:\demo\                      （或 ~/demo/）
├── demo-kit/
│   ├── host-start.bat
│   ├── host-start.sh
│   ├── vm-simulator.sh
│   ├── bootstrap_sqlite.py
│   └── README.md
└── micro-farm/               ← 仓库根目录（内含 app/ 与 simulator/）
```

脚本会自动在 `demo-kit` 同级的 `micro-farm` / `micro-farm-hntc0sh5` 等目录寻找仓库；也可手动指定：

```bat
host-start.bat D:\path\to\micro-farm
```
```bash
./host-start.sh /path/to/micro-farm
# 或
REPO_DIR=/path/to/micro-farm ./host-start.sh
```

运行期产物都在 `demo-kit/` 内，不污染仓库：虚拟环境 `.venv/`、数据库 `data/microfarm.db`、Linux 日志 `logs/`、PID `run/`。
（注：仓库 `app/app.py` 启动时会自动创建 `app/uploads/` 空目录，已被仓库 `.gitignore` 忽略。）

**VM 侧只需要仓库的 `simulator/` 目录**（模拟器仅依赖 Python 3 标准库，不需要 pip 安装 Flask）：

```bash
# 在宿主机执行，把 simulator 目录拷到虚拟机（按实际用户名/VM IP 修改）
scp -r ./micro-farm/simulator user@192.168.1.50:~/micro-farm/
```

---

## 一、网络模式选择（桥接 / host-only）

| 模式 | 适用 | 宿主机 IP 怎么填 | 注意事项 |
|---|---|---|---|
| **桥接（Bridged）**（推荐） | 宿主机与 VM 在同一局域网 | Windows 运行 `ipconfig`，取**当前上网网卡**（「以太网」或「无线局域网适配器 WLAN」）的 IPv4，如 `192.168.1.20` | VMware：虚拟机设置 → 网络适配器 → 选「桥接模式」并勾选「复制物理网络连接状态」；VirtualBox：选「桥接网卡」并选择宿主机正在使用的物理网卡。VM 与宿主机同网段，可直接互访且 VM 可上网 |
| **Host-only（仅主机）** | 演示现场无路由器/不想暴露到局域网 | Windows 的 `VMnet1`（VMware）或 VirtualBox Host-Only 网卡的 IPv4，常见手动配置为 `192.168.56.1`，填写时用 `http://192.168.56.1:5001` | VM 没有外网，但运行模拟器足够（仅需访问宿主机）。需给宿主机 Host-only 网卡和 VM 网卡配置同网段静态 IP（如主机 `192.168.56.1/24`，VM `192.168.56.101/24`）。Windows 防火墙常把 Host-only 网卡识别为「公用/未识别网络」，必须在该网络配置文件上也放行 5001 端口。若 VM 同时保留 NAT 网卡，访问宿主机时请用 host-only 网卡的 IP |
| NAT（不推荐） | — | 默认不是宿主机真实局域网 IP，需要端口转发或 `10.0.2.2` 特殊地址，演示容易出错 | 本套件默认不使用 |

在 VM 中确认网络与宿主机 IP：

```bash
ip -4 addr show          # 查看 VM 自己的 IP 与网段
ping -c 2 192.168.1.20   # 能 ping 通宿主机桥接 IP 才继续
```

> `vm-simulator.sh` 顶部默认宿主机地址为占位的 `192.168.1.100:5001`，**请按现场实际 IP 修改**，或每次启动通过参数/环境变量传入（推荐，见下文）。

---

## 二、需要放行的端口

| 端口 | 协议 | 所在端 | 用途 | 是否需要放行 |
|---|---|---|---|---|
| **5001** | TCP | 宿主机 | Flask 后端（`app.py` 固定 `host=0.0.0.0`） | **是**：Windows 防火墙入站放行 TCP 5001（来源可限定为 VM/局域网网段）；VM 只需出站访问 |
| 8300 | TCP | 宿主机 | 现有模拟器控制面板（仅 `127.0.0.1`） | 否，仅宿主机浏览器访问 |
| 8200~8203 | TCP | 宿主机 | 本地视频摄像头服务（仅 `127.0.0.1`，8200 主服务，8201~8203 分区） | 否，由宿主机 Flask 回环拉流 |
| 8100 | TCP | 宿主机 | 可选：真实 ESP32 摄像头中转（仅 `127.0.0.1`） | 否 |
| 80 / 443 | TCP | 外网云服务器 | 备用云部署（nginx，见第六节；FRP 已废弃） | 仅云服务器安全组按需放行 |

### Windows 防火墙放行 5001（管理员身份运行 CMD / PowerShell）

```bat
:: 查看当前规则
netsh advfirewall firewall show rule name="micro-farm-5001"

:: 添加放行规则（入站 TCP 5001）
netsh advfirewall firewall add rule name="micro-farm-5001" dir=in action=allow protocol=TCP localport=5001

:: 删除规则（演示结束后可选）
netsh advfirewall firewall delete rule name="micro-farm-5001"
```

```powershell
# PowerShell 等价写法
New-NetFirewallRule -DisplayName "micro-farm-5001" -Direction Inbound -Protocol TCP -LocalPort 5001 -Action Allow -Profile Private,Domain
Get-NetFirewallProfile | Select-Object Name,Enabled,DefaultInboundAction
```

- 首次运行后端时 Windows 可能弹出「Windows 安全中心警报」，勾选**专用网络**并允许。
- 若当前网络被识别为「公用网络」，`-Profile Private,Domain` 规则可能不生效，可临时把规则改为 `-Profile Any` 或把网络切换为专用。
- 如果宿主机是 Ubuntu（非 Windows），放行命令：`sudo ufw allow from 192.168.1.0/24 to any port 5001 proto tcp`。
- 演示环境是局域网，**不要**把 5001 端口直接映射到公网，除非已修改默认密码（见第七节）。

---

## 三、启动顺序

严格按顺序执行：**宿主机先启动并自检 -> VM 先用 `--once` 验证连通 -> VM 再常驻运行 -> 浏览器确认大屏数据**。

### 第 1 步：宿主机启动（Windows）

1. 解压 `demo-kit`，确保它与 `micro-farm` 仓库在同一级目录（或准备仓库绝对路径）。
2. 双击 `host-start.bat`；或在 CMD 中执行：
   ```bat
   cd /d D:\demo\demo-kit
   host-start.bat D:\demo\micro-farm
   ```
3. 脚本自动完成：
   - 在 `demo-kit\.venv` 创建虚拟环境；
   - 安装 `app/requirements.txt` 以及 `opencv-python-headless`（本地视频解码用，失败只警告不阻塞）；
   - 调用 `bootstrap_sqlite.py` 初始化 `demo-kit\data\microfarm.db`（首次启动会自动建表、写入演示数据、注册双微农园）；
   - 新开 `micro-farm-backend` 窗口启动 Flask（监听 `0.0.0.0:5001`）；
   - 新开 `micro-farm-simulator` 窗口启动现有模拟器面板（8300）与本地视频服务（8200）；
   - 自动打开 `http://127.0.0.1:5001` 和 `http://127.0.0.1:8300`。
4. 保持两个命令行窗口开启，关闭窗口即停止服务。

可选环境变量（启动前 `set 变量=值`）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `PORT` | `5001` | 后端端口；改动后 VM 侧地址同步改 |
| `DB_PATH` | `<demo-kit>\data\microfarm.db` | SQLite 文件路径 |
| `VENV_DIR` | `<demo-kit>\.venv` | 虚拟环境目录 |
| `SKIP_INSTALL` | — | 设为 `1` 跳过 pip 安装（已装好依赖时更快） |
| `SIM_ARGS` | — | 追加给 `computer_simulator.py` 的参数，如 `--no-video --no-backfill` |
| `CAM_IP` | — | 可选，填 ESP32 摄像头 IP 时额外启动真实摄像头中转（`127.0.0.1:8100`） |

### 第 1 步（替代）：宿主机启动（Linux / macOS）

```bash
cd /path/to/demo-kit
chmod +x host-start.sh vm-simulator.sh
./host-start.sh /path/to/micro-farm
```

- 后台启动后端与模拟器，日志分别在 `logs/backend.log`、`logs/simulator.log`；
- 停止服务：`kill $(cat run/backend.pid) $(cat run/simulator.pid)`（如启用了摄像头中转再加 `$(cat run/camera.pid)`）；
- 重复执行前需先停止旧实例，否则脚本会提示 5001 端口已被占用；
- 再次启动可加 `SKIP_INSTALL=1` 跳过依赖安装。

### 第 2 步：VM 准备并验证连通（Ubuntu）

1. 把仓库 `simulator/` 目录和 `vm-simulator.sh` 放到 VM（如 `~/micro-farm/simulator` 与 `~/demo-kit/vm-simulator.sh`），执行 `chmod +x vm-simulator.sh`。
2. 查看/修改默认宿主机 IP：编辑 `vm-simulator.sh` 顶部 `DEFAULT_HOST_IP="192.168.1.100"`；更推荐直接传参或设环境变量。
3. 先做一次单轮上报验证（不会常驻，也不回填 65 分钟历史）：
   ```bash
   cd ~/demo-kit
   ./vm-simulator.sh http://宿主机IP:5001 --once --no-backfill
   ```
   等价写法：
   ```bash
   SERVER_URL=http://宿主机IP:5001 ./vm-simulator.sh --once --no-backfill
   HOST_IP=宿主机IP PORT=5001 ./vm-simulator.sh --once --no-backfill
   ```
   预期最后输出 `[完成] --once 单轮上报结束`，退出码 0。

### 第 3 步：VM 常驻运行模拟器节点

```bash
./vm-simulator.sh http://宿主机IP:5001
```

- 默认每 10 秒批量上报一次遥测、每 30 秒发送一次心跳，并回填最近 65 分钟历史（日志可见 `[回填]`、`[运行中]`、`[上报] seq=...`）。
- 不需要 VM 上的面板/视频服务时（推荐，VM 只当节点）：加 `--no-panel --no-video`：
  ```bash
  ./vm-simulator.sh http://宿主机IP:5001 --no-panel --no-video
  ```
- 不想要 65 分钟回填：加 `--no-backfill`；调整上报周期：`--interval 5`。
- `Ctrl-C` 优雅退出，输出 `[停止] 模拟器已退出`。

### 第 4 步：演示确认

浏览器打开宿主机 `http://127.0.0.1:5001/`（大屏）与 `http://127.0.0.1:8300/`（模拟器面板），确认大屏实时曲线/指标刷新、设备在线；VM 终端持续打印 `[上报] seq=...`。

---

## 四、每一步是否成功的检查方法

以下命令在沙箱中均已实际执行验证（结果见第七节）。

### 1. 检查虚拟环境与依赖

```bash
# Linux / macOS
demo-kit/.venv/bin/python -c "import flask, cv2; print('deps ok')"
```
```bat
:: Windows
demo-kit\.venv\Scripts\python.exe -c "import flask, cv2; print('deps ok')"
```
成功输出 `deps ok`。若 `cv2` 导入失败只影响本地上传视频解码，不影响模拟器数据上报。

### 2. 检查 SQLite 初始化

成功标志：`bootstrap_sqlite.py` 输出类似

```text
[SQLite] 自检结果：sys_user=4，farm=2，sensor_node=4，sensor=19，reading=1116
[SQLite] 公开农园：Computer微农园 / SMU微农园
[OK] SQLite 初始化完成（496 KB）
```

手动复查数据库（在 `demo-kit` 目录执行）：

```bash
.venv/bin/python -c "import sqlite3; c=sqlite3.connect('data/microfarm.db'); print('users=', c.execute('select count(*) from sys_user').fetchone()[0], 'farms=', c.execute('select farm_id,name from farm').fetchall(), 'nodes=', c.execute('select node_sn,status,last_heartbeat from sensor_node').fetchall())"
```

### 3. 检查后端监听地址与接口

```bash
# 必须是 0.0.0.0:5001（不能是 127.0.0.1:5001），否则 VM 访问不到
ss -ltnp | grep ':5001'
# 期望类似：LISTEN 0 0 0.0.0.0:5001 0.0.0.0:* users:(("python",pid=...,fd=...))
```
```bat
netstat -ano | findstr :5001
:: 期望：TCP    0.0.0.0:5001    0.0.0.0:0    LISTENING    <PID>
```
```powershell
Get-NetTCPConnection -LocalPort 5001 -State Listen
```

接口检查（宿主机本机）：

```bash
curl -sS -m 3 http://127.0.0.1:5001/api/screen/farms
```

预期返回（HTTP 200）：

```json
{"code":0,"data":[{"farm_id":1,"name":"Computer微农园"},{"farm_id":2,"name":"SMU微农园"}],"message":"ok"}
```

浏览器检查：`http://127.0.0.1:5001/`（大屏）与 `http://127.0.0.1:5001/dashboard`（登录页）返回 200。

在 **VM 中**检查宿主机是否可达：

```bash
curl -sS -m 3 http://宿主机IP:5001/api/screen/farms
```
返回同样的 `"code":0` JSON 即网络与防火墙已通；若失败先看第五节故障 A/B。

### 4. 检查电脑端模拟器与摄像头服务

```bash
curl -sS -m 3 -o /dev/null -w "panel HTTP=%{http_code}\n" http://127.0.0.1:8300/
# 期望：panel HTTP=200
curl -sS -m 3 http://127.0.0.1:8200/health
# 期望：ok
```

Linux 查看日志：

```bash
tail -n 20 logs/simulator.log
# 期望包含：[面板] 本地操作页面：http://127.0.0.1:8300
#           [运行中] 保持本窗口开启，Ctrl-C 停止
#           [上报] seq=1 时间=...
```

Windows 直接看 `micro-farm-simulator` 窗口是否有 `[上报] seq=...`。

大屏数据新鲜度检查：

```bash
curl -sS -m 5 http://127.0.0.1:5001/api/screen/dashboard | python3 -c "import json,sys; d=json.load(sys.stdin); print('fresh=', d.get('fresh'), 'last_data_at=', d.get('last_data_at'), 'device=', d.get('device',{}).get('name'), d.get('device',{}).get('status'))"
# 期望：fresh= True last_data_at= <当前时间附近> device= N-01 online
```

### 5. 检查 VM 模拟器上报成功

- `--once --no-backfill` 输出 `[预检] 后端可达，公开农园：Computer微农园, SMU微农园` 与 `[完成] --once 单轮上报结束`，退出码 0。
- 常驻模式输出 `[上报] seq=1 时间=...` 且持续递增。
- 宿主机后端日志/窗口出现来自 VM 源地址的请求：
  ```text
  <VM_IP> - - [...] "POST /api/devices/heartbeat HTTP/1.1" 200 -
  <VM_IP> - - [...] "POST /api/telemetry/batch HTTP/1.1" 200 -
  ```
- 宿主机数据库读数增长且节点心跳更新：
  ```bash
  .venv/bin/python -c "import sqlite3; c=sqlite3.connect('data/microfarm.db'); print(c.execute(\"select node_sn,status,last_heartbeat from sensor_node where node_sn in ('N-01','N-02','N-03') order by node_sn\").fetchall()); print('reading=', c.execute('select count(*) from reading').fetchone()[0])"
  ```
  期望 `N-01/N-02/N-03` 的 `status=1`、`last_heartbeat` 为当前时间，`reading` 数量增加。
- 大屏 `fresh=true`，指标时间戳持续更新。

---

## 五、常见故障处理

### A. VM 访问不到宿主机（`[预检] 访问失败` / curl 超时 / Connection refused）

按以下顺序逐层定位：

1. **宿主机本机先自测**：宿主机 `curl http://127.0.0.1:5001/api/screen/farms` 是否 200？不通说明后端没起来，看 `micro-farm-backend` 窗口或 `logs/backend.log`。
2. **确认后端监听所有网卡**：`netstat -ano | findstr :5001`（Windows）/ `ss -ltnp | grep :5001`（Linux）必须是 `0.0.0.0:5001`；如果是 `127.0.0.1:5001`，说明没有通过本套件启动（`app.py` 被改过或用了别的命令）。
3. **确认 VM 能到达宿主机**：VM 内 `ping -c 2 宿主机IP`。不通时检查虚拟网络：
   - VMware/VirtualBox 网卡模式是否为「桥接」；桥接的物理网卡是否选错（无线网卡有时需要选对网卡或改用 host-only）；
   - `ipconfig` 取的是否为**当前上网/桥接网卡**的 IPv4（多网卡、VPN、WSL/Docker 虚拟网卡容易看错）；
   - host-only 模式：宿主机与 VM 是否配在同一网段（如 `192.168.56.1` 与 `192.168.56.101/24`）。
4. **确认不是「端口对齐」填错**：VM 命令里的 IP/端口是否与宿主机一致；宿主机改了 `PORT=5002` 时 VM 要写 `:5002`。
5. **确认 Windows 防火墙**：见故障 B；临时在「Windows Defender 防火墙 → 关闭专用/公用网络防火墙」做对照测试（测试后恢复），若关闭后通就是防火墙规则问题。
6. **确认 VM 代理设置**：若 Ubuntu 设置了 `HTTP_PROXY/HTTPS_PROXY`，访问局域网 IP 也可能被代理劫持。执行 `env | grep -i proxy` 检查，临时用 `env -u HTTP_PROXY -u HTTPS_PROXY -u http_proxy -u https_proxy ./vm-simulator.sh ...` 或把宿主机 IP 加入 `NO_PROXY`。
7. **确认数据库不是空库**：若预检 HTTP 200 但模拟器报「节点未注册」/404，见故障 D。

### B. Windows 防火墙 / 安全软件拦截

- 管理员身份执行：
  ```bat
  netsh advfirewall firewall add rule name="micro-farm-5001" dir=in action=allow protocol=TCP localport=5001
  ```
- 查看规则是否生效：`netsh advfirewall firewall show rule name="micro-farm-5001"`。
- 若规则存在但仍不通：
  - 检查当前网络配置文件：`Get-NetConnectionProfile` 的 `NetworkCategory`；公用网络请在规则中同时覆盖 Public，或把网络切换为专用；
  - 360/火绒/企业安全软件可能单独拦截 Python，需放行 `demo-kit\.venv\Scripts\python.exe` 或临时退出；
  - 第三方 VMware/VirtualBox 网卡默认是「未识别网络」，host-only 模式务必在该网络上放行 5001。
- 演示结束后如不再需要，可删除规则：`netsh advfirewall firewall delete rule name="micro-farm-5001"`。

### C. 端口被占用（5001 / 8300 / 8200）

**表现**：`host-start.sh/.bat` 提示「端口 5001 上已有微农云智服务在运行」；或后端窗口提示 `Address already in use`；或模拟器提示「面板端口 8300 启动失败」；或本地视频服务启动失败。

- **Windows 查 PID 并结束**：
  ```bat
  netstat -ano | findstr :5001
  taskkill /F /PID <PID>
  :: 若重复启动遗留旧进程，可查全部占用：
  netstat -ano | findstr ":5001 :8300 :8200"
  ```
- **Linux 查 PID 并结束**：
  ```bash
  ss -ltnp | grep -E ':(5001|8300|8200)\b'
  kill $(cat run/backend.pid) $(cat run/simulator.pid)
  # 或按端口查杀
  fuser -k 5001/tcp
  ```
- **直接换端口**：宿主机 `PORT=5002 ./host-start.sh ...`（Windows：`set PORT=5002` 后运行 `host-start.bat`）；VM 侧地址同步改为 `http://宿主机IP:5002`。
- **8300 被占用**：模拟器仍会继续上报，只是打不开面板；关闭占用程序或给模拟器加 `--panel-port 8310`（通过宿主机脚本 `SIM_ARGS`）。
- **8200 被占用**：模拟器会打印警告并跳过本地视频服务，数据上报不受影响；可加 `SIM_ARGS="--no-video"` 或释放端口。

### D. 数据库为空 / 大屏无数据 / 「节点未注册」

**判断**：

```bash
.venv/bin/python -c "import sqlite3; c=sqlite3.connect('data/microfarm.db'); print(c.execute('select count(*) from sys_user').fetchone()[0], c.execute('select count(*) from sensor_node').fetchone()[0], c.execute('select count(*) from reading').fetchone()[0])"
```
正常应看到 `4 4 <非0>`。若为 `0 0 0` 或报 `no such table`，说明数据库没初始化或路径不一致。

**处理**：

1. **确认 `DB_BACKEND=sqlite`**：当前 `app/app.py` 默认即为 `sqlite`；若历史环境或外部变量显式设置了其他值，请改为 `DB_BACKEND=sqlite`。本套件脚本也会强制设置，避免误连 SQL Server。
2. **手动初始化（幂等，可重复执行）**：
   ```bash
   # Linux / macOS
   cd demo-kit
   REPO_DIR=/path/to/micro-farm DB_PATH="$PWD/data/microfarm.db" DB_BACKEND=sqlite \
     .venv/bin/python bootstrap_sqlite.py
   ```
   ```bat
   :: Windows
   cd /d D:\demo\demo-kit
   set REPO_DIR=D:\demo\micro-farm
   set DB_PATH=%CD%\data\microfarm.db
   .venv\Scripts\python.exe bootstrap_sqlite.py
   ```
3. **数据库文件损坏或想重置演示数据**：先关闭后端和模拟器，把 `data\microfarm.db` 改名备份/删除，再重新运行 `host-start`（或上面手动初始化命令）即可完整重建。
4. **数据库路径不一致**：确认宿主机后端使用的 `DB_PATH` 与查询的是同一个文件（默认 `<demo-kit>/data/microfarm.db`）；脚本启动日志第一行会打印实际路径。
5. **「节点未注册」(404)**：模拟器上报的 `N-01/N-02/N-03` 不存在，通常是 Farm 1 种子数据没写入；执行第 2 条重新初始化。若模拟器指向了别的旧数据库/旧服务，检查 VM 地址是否指向了错误机器。
6. **接口正常但大屏显示等待数据**：仓库大屏只展示最近 `DATA_FRESH_SECONDS`（默认 180 秒）内的遥测；确认宿主机模拟器或 VM 模拟器正在持续上报（`[上报] seq=...`），并检查系统时间是否正确。

### E. 其他常见问题

- **创建虚拟环境失败（Ubuntu）**：`sudo apt update && sudo apt install -y python3 python3-venv python3-pip`。
- **pip 安装慢/失败**：可临时指定镜像，如 `PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple ./host-start.sh ...`；已装好依赖时用 `SKIP_INSTALL=1`。
- **模拟器报 `No module named camera_service`**：必须在 `simulator/` 目录内运行 `computer_simulator.py`；`host-start` 与 `vm-simulator.sh` 已自动切换目录。
- **面板上传视频无法解码**：确认已安装 `opencv-python-headless`；不影响传感器数据上报。
- **VM 无图形界面**：加 `--no-panel --no-video`，只做节点上报；控制面板在宿主机 8300 查看。
- **软件防火墙/代理排查顺序**：先宿主机本机 `127.0.0.1` -> 宿主机 LAN IP -> VM ping -> VM curl -> 防火墙 -> 代理。

---

## 六、外网云服务器作为备用方案

当现场桥接/host-only 网络不可用（例如会场网络隔离、虚拟机网络异常）时，可改用外网云服务器：

### 方案 1：复用仓库已有线上实例（`http://8.210.39.250`）

- 仓库 README 说明线上部署在香港 ECS（Ubuntu 22.04，nginx 80 -> gunicorn `127.0.0.1:8000`，SQLite `/opt/microfarm/data/microfarm.db`，已初始化双微农园）。
- VM 模拟器直接指向云服务器（80 端口，无需写 `:5001`）：
  ```bash
  ./vm-simulator.sh http://8.210.39.250 --no-panel --no-video
  # 先单轮验证
  ./vm-simulator.sh http://8.210.39.250 --once --no-backfill
  ```
- 云服务器只需安全组放行 TCP 80（网页/API）；设备上报是主动出站 HTTP，不依赖局域网。
- 若要云端大屏显示电脑本地视频/真实摄像头，**FRP 已废弃，不再使用 frp 模板或隧道**：请使用 edge-kit 主动出站方案——Ubuntu VM 运行 `deploy/edge-kit/gateway` 转发数据、运行 `deploy/edge-kit/video/push_camera.sh` 将 Windows MJPEG（`8200~8203`）转 H.264 推送到云端 MediaMTX RTSP，再经 HLS 接入大屏（见 `deploy/edge-kit/README.md` 与 `deploy/edge-kit/server/HLS_SCREEN.md`）；也可改用仓库 README 中的「ESP32 定时 JPEG 直传」方案，不依赖本机中转或任何隧道。
- 注意：线上是课程演示实例，数据与密码为演示配置，不要用于正式环境。

### 方案 2：使用自己的云服务器（Ubuntu）

1. 在云服务器安全组放行入方向 TCP 80（或直接用 5001 测试），系统防火墙同步放行（`sudo ufw allow 80/tcp` 或 `5001/tcp`）。
2. 上传仓库 `app/`（或整仓）与 `demo-kit`，在云服务器执行：
   ```bash
   cd demo-kit
   ./host-start.sh /path/to/micro-farm
   # 外网访问：http://云服务器公网IP:5001
   ```
   正式演示更推荐按仓库 `app/deploy/microfarm.service` + `nginx-microfarm.conf` 使用 gunicorn + nginx 80 端口部署（SQLite 路径 `DB_BACKEND=sqlite`、`DB_PATH=/opt/microfarm/data/microfarm.db`），并先执行一次 `bootstrap_sqlite.py` 或手动初始化。
3. 本地电脑和 VM 的模拟器都指向 `http://云服务器公网IP`（或 `:5001`，取决于部署方式）：
   ```bash
   ./vm-simulator.sh http://云服务器公网IP --no-panel --no-video
   ```
4. 本地电脑的宿主机模拟器若不想在本机跑后端，也可在原地设置 `SERVER_URL=http://云服务器公网IP` 后运行 `simulator/computer_simulator.py --url http://云服务器公网IP`。
5. 公网部署务必修改默认账号密码并通过环境变量设置固定的 `SECRET_KEY`。

---

## 七、本次沙箱验证记录与未验证项

### 已验证（Linux 沙箱实测）

环境：Linux 容器，Python 3.13.5，虚拟环境依赖 `Flask 3.1.3 / opencv-python-headless 4.13.0.92 / gunicorn 23.0.0 / pytest 9.1.1`；宿主机局域网 IP 为 `10.76.180.25`（用该 IP 模拟 VM 访问宿主机）。

| 验证项 | 命令 / 做法 | 结果 |
|---|---|---|
| 宿主机一键启动 | `./host-start.sh /workspace/micro-farm-hntc0sh5` | 退出码 0；创建 `.venv`、pip 安装成功（含 opencv）、自动初始化 SQLite |
| SQLite 初始化自检 | `bootstrap_sqlite.py` | `sys_user=4, farm=2, sensor_node=4, sensor=19, reading=1116`，农园 `Computer微农园 / SMU微农园` |
| 全新空库初始化 | 对 `/tmp/fresh_microfarm.db` 执行 `bootstrap_sqlite.py` | 成功建库并写入相同演示数据（496 KB） |
| 后端监听 0.0.0.0 | `ss -ltnp` | `0.0.0.0:5001` 监听，进程为 `.venv/bin/python app.py 5001` |
| 后端接口（本机与 LAN IP） | `curl http://127.0.0.1:5001/`、`curl --noproxy '*' http://10.76.180.25:5001/api/screen/farms` | 均 HTTP 200，返回 `code=0` 及两个公开农园 |
| 模拟器面板与摄像头服务 | `curl http://127.0.0.1:8300/`、`curl http://127.0.0.1:8200/health` | 面板 HTTP 200；视频服务返回 `ok` |
| 宿主机模拟器上报 | 查看 `logs/simulator.log` 与 `/api/screen/dashboard` | 持续打印 `[上报] seq=1..`；大屏 `fresh=true`、`device=N-01 online`、`cameras.online=1` |
| VM 模拟器单轮上报（经 LAN IP） | `vm-simulator.sh http://10.76.180.25:5001 --once --no-backfill` | 预检通过，退出码 0；后端日志显示来源 `10.76.180.25` 的 3 次 heartbeat + 3 次 telemetry 均 200；`reading` 1669 -> 1683（+14） |
| VM 模拟器常驻循环 | `vm-simulator.sh http://10.76.180.25:5001 --no-panel --no-video --no-backfill --interval 2` | 输出 `[上报] seq=1..4`，Ctrl-C 后正常退出 |
| 连通性预检失败提示 | `vm-simulator.sh --url http://127.0.0.1:5999 --once` | 退出码 1，输出中文排查建议 |
| 端口占用检测 | 服务运行中再次执行 `host-start.sh` | 退出码 1，明确提示 5001 已被占用并给出处理命令 |
| 重启与 PID 正确性 | 结束进程后重新执行 `host-start.sh` | 新 PID 与 `run/*.pid` 一致，服务恢复上报 |
| 仓库未被改动 | `git status --short` | 无任何变更/未跟踪业务文件 |

### 未验证 / 需在现场确认

- **Windows `host-start.bat`**：当前沙箱为 Linux，无法执行 `.bat`，仅完成静态检查（CRLF 换行、UTF-8 无 BOM + `chcp 65001`、变量与引号处理、PowerShell 等待逻辑）。Windows 侧首次运行请按第三节操作，若遇路径/引号问题可先设置 `REPO_DIR` 或在 CMD 中手动执行等效命令。
- **macOS**：`host-start.sh` 使用 bash + python3，逻辑已在 Linux 验证，macOS 未实机运行。
- **真实 VMware/VirtualBox 桥接与 host-only 网络、Windows 防火墙**：沙箱中以「通过宿主机 LAN IP 10.76.180.25 访问 0.0.0.0:5001」模拟 VM 跨主机访问，未涉及真实虚拟网卡与防火墙；请按第五节排查。
- **真实 ESP32 摄像头中转（8100）**：无硬件未验证；`CAM_IP` 可选启动逻辑复用仓库脚本。
- **本地视频上传与解码**：已验证依赖安装、8200 服务 `/health` 及模拟器加载流程；未用真实视频文件验证播放画面。

### 默认演示账号（首次初始化写入）

| 用户名 | 密码 | 角色 |
|---|---|---|
| `admin` | `admin123` | 系统管理员 |
| `manager` | `manager123` | 园区负责人 |
| `grower` | `grower123` | 种植者 |
| `viewer` | `viewer123` | 普通用户 |
