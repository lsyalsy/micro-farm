# -*- coding: utf-8 -*-
"""微农云智 - 普中 ESP32-S3 AI 机器视觉大板单板综合节点（MicroPython）

同一块大板上同时完成：
  - DHT22 温湿度（GPIO4）：替代展示土壤温度 S-31 / 土壤湿度 S-32，
    同时上报真实空气温湿度 S-33 / S-34
  - 光敏传感器（GPIO5 ADC）：光照 S-35
  - 继电器（GPIO8，低电平吸合，控制端外部 10k 上拉到 3V3）：轮询平台灌溉指令
  - 板载 RGB 彩灯（GPIO16）：WiFi 连接状态指示
  - OV2640 摄像头（板载 FPC）：每 5 秒抓拍 JPEG 直传平台

烧录前修改 WiFi / SERVER_URL / CAMERA_ID / CAMERA_TOKEN。
本固件为单任务轮询：不要再同时运行 camera/main.py（阻塞式图传）或
camera/upload_main.py，否则会抢占摄像头和网络。

上报节点 NODE_SN=N-REAL，传感器编号 S-31~S-35；
首次使用前在服务器 app 目录执行 tools/setup_groups.py 完成注册，
数据直接进入统一环境监测大屏。
"""
import gc
import json
import os
import time

import machine
import network

import pins
import farm_core

try:
    import urequests as requests
except ImportError:
    import requests

try:
    import dht
except ImportError:
    dht = None

try:
    import neopixel
except ImportError:
    neopixel = None

try:
    import esp32
except ImportError:
    esp32 = None

try:
    import sensor as camera_sensor
except ImportError:
    camera_sensor = None

# ==================== 用户配置区 ====================
WIFI_SSID = "your-wifi"
WIFI_PASSWORD = "your-password"
SERVER_URL = "http://YOUR_SERVER_IP"   # 云服务器公网地址（热点直连，无需局域网）
NODE_SN = "N-REAL"                  # SMU微农园真实节点（与工具里的模拟组 N-01 区分）
FARM_ID = 2
# 云端启用 DEVICE_API_TOKEN 后填写同一 Token（学校服务器默认启用；本地演示可留空）
DEVICE_TOKEN = ""

# 真实节点在 SMU微农园 下使用的传感器编号（与 Wokwi/模拟器共用 farm_core.SENSOR_CODE）
SENSOR_CODE = farm_core.SENSOR_CODE

# ---- 引脚统一来自 hardware/pins.py（各节点不再硬编码 GPIO） ----
DHT_MODEL = pins.DHT_MODEL        # DHT11 / DHT22
DHT_PIN = pins.DHT_PIN            # DHT DATA
LIGHT_ADC_PIN = pins.LIGHT_ADC_PIN  # 光敏 AO（ADC1_CH4）
SOIL_MOISTURE_ADC_PIN = pins.SOIL_MOISTURE_ADC_PIN  # 土壤湿度 AO（预留，ADC1_CH5）
DS18B20_PIN = pins.DS18B20_PIN    # DS18B20 DQ（预留，单总线）
RELAY_PIN = pins.RELAY_PIN        # 继电器 REL（GPIO8，控制端 10k 上拉到 3V3）
RELAY_ACTIVE_LOW = pins.RELAY_ACTIVE_LOW
RGB_PIN = pins.RGB_PIN            # 大板 RGB 彩灯模块 WS

# 可选真实探头：未接时 S-31/S-32 继续由 DHT 替代展示，保持既有演示行为
ENABLE_SOIL_MOISTURE = False      # 接土壤湿度模拟探头后改 True（GPIO6）
ENABLE_DS18B20 = False            # 接 DS18B20 后改 True（GPIO7，需 4.7k 上拉）

# ---- 摄像头：OV2640 定时抓拍直传 ----
ENABLE_CAMERA = True
CAMERA_ID = 0
CAMERA_TOKEN = "paste-upload-token-here"
CAMERA_UPLOAD_INTERVAL = 5    # 抓拍上传成功后的间隔（秒）
CAMERA_RETRY_INTERVAL = 10    # 抓拍/上传失败后的重试间隔（秒）
CAMERA_HTTP_TIMEOUT = 12
JPEG_QUALIFY_MIN_BYTES = 1024
MAX_JPEG_BYTES = 2 * 1024 * 1024
# auto：先试 snapshot(path)，再试 capture()/snapshot() 直接返回 bytes
CAPTURE_MODE = "auto"
CAPTURE_PATH = "/microfarm_latest.jpg"

