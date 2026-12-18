# -*- coding: utf-8 -*-
"""Wokwi ESP32-S3 微农云智节点仿真固件（MicroPython）。

与真实固件 hardware/sensor/main.py 共用：
  - pins.py / farm_core.py（由 wokwi/sync_shared.py 从 hardware/ 同步，禁止改副本）
  - 同一套引脚：DHT GPIO4 / 光敏 GPIO5 / 土壤湿度 GPIO6 / DS18B20 GPIO7 /
                RGB GPIO16 / 继电器 GPIO8（外部 10k 上拉到 3V3）/ ILI9341 使用 ST7789 同引脚
  - 同一套协议字段：POST /api/telemetry/batch、/api/devices/heartbeat、
    GET /api/devices/<sn>/commands、POST .../ack

Wokwi 元件等价关系：
  - DHT22 代替 DHT11（Wokwi 无 DHT11，单总线时序/库相同）
  - 光敏模块 AO 代替真实光敏
  - 电位器代替土壤湿度模拟探头（Wokwi 无土壤湿度传感器）
  - ILI9341 代替 ST7789（SPI 引脚一致，Wokwi 无 ST7789）
  - 继电器使用 pnp 属性 = 低电平吸合，与真实板 RELAY_ACTIVE_LOW=True 一致
  - OV2640 摄像头 Wokwi 不支持，改用 simulator/camera_service.py 本地视频服务
"""
import gc
import json
import sys
import time

import machine

import pins
import farm_core

try:
    import dht
except ImportError:
    dht = None

try:
    import neopixel
except ImportError:
    neopixel = None

try:
    import onewire
    import ds18x20
except ImportError:
    onewire = None
    ds18x20 = None

NODE_SN = "N-SIM"
FARM_ID = 1
SAMPLE_INTERVAL = 2
HEARTBEAT_EVERY = 2
LIGHT_MAX_LUX = 100000
ENABLE_NETWORK = False
SERVER_URL = "http://host.wokwi.internal:5001"   # 仅 ENABLE_NETWORK=True 且 Wokwi 私有网关时使用
DEVICE_TOKEN = ""                                # 云端启用 DEVICE_API_TOKEN 时填写同一 Token
DEMO_IRRIGATION_EVERY = 10                       # 每 10 轮本地演示一次继电器吸合/释放

wlan = None
if ENABLE_NETWORK:
    import network
    try:
        import urequests as requests
    except ImportError:
        import requests
    wlan = network.WLAN(network.STA_IF)
    wlan.active(True)
    wlan.connect("Wokwi-GUEST", "")


def post_json(path, payload):
    if not ENABLE_NETWORK or wlan is None or not wlan.isconnected():
        return None
    try:
        headers = {"Content-Type": "application/json"}
        if DEVICE_TOKEN:
            headers["Authorization"] = "Bearer " + str(DEVICE_TOKEN)
        res = requests.post(SERVER_URL.rstrip("/") + path,
                            data=json.dumps(payload), headers=headers)
        try:
            if getattr(res, "status_code", 0) != 200:
                return None
            try:
                return res.json()
            except Exception:
                return {}
        finally:
            res.close()
    except Exception as exc:
        print("[HTTP] 发送失败", path, repr(exc))
        return None


def get_json(path):
    if not ENABLE_NETWORK or wlan is None or not wlan.isconnected():
        return None
    try:
        headers = {"Authorization": "Bearer " + str(DEVICE_TOKEN)} if DEVICE_TOKEN else {}
        res = requests.get(SERVER_URL.rstrip("/") + path, headers=headers)
        try:
            if getattr(res, "status_code", 0) != 200:
                return None
            return res.json()
        finally:
            res.close()
    except Exception as exc:
        print("[HTTP] 获取失败", path, repr(exc))
        return None


# ---------------- 外设初始化（引脚全部来自 pins.py） ----------------
dht_sensor = dht.DHT22(machine.Pin(pins.DHT_PIN)) if dht else None

light_adc = None
try:
    light_adc = machine.ADC(machine.Pin(pins.LIGHT_ADC_PIN))
    light_adc.atten(machine.ADC.ATTN_11DB)
except Exception as exc:
    print("[ADC] 光照初始化失败", repr(exc))

