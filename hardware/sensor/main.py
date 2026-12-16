# -*- coding: utf-8 -*-
"""微农云智 - ESP32-S3 传感器节点（MicroPython）

适配课程实验箱：DHT11(GPIO13) + 土壤湿度(GPIO4 ADC) + 光照(GPIO5 ADC)
可选：DS18B20 土壤温度(GPIO15)、继电器灌溉(GPIO6)、板载 RGB(GPIO48)

烧录前修改 WiFi / SERVER_URL / NODE_SN。
平台默认端口 5001；若改了端口，SERVER_URL 同步修改。
上报节点 NODE_SN=N-REAL 归属 SMU微农园（farm_id=2），传感器编号 S-31~S-35；
首次使用前在服务器 app 目录执行 tools/setup_groups.py 完成分组注册，
大屏顶部切换到 SMU微农园即可查看真实节点数据。
"""
import gc
import json
import time

import machine
import network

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
    import onewire
    import ds18x20
except ImportError:
    onewire = None
    ds18x20 = None

# ==================== 用户配置区 ====================
WIFI_SSID = "your-wifi"
WIFI_PASSWORD = "your-password"
SERVER_URL = "http://YOUR_SERVER_IP"   # 云服务器公网地址（热点直连，无需局域网）
NODE_SN = "N-REAL"                  # SMU微农园真实节点（与工具里的模拟组 N-01 区分）
FARM_ID = 2

# 真实节点在 SMU微农园 下使用的传感器编号（在服务器初始化时已登记）
SENSOR_CODE = {
    "soil_temperature": "S-31",     # DS18B20（可选）
    "soil_moisture": "S-32",        # 土壤湿度 ADC
    "air_temperature": "S-33",      # DHT11 温度
    "air_humidity": "S-34",         # DHT11 湿度
    "light": "S-35",                # 光照 ADC
}

DHT_MODEL = "DHT11"       # DHT11 / DHT22
DHT_PIN = 13
SOIL_ADC_PIN = 4          # 土壤湿度模拟量
LIGHT_ADC_PIN = 5         # 光照模拟量
RELAY_PIN = 6             # 继电器/电磁阀控制脚
RELAY_ACTIVE_LOW = True   # 低电平触发继电器
RGB_PIN = 48              # 板载 WS2812
ENABLE_DS18B20 = False    # 有 DS18B20 时置 True
DS18B20_PIN = 15

SAMPLE_INTERVAL = 60      # 采样并上报周期（秒）
HEARTBEAT_INTERVAL = 30   # 心跳周期（秒）
COMMAND_INTERVAL = 8      # 灌溉指令轮询周期（秒）
WIFI_TIMEOUT = 20
HTTP_TIMEOUT = 4
BUFFER_LIMIT = 120        # 断网缓存批次数
# ====================================================

# 土壤湿度标定：完全干燥与浸水时的 ADC 读数，按实际探头修改
SOIL_DRY_RAW = 3200
SOIL_WET_RAW = 1200
LIGHT_MAX_LUX = 100000

wlan = network.WLAN(network.STA_IF)
wlan.active(True)

if dht and DHT_MODEL.upper() == "DHT22":
    dht_sensor = dht.DHT22(machine.Pin(DHT_PIN))
elif dht:
    dht_sensor = dht.DHT11(machine.Pin(DHT_PIN))
else:
    dht_sensor = None

soil_adc = machine.ADC(machine.Pin(SOIL_ADC_PIN))
soil_adc.atten(machine.ADC.ATTN_11DB)
light_adc = machine.ADC(machine.Pin(LIGHT_ADC_PIN))
light_adc.atten(machine.ADC.ATTN_11DB)

relay = machine.Pin(RELAY_PIN, machine.Pin.OUT)
if RELAY_ACTIVE_LOW:
    relay.value(1)
else:
    relay.value(0)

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
    relay.value(0 if RELAY_ACTIVE_LOW else 1)