SAMPLE_INTERVAL = 60      # 采样并上报周期（秒）
HEARTBEAT_INTERVAL = 30   # 心跳周期（秒）
COMMAND_INTERVAL = 8      # 灌溉指令轮询周期（秒）
WIFI_TIMEOUT = 20
HTTP_TIMEOUT = 4
BUFFER_LIMIT = 120        # 断网缓存批次数
# ====================================================

LIGHT_MAX_LUX = 100000    # 光敏换算上限，可按实际模块标定

wlan = network.WLAN(network.STA_IF)
wlan.active(True)

if dht and DHT_MODEL.upper() == "DHT22":
    dht_sensor = dht.DHT22(machine.Pin(DHT_PIN))
elif dht:
    dht_sensor = dht.DHT11(machine.Pin(DHT_PIN))
else:
    dht_sensor = None

light_adc = machine.ADC(machine.Pin(LIGHT_ADC_PIN))
light_adc.atten(machine.ADC.ATTN_11DB)

soil_adc = None
if ENABLE_SOIL_MOISTURE:
    soil_adc = machine.ADC(machine.Pin(SOIL_MOISTURE_ADC_PIN))
    soil_adc.atten(machine.ADC.ATTN_11DB)

ds18b20 = None
if ENABLE_DS18B20:
    try:
        import onewire
        import ds18x20
        _ow = onewire.OneWire(machine.Pin(DS18B20_PIN))
        ds18b20 = ds18x20.DS18X20(_ow)
        print("[DS18B20] 扫描到设备:", len(ds18b20.scan()))
    except Exception as exc:
        print("[DS18B20] 初始化失败，回退 DHT 替代:", repr(exc))
        ds18b20 = None

# 以“释放”电平一次性配置输出；GPIO8 非 strapping，复位/上电为高阻，
# 控制端 REL/IN 外部 10k 上拉到 3V3，固件运行前也保持高电平释放。
relay = machine.Pin(RELAY_PIN, machine.Pin.OUT, value=farm_core.relay_level(False, RELAY_ACTIVE_LOW))

# 板载 RGB：优先用 RMT（部分固件 neopixel 有 bug）
_rgb_rmt = None
_rgb_np = None
try:
    if esp32 is not None and hasattr(esp32, "RMT"):
        _rgb_rmt = esp32.RMT(0, pin=machine.Pin(RGB_PIN), clock_div=8)
except Exception:
    _rgb_rmt = None
if _rgb_rmt is None and neopixel is not None:
    try:
        _rgb_np = neopixel.NeoPixel(machine.Pin(RGB_PIN), 1)
    except Exception:
        _rgb_np = None


def rgb_write(r, g, b):
    """写入板载 WS2812；失败时静默忽略，不影响采集。"""
    r, g, b = max(0, min(255, int(r))), max(0, min(255, int(g))), max(0, min(255, int(b)))
    if _rgb_rmt is not None:
        pulses = []
        for byte in (g, r, b):          # WS2812 顺序 GRB
            for i in range(7, -1, -1):
                pulses += [8, 4] if (int(byte) >> i) & 1 else [4, 8]
        _rgb_rmt.write_pulses(pulses + [600], 1)
    elif _rgb_np is not None:
        _rgb_np[0] = (r, g, b)
        _rgb_np.write()


def rgb_off():
    rgb_write(0, 0, 0)


def relay_on():
    relay.value(farm_core.relay_level(True, RELAY_ACTIVE_LOW))


def relay_off():
    relay.value(farm_core.relay_level(False, RELAY_ACTIVE_LOW))


def iso_time():
    return farm_core.iso_time_from_localtime(time.localtime())


WIFI_STATUS = farm_core.WIFI_STATUS