soil_adc = None
try:
    soil_adc = machine.ADC(machine.Pin(pins.SOIL_MOISTURE_ADC_PIN))
    soil_adc.atten(machine.ADC.ATTN_11DB)
except Exception as exc:
    print("[ADC] 土壤湿度初始化失败", repr(exc))

ds_sensor = None
if onewire is not None and ds18x20 is not None:
    try:
        ds_sensor = ds18x20.DS18X20(onewire.OneWire(machine.Pin(pins.DS18B20_PIN)))
        print("[DS18B20] 扫描到设备:", len(ds_sensor.scan()))
    except Exception as exc:
        print("[DS18B20] 初始化失败", repr(exc))
        ds_sensor = None

# 与真实固件一致：一次性以“释放”电平配置输出；GPIO8 复位/上电为高阻，
# 控制端外部 10k 上拉到 3V3，固件运行前也保持高电平=继电器释放。
relay = machine.Pin(pins.RELAY_PIN, machine.Pin.OUT, value=farm_core.relay_level(False, pins.RELAY_ACTIVE_LOW))

rgb = None
if neopixel is not None:
    try:
        rgb = neopixel.NeoPixel(machine.Pin(pins.RGB_PIN), 1)
    except Exception as exc:
        print("[RGB] 初始化失败", repr(exc))


def rgb_color(r, g, b):
    if rgb is not None:
        rgb[0] = (r, g, b)
        rgb.write()


# ---------------- LCD：ILI9341 等价 ST7789 引脚 ----------------
lcd_spi = None
lcd_dc = machine.Pin(pins.LCD_RS_PIN, machine.Pin.OUT)
lcd_cs = machine.Pin(pins.LCD_CS_PIN, machine.Pin.OUT)
lcd_bl = machine.Pin(pins.LCD_BL_PIN, machine.Pin.OUT, value=1)


def lcd_init():
    global lcd_spi
    try:
        lcd_spi = machine.SPI(1, baudrate=1000000, polarity=0, phase=0,
                              sck=machine.Pin(pins.LCD_SCL_PIN),
                              mosi=machine.Pin(pins.LCD_SDI_PIN),
                              miso=machine.Pin(pins.LCD_SDO_PIN))
        lcd_cs.value(0)
        lcd_cmd(0x01)
        time.sleep_ms(120)
        lcd_cmd(0x11)
        time.sleep_ms(120)
        lcd_cmd(0x3A)
        lcd_data(bytes([0x55]))
        lcd_cmd(0x29)
        lcd_cs.value(1)
        print("[LCD] ILI9341 等价 ST7789 引脚初始化完成")
    except Exception as exc:
        lcd_spi = None
        print("[LCD] 初始化跳过", repr(exc))


def lcd_cmd(cmd):
    lcd_dc.value(0)
    lcd_spi.write(bytes([cmd]))


def lcd_data(data):
    lcd_dc.value(1)
    lcd_spi.write(data)


# ---------------- 采集与协议 ----------------
def read_all():
    items = []
    temp = 24.0
    humi = 55.0
    if dht_sensor is not None:
        try:
            dht_sensor.measure()
            temp = round(dht_sensor.temperature(), 1)
            humi = round(dht_sensor.humidity(), 1)
        except Exception as exc:
            print("[DHT] 读取失败", repr(exc))
    soil_temp = temp
    if ds_sensor is not None:
        try:
            devices = ds_sensor.devices or ds_sensor.scan()
            if devices and ds_sensor.convert_temp():
                time.sleep_ms(750)
                value = ds_sensor.read_temp(devices[0])
                if value is not None:
                    soil_temp = round(value, 1)
        except Exception as exc:
            print("[DS18B20] 读取失败", repr(exc))

    soil_moisture = humi
    if soil_adc is not None:
        try:
            soil_moisture = round(soil_adc.read() * 100.0 / 4095.0, 1)
        except Exception as exc:
            print("[土壤湿度] 读取失败", repr(exc))

    light = 0.0
    if light_adc is not None:
        try:
            light = round(light_adc.read() * LIGHT_MAX_LUX / 4095.0, 1)
        except Exception as exc:
            print("[光照] 读取失败", repr(exc))

    items.append(farm_core.measurement(farm_core.SENSOR_CODE["soil_temperature"], soil_temp))
    items.append(farm_core.measurement(farm_core.SENSOR_CODE["soil_moisture"], soil_moisture))
    items.append(farm_core.measurement(farm_core.SENSOR_CODE["air_temperature"], temp))
    items.append(farm_core.measurement(farm_core.SENSOR_CODE["air_humidity"], humi))
    items.append(farm_core.measurement(farm_core.SENSOR_CODE["light"], light))
    return items