def relay_off():
    relay.value(1 if RELAY_ACTIVE_LOW else 0)


def iso_time():
    t = time.localtime()
    return "{:04d}-{:02d}-{:02d} {:02d}:{:02d}:{:02d}".format(
        t[0], t[1], t[2], t[3], t[4], t[5])


WIFI_STATUS = {
    1000: "IDLE", 1001: "CONNECTING", 1002: "WRONG_PASSWORD",
    1003: "NO_AP_FOUND", 1004: "CONNECT_FAIL",
}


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
    payload = {"node_sn": NODE_SN, "battery": 100, "rssi": wifi_rssi() or -60}
    if post_json("/api/devices/heartbeat", payload) is None:
        return False
    return True


def read_dht(items, ts):
    if dht_sensor is None:
        return
    for attempt in range(3):
        try:
            dht_sensor.measure()
            temp = dht_sensor.temperature()
            humi = dht_sensor.humidity()
            if temp is not None and humi is not None:
                items.append({"sensor_code": SENSOR_CODE["air_temperature"], "value": round(temp, 1), "quality": 0})
                items.append({"sensor_code": SENSOR_CODE["air_humidity"], "value": round(humi, 1), "quality": 0})
                return
        except Exception as exc:
            print("[DHT] 读取失败", attempt + 1, exc)
            time.sleep(0.3)
    print("[DHT] 连续 3 次失败，跳过本次")


def read_soil(items, ts):
    try:
        raw = soil_adc.read()
        moisture = (SOIL_DRY_RAW - raw) * 100.0 / (SOIL_DRY_RAW - SOIL_WET_RAW)
        moisture = max(0.0, min(100.0, moisture))
        items.append({"sensor_code": SENSOR_CODE["soil_moisture"], "value": round(moisture, 2), "quality": 0})
    except Exception as exc:
        print("[土壤] 读取失败", exc)


def read_light(items, ts):
    try:
        raw = light_adc.read()
        lux = raw * LIGHT_MAX_LUX / 4095.0
        items.append({"sensor_code": SENSOR_CODE["light"], "value": round(lux, 1), "quality": 0})
    except Exception as exc:
        print("[光照] 读取失败", exc)


def read_ds18b20(items, ts):
    if not ENABLE_DS18B20 or onewire is None:
        return
    try:
        bus = onewire.OneWire(machine.Pin(DS18B20_PIN))
        ds = ds18x20.DS18X20(bus)
        roms = ds.scan()
        if not roms:
            return
        ds.convert_temp()
        time.sleep_ms(750)
        value = ds.read_temp(roms[0])
        items.append({"sensor_code": SENSOR_CODE["soil_temperature"], "value": round(value, 2), "quality": 0})
    except Exception as exc:
        print("[DS18B20] 读取失败", exc)


buffer = []
seq = 0
active_task = None


def collect_once():
    global seq
    ts = iso_time()
    items = []
    read_dht(items, ts)
    read_soil(items, ts)
    read_light(items, ts)
    read_ds18b20(items, ts)
    if not items:
        return
    seq += 1
    buffer.append({"node_sn": NODE_SN, "farm_id": FARM_ID, "seq": seq, "measurements": items})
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
              {"status": status, "result": result})


def poll_commands():
    global active_task
    if active_task is not None:
        return
    data = get_json("/api/devices/{}/commands".format(NODE_SN))
    if not data or not data.get("commands"):
        return
    for cmd in data["commands"]:
        action = cmd.get("action")
        if action == "start":
            duration = int(cmd.get("duration_sec") or 300)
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


def main():
    print("=" * 52)
    print("微农云智节点 {} 启动".format(NODE_SN))
    print("服务器:", SERVER_URL)
    print("=" * 52)
    relay_off()
    last_heartbeat = 0
    last_sample = 0
    last_command = 0
    last_gc = time.time()
    while True:
        if not wlan.isconnected():
            # 断网也继续采样并写缓存，恢复后按 seq 补传
            connect_wifi()
        now = time.time()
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