def connect_wifi():
    if wlan.isconnected():
        return True
    # 关闭再打开，清掉残留连接状态
    try:
        wlan.active(False)
        time.sleep(0.3)
        wlan.active(True)
        time.sleep(0.3)
    except Exception:
        pass
    print("[WiFi] 连接", WIFI_SSID)
    try:
        wlan.connect(WIFI_SSID, WIFI_PASSWORD)
    except Exception as exc:
        print("[WiFi] 发起连接失败:", exc)
        return False
    start = time.time()
    while not wlan.isconnected():
        if time.time() - start > WIFI_TIMEOUT:
            code = wlan.status()
            print("[WiFi] 超时 status={} ({})".format(code, WIFI_STATUS.get(code, "未知")))
            rgb_write(40, 0, 0)
            return False
        rgb_write(0, 0, 30)
        time.sleep(0.4)
        rgb_off()
        time.sleep(0.4)
    ip = wlan.ifconfig()[0]
    print("[WiFi] 已连接，IP =", ip)
    rgb_write(0, 40, 0)
    time.sleep(0.3)
    rgb_off()
    return True


def _request(method, url, payload=None):
    headers = {"Content-Type": "application/json"}
    if DEVICE_TOKEN:
        headers["Authorization"] = "Bearer " + str(DEVICE_TOKEN)
    data = json.dumps(payload) if payload is not None else None
    try:
        return requests.request(method, url, data=data, headers=headers, timeout=HTTP_TIMEOUT)
    except TypeError:
        # 极旧固件不支持 timeout
        return requests.request(method, url, data=data, headers=headers)


def post_json(path, payload):
    if not wlan.isconnected():
        return None
    response = None
    try:
        response = _request("POST", SERVER_URL + path, payload)
        text = response.text
        if response.status_code != 200:
            print("[HTTP]", path, response.status_code, text[:120])
            return None
        try:
            return response.json()
        except Exception:
            return {}
    except Exception as exc:
        print("[HTTP] POST 失败", path, exc)
        return None
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:
                pass


def get_json(path):
    if not wlan.isconnected():
        return None
    response = None
    try:
        response = _request("GET", SERVER_URL + path)
        if response.status_code != 200:
            return None
        return response.json()
    except Exception as exc:
        print("[HTTP] GET 失败", path, exc)
        return None
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:
                pass


def wifi_rssi():
    try:
        value = wlan.status("rssi")
        if isinstance(value, int):
            return value
    except Exception:
        pass
    return None


def send_heartbeat():
    payload = farm_core.build_heartbeat_payload(NODE_SN, 100, wifi_rssi() or -60)
    if post_json("/api/devices/heartbeat", payload) is None:
        return False
    return True


def read_dht(items, ts):
    if dht_sensor is None:
        return
    for attempt in range(2):
        try:
            dht_sensor.measure()
            temp = dht_sensor.temperature()
            humi = dht_sensor.humidity()
            if temp is not None and humi is not None:
                t = round(temp, 1)
                h = round(humi, 1)
                # 未接真实探头时，土壤温湿度继续用 DHT 数据替代展示
                if ds18b20 is None:
                    items.append(farm_core.measurement(SENSOR_CODE["soil_temperature"], t))
                if soil_adc is None:
                    items.append(farm_core.measurement(SENSOR_CODE["soil_moisture"], h))
                items.append(farm_core.measurement(SENSOR_CODE["air_temperature"], t))
                items.append(farm_core.measurement(SENSOR_CODE["air_humidity"], h))
                return
        except Exception as exc:
            print("[DHT] 读取失败", attempt + 1, exc)
            if attempt == 0:
                time.sleep(2)
    print("[DHT] 连续 2 次失败，跳过本次")


def read_soil_moisture(items, ts):
    if soil_adc is None:
        return
    try:
        raw = soil_adc.read()
        pct = raw * 100.0 / 4095.0
        items.append(farm_core.measurement(SENSOR_CODE["soil_moisture"], round(pct, 1)))
    except Exception as exc:
        print("[土壤湿度] 读取失败", exc)


def read_ds18b20(items, ts):
    if ds18b20 is None:
        return
    try:
        devices = ds18b20.devices or ds18b20.scan()
        if not devices or not ds18b20.convert_temp():
            return
        time.sleep_ms(750)
        temp = ds18b20.read_temp(devices[0])
        if temp is not None:
            items.append(farm_core.measurement(SENSOR_CODE["soil_temperature"], round(temp, 1)))
    except Exception as exc:
        print("[DS18B20] 读取失败", exc)


def read_light(items, ts):
    try:
        raw = light_adc.read()
        lux = raw * LIGHT_MAX_LUX / 4095.0
        items.append({"sensor_code": SENSOR_CODE["light"], "value": round(lux, 1), "quality": 0})
    except Exception as exc:
        print("[光照] 读取失败", exc)