def relay_on():
    relay.value(farm_core.relay_level(True, pins.RELAY_ACTIVE_LOW))


def relay_off():
    relay.value(farm_core.relay_level(False, pins.RELAY_ACTIVE_LOW))


active_task = None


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
        if cmd["action"] == "start":
            relay_on()
            active_task = {"task_id": cmd["task_id"],
                           "until": time.time() + cmd["duration_sec"]}
            ack_command(cmd["task_id"], "running", "relay on")
            print("[CMD] start task={} relay={}".format(cmd["task_id"], pins.RELAY_PIN))
        elif cmd["action"] == "stop":
            relay_off()
            ack_command(cmd["task_id"], "done", "relay off")
            print("[CMD] stop relay={}".format(pins.RELAY_PIN))
        break


def check_irrigation():
    global active_task
    if active_task is None:
        return
    if time.time() >= active_task["until"]:
        relay_off()
        ack_command(active_task["task_id"], "done", "duration finished")
        print("[CMD] stop relay={}".format(pins.RELAY_PIN))
        active_task = None


def main():
    print("=" * 52)
    print("MicroFarm Wokwi ESP32-S3 节点:", NODE_SN, "farm", FARM_ID)
    print("GPIO: DHT={} 光敏={} 土壤={} DS18B20={} RGB={} 继电器={} LCD={}/{}/{}/{}".format(
        pins.DHT_PIN, pins.LIGHT_ADC_PIN, pins.SOIL_MOISTURE_ADC_PIN, pins.DS18B20_PIN,
        pins.RGB_PIN, pins.RELAY_PIN, pins.LCD_SCL_PIN, pins.LCD_SDI_PIN,
        pins.LCD_CS_PIN, pins.LCD_RS_PIN))
    lcd_init()
    rgb_color(0, 30, 0)
    seq = 0
    last_heartbeat = 0
    last_command = 0
    while True:
        seq += 1
        items = read_all()
        payload = farm_core.build_telemetry_payload(NODE_SN, FARM_ID, seq, items)
        print("[UPLOAD] /api/telemetry/batch " + json.dumps(payload))
        post_json("/api/telemetry/batch", payload)

        if seq - last_heartbeat >= HEARTBEAT_EVERY:
            last_heartbeat = seq
            hb = farm_core.build_heartbeat_payload(NODE_SN, 100, -48)
            print("[HEARTBEAT] " + json.dumps(hb))
            post_json("/api/devices/heartbeat", hb)

        # 联网模式使用与真实固件相同的指令轮询/回执端点与字段；
        # 离线模式保留本地演示，仍复用同一套 normalize_command/build_ack_payload。
        if ENABLE_NETWORK:
            poll_commands()
            check_irrigation()
        elif seq % DEMO_IRRIGATION_EVERY == 1:
            cmd = farm_core.normalize_command({"task_id": seq, "action": "start", "duration_sec": 5})
            if cmd is not None:
                relay_on()
                print("[CMD] start task={} relay={}".format(
                    cmd["task_id"], pins.RELAY_PIN), json.dumps(farm_core.build_ack_payload("running", "relay on")))
        elif seq % DEMO_IRRIGATION_EVERY == 3:
            relay_off()
            print("[CMD] stop relay={}".format(pins.RELAY_PIN),
                  json.dumps(farm_core.build_ack_payload("done", "duration finished")))

        rgb_color(0, 30, 0) if seq % 2 else rgb_color(0, 0, 30)
        if seq % 20 == 0:
            gc.collect()
        time.sleep(SAMPLE_INTERVAL)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        relay_off()
        print("[STOP] relay off")
        sys.exit(0)