buffer = []
seq = 0
active_task = None


def collect_once():
    global seq
    ts = iso_time()
    items = []
    read_dht(items, ts)
    read_soil_moisture(items, ts)
    read_ds18b20(items, ts)
    read_light(items, ts)
    if not items:
        return
    seq += 1
    buffer.append(farm_core.build_telemetry_payload(NODE_SN, FARM_ID, seq, items))
    if len(buffer) > BUFFER_LIMIT:
        buffer.pop(0)


def flush_buffer():
    while buffer:
        payload = buffer[0]
        result = post_json("/api/telemetry/batch", payload)
        if result is None:
            return False
        buffer.pop(0)
        print("[上报] seq={} inserted={} skipped={}".format(
            payload.get("seq"), result.get("inserted"), result.get("skipped")))
    return True


def ack_command(task_id, status, result=""):
    post_json("/api/devices/{}/commands/{}/ack".format(NODE_SN, task_id),
              farm_core.build_ack_payload(status, result))


def poll_commands():
    global active_task
    if active_task is not None:
        return
    data = get_json("/api/devices/{}/commands".format(NODE_SN))
    if not data or not data.get("commands"):
        return
    for raw_cmd in data["commands"]:
        cmd = farm_core.normalize_command(raw_cmd)
        if cmd is None:
            continue
        action = cmd["action"]
        if action == "start":
            duration = cmd["duration_sec"]
            relay_on()
            active_task = {"task_id": cmd["task_id"], "until": time.time() + duration}
            ack_command(cmd["task_id"], "running", "relay on")
            print("[灌溉] 启动", duration, "秒")
        elif action == "stop":
            relay_off()
            ack_command(cmd["task_id"], "done", "relay off")
            print("[灌溉] 停止")
        break


def check_irrigation():
    global active_task
    if active_task is None:
        return
    if time.time() >= active_task["until"]:
        relay_off()
        ack_command(active_task["task_id"], "done", "duration finished")
        print("[灌溉] 到时关闭")
        active_task = None


# ==================== 摄像头：OV2640 定时抓拍直传 ====================
def camera_configured():
    return (ENABLE_CAMERA and CAMERA_ID > 0 and bool(CAMERA_TOKEN)
            and not str(CAMERA_TOKEN).startswith("paste-"))


def init_camera():
    if not camera_configured():
        print("[CAM] 未配置 CAMERA_ID / CAMERA_TOKEN，跳过摄像头")
        return None
    if camera_sensor is None:
        print("[CAM] 当前固件缺少 sensor 模块，跳过摄像头")
        return None
    try:
        cam = camera_sensor.OV2640()
        cam.reset()
        cam.set_framesize(camera_sensor.QVGA)  # 320x240
        try:
            cam.set_quality(85)
        except Exception:
            pass
        print("[OK] OV2640 初始化成功（QVGA 320x240）")
        return cam
    except Exception as exc:
        print("[FAIL] OV2640 初始化失败:", repr(exc))
        return None


def read_file_bytes(path):
    chunks = []
    total = 0
    with open(path, "rb") as fp:
        while True:
            chunk = fp.read(4096)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_JPEG_BYTES:
                raise ValueError("JPEG 超过 MAX_JPEG_BYTES")
            chunks.append(chunk)
    return b"".join(chunks)


def normalize_jpeg(value):
    """兼容 bytes / bytearray / memoryview 以及部分图像对象的 to_bytes()。"""
    if value is None:
        return None
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value)
    for method_name in ("to_bytes", "jpeg", "compressed"):
        method = getattr(value, method_name, None)
        if callable(method):
            try:
                data = method()
                if isinstance(data, (bytes, bytearray, memoryview)):
                    return bytes(data)
            except Exception:
                pass
    return None


def capture_jpeg(cam):
    """抓拍一帧并返回 JPEG bytes。"""
    mode = CAPTURE_MODE.lower()
    if mode not in ("auto", "snapshot", "capture"):
        raise ValueError("CAPTURE_MODE 只能是 auto/snapshot/capture")

    if mode in ("auto", "snapshot"):
        try:
            try:
                os.remove(CAPTURE_PATH)
            except OSError:
                pass
            result = cam.snapshot(CAPTURE_PATH)
            data = read_file_bytes(CAPTURE_PATH)
            if data:
                return data
            data = normalize_jpeg(result)
            if data:
                return data
        except TypeError as exc:
            print("[CAM] snapshot(path) 参数不兼容:", exc)
        except Exception as exc:
            print("[CAM] snapshot(path) 失败:", repr(exc))
            if mode == "snapshot":
                raise

    if mode in ("auto", "capture"):
        for method_name in ("capture", "snapshot"):
            method = getattr(cam, method_name, None)
            if not callable(method):
                continue
            try:
                data = normalize_jpeg(method())
                if data:
                    return data
            except TypeError as exc:
                print("[CAM] %s() 需要参数: %s" % (method_name, exc))
            except Exception as exc:
                print("[CAM] %s() 失败: %r" % (method_name, exc))

    raise RuntimeError("无法取得 JPEG，请检查 CAPTURE_MODE 与摄像头初始化日志")


def upload_frame(data):
    if not CAMERA_ID or CAMERA_ID <= 0:
        raise ValueError("CAMERA_ID 还没填写")
    if not CAMERA_TOKEN or str(CAMERA_TOKEN).startswith("paste-"):
        raise ValueError("CAMERA_TOKEN 还没填写")
    if len(data) > MAX_JPEG_BYTES:
        raise ValueError("帧太大：%d 字节" % len(data))
    if not data.startswith(b"\xff\xd8\xff"):
        raise ValueError("不是 JPEG（文件头不是 FFD8FF）")

    url = "%s/api/device/cameras/%d/frame" % (SERVER_URL.rstrip("/"), CAMERA_ID)
    headers = {
        "Content-Type": "image/jpeg",
        "Authorization": "Bearer " + str(CAMERA_TOKEN),
        "Content-Length": str(len(data)),
    }
    response = None
    try:
        try:
            response = requests.post(url, data=data, headers=headers, timeout=CAMERA_HTTP_TIMEOUT)
        except TypeError:
            response = requests.post(url, data=data, headers=headers)
        text = getattr(response, "text", "")
        status_code = getattr(response, "status_code", 0)
        if status_code != 200:
            raise RuntimeError("HTTP %s %s" % (status_code, str(text)[:180]))
        print("[CAM] 上传成功 %d bytes" % len(data))
        return True
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:
                pass


def upload_camera_once(cam):
    if cam is None or not wlan.isconnected():
        return False
    try:
        data = capture_jpeg(cam)
        if len(data) < JPEG_QUALIFY_MIN_BYTES:
            raise RuntimeError("JPEG 只有 %d 字节" % len(data))
        upload_frame(data)
        return True
    except Exception as exc:
        print("[CAM] 抓拍/上传失败:", repr(exc))
        return False


def main():
    print("=" * 52)
    print("微农云智单板节点 {} 启动".format(NODE_SN))
    print("服务器:", SERVER_URL)
    print("GPIO: DHT={} 光敏ADC={} 土壤ADC={} DS18B20={} 继电器={} RGB={}".format(
        DHT_PIN, LIGHT_ADC_PIN, SOIL_MOISTURE_ADC_PIN, DS18B20_PIN, RELAY_PIN, RGB_PIN))
    print("=" * 52)
    relay_off()
    cam = init_camera()
    time.sleep(2)  # 给 DHT22 上电稳定时间；摄像头未启用时也保证首次采集可靠
    last_heartbeat = 0
    last_sample = 0
    last_command = 0
    last_frame = 0
    camera_ok = True
    last_gc = time.time()
    while True:
        if not wlan.isconnected():
            # 断网也继续采样并写缓存，恢复后按 seq 补传
            connect_wifi()
        now = time.time()
        if cam is not None:
            frame_interval = CAMERA_UPLOAD_INTERVAL if camera_ok else CAMERA_RETRY_INTERVAL
            if now - last_frame >= frame_interval:
                camera_ok = upload_camera_once(cam)
                last_frame = now
        if now - last_heartbeat >= HEARTBEAT_INTERVAL:
            send_heartbeat()
            last_heartbeat = now
        if now - last_command >= COMMAND_INTERVAL:
            poll_commands()
            last_command = now
        if now - last_sample >= SAMPLE_INTERVAL:
            collect_once()
            flush_buffer()
            last_sample = now
        check_irrigation()
        if now - last_gc >= 60:
            gc.collect()
            last_gc = now
        time.sleep(1)


if __name__ == "__main__":
    main()
