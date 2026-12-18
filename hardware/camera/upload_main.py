# -*- coding: utf-8 -*-
"""普中 ESP32-S3 + OV2640：定时抓拍并主动上传到微农云智。

与原 main.py 的 cam.stream() 网页图传并存：
  - main.py        ：局域网 MJPEG 图传 /capture，可随时烧回；
  - upload_main.py ：本文件，设备主动 POST JPEG，不需要电脑中转或 frp。

第一次使用：
  1. 先在平台管理端切换到 SMU微农园 → 视频监控 → 新建摄像头；
     接入模式选择“ESP32 定时直传 JPEG”，复制 CAMERA_ID / CAMERA_TOKEN。
  2. 修改下面的 WIFI_SSID、WIFI_PASSWORD、SERVER_BASE、CAMERA_ID、CAMERA_TOKEN。
  3. Thonny 先运行本文件，但不要立即设置为开机自启；看串口自检结果。
  4. 若 CAPTURE_MODE="auto" 无法拍照，按串口提示尝试 "snapshot" / "capture"。
  5. 连续出现 [UPLOAD] OK 后，再把本文件另存为设备上的 main.py；
     原网页图传 main.py 请先在电脑上保留一份。

注意：
  - ESP32 只支持 2.4GHz WiFi；校园网可能有 AP 隔离/网页认证，优先手机热点。
  - 本固件每轮重新拍摄，不在断网时积压照片，避免写坏 Flash。
  - 服务器默认限制单帧 2MB；QVGA JPEG 通常只有几十 KB。
"""

import gc
import os
import time

import network
from machine import Pin

import pins

try:
    import urequests as requests
except ImportError:
    import requests

# ==================== 用户配置区（只改这里） ====================
WIFI_SSID = "your-wifi"
WIFI_PASSWORD = "your-password"

# 云端不要带末尾斜杠；本地调试示例：http://192.168.1.50:5001
SERVER_BASE = "http://8.210.39.250"
CAMERA_ID = 0
CAMERA_TOKEN = "paste-upload-token-here"

UPLOAD_INTERVAL = 5          # 拍照+上传成功后的间隔（秒）
FAILURE_INTERVAL = 10        # 拍照/联网/上传失败后的重试间隔（秒）
WIFI_TIMEOUT = 20
HTTP_TIMEOUT = 12
JPEG_QUALIFY_MIN_BYTES = 1024
MAX_JPEG_BYTES = 2 * 1024 * 1024

# auto：先试官方同类固件的 snapshot(path)，再试 capture()/snapshot()
# snapshot：调用 cam.snapshot(CAPTURE_PATH)，拍照保存 JPG
# capture：调用 cam.capture() 或 cam.snapshot()，直接返回 JPEG bytes
CAPTURE_MODE = "auto"
CAPTURE_PATH = "/microfarm_latest.jpg"
# ==============================================================

STATUS_MSG = {
    1000: "IDLE 空闲",
    1001: "CONNECTING 正在连接",
    1002: "WRONG_PASSWORD 密码错误",
    1003: "NO_AP_FOUND 找不到热点（名称错误或 5GHz）",
    1004: "CONNECT_FAIL 连接失败",
}

lcd = None
cam = None
wlan = network.WLAN(network.STA_IF)
led = Pin(pins.WIFI_LED_PIN, Pin.OUT)


def init_lcd_and_camera():
    global lcd, cam
    # LCD 不是上传必需项；失败不影响主流程。
    try:
        Pin(pins.LCD_BL_PIN, Pin.OUT, value=1)
        from lcd import ST7789
        lcd = ST7789(portrait=1)
        lcd.fill((255, 255, 255))
        lcd.printStr("MicroFarm Upload", 10, 10, (0, 0, 0), size=2)
        print("[OK] LCD 初始化成功")
    except Exception as exc:
        print("[SKIP] LCD 不可用：", repr(exc))

    import sensor
    cam = sensor.OV2640()
    cam.reset()
    cam.set_framesize(sensor.QVGA)  # 320x240，优先保证上传稳定
    try:
        cam.set_quality(85)         # 部分固件没有该方法
    except Exception:
        pass
    print("[OK] OV2640 初始化成功：QVGA 320x240")
    print("[API] 可用方法：", [name for name in dir(cam) if not name.startswith("_")])


def show_status(line1, line2=""):
    print("[STATUS]", line1, line2)
    if lcd is None:
        return
    try:
        lcd.fill((255, 255, 255))
        lcd.printStr(line1[:24], 10, 30, (0, 0, 0), size=2)
        if line2:
            lcd.printStr(line2[:30], 10, 80, (0, 0, 0), size=1)
    except Exception:
        pass


def wifi_connect():
    if wlan.isconnected():
        return True
    try:
        wlan.active(False)
        time.sleep_ms(400)
        wlan.active(True)
        time.sleep_ms(400)
    except Exception:
        pass
    print("[WIFI] 正在连接", WIFI_SSID)
    show_status("WiFi connecting", WIFI_SSID)
    try:
        wlan.connect(WIFI_SSID, WIFI_PASSWORD)
    except Exception as exc:
        print("[WIFI] 发起连接失败：", repr(exc))
        return False
    started = time.time()
    while not wlan.isconnected():
        if time.time() - started > WIFI_TIMEOUT:
            code = wlan.status()
            print("[FAIL] WiFi 超时 status={} {}".format(
                code, STATUS_MSG.get(code, "未知状态")))
            show_status("WiFi failed", "status=%s" % code)
            return False
        led.value(not led.value())
        time.sleep_ms(300)
    led.value(1)
    ip = wlan.ifconfig()[0]
    print("[OK] WiFi 已连接 IP =", ip)
    show_status("WiFi OK", ip)
    return True


def read_file_bytes(path):
    """分块读取，避免依赖固件是否支持一次性 open().read()。"""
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
    """兼容 bytes / bytearray / memoryview，以及部分图像对象的 to_bytes()。"""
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


def capture_jpeg():
    """返回 JPEG bytes。

    优先使用已核实的 01Studio/普中同类接口 snapshot(filename)。
    不同厂家固件差异较大，因此保留直接返回 bytes 的兼容分支。
    """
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
            print("[CAPTURE] snapshot(path) 返回：", repr(result))
            data = read_file_bytes(CAPTURE_PATH)
            if data:
                return data
            # 少数实现忽略 path，直接返回图像数据。
            data = normalize_jpeg(result)
            if data:
                return data
        except TypeError as exc:
            print("[CAPTURE] snapshot(path) 参数不兼容：", exc)
        except Exception as exc:
            print("[CAPTURE] snapshot(path) 失败：", repr(exc))
            if mode == "snapshot":
                raise

    if mode in ("auto", "capture"):
        for method_name in ("capture", "snapshot"):
            method = getattr(cam, method_name, None)
            if not callable(method):
                continue
            try:
                print("[CAPTURE] 尝试 cam.%s() 直接返回图像" % method_name)
                data = normalize_jpeg(method())
                if data:
                    return data
            except TypeError as exc:
                print("[CAPTURE] %s() 需要参数：%s" % (method_name, exc))
            except Exception as exc:
                print("[CAPTURE] %s() 失败：%r" % (method_name, exc))

    raise RuntimeError(
        "无法取得 JPEG；请把上面的 [API] 方法清单和 [CAPTURE] 错误发给开发者，"
        "或尝试修改 CAPTURE_MODE")


def upload_frame(data):
    if not CAMERA_ID or CAMERA_ID <= 0:
        raise ValueError("CAMERA_ID 还没填写")
    if not CAMERA_TOKEN or CAMERA_TOKEN.startswith("paste-"):
        raise ValueError("CAMERA_TOKEN 还没填写")
    if len(data) > MAX_JPEG_BYTES:
        raise ValueError("帧太大：%d 字节" % len(data))
    if not data.startswith(b"\xff\xd8\xff"):
        raise ValueError("不是 JPEG（文件头不是 FFD8FF），请检查抓拍格式")

    url = "%s/api/device/cameras/%d/frame" % (SERVER_BASE.rstrip("/"), CAMERA_ID)
    headers = {
        "Content-Type": "image/jpeg",
        "Authorization": "Bearer " + CAMERA_TOKEN,
        "Content-Length": str(len(data)),
    }
    response = None
    try:
        try:
            response = requests.post(url, data=data, headers=headers, timeout=HTTP_TIMEOUT)
        except TypeError:
            response = requests.post(url, data=data, headers=headers)
        text = getattr(response, "text", "")
        status_code = getattr(response, "status_code", 0)
        if status_code != 200:
            raise RuntimeError("HTTP %s %s" % (status_code, str(text)[:180]))
        print("[UPLOAD] OK %d bytes %s" % (len(data), str(text)[:120]))
        return True
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:
                pass


def main():
    print("=" * 52)
    print("MicroFarm ESP32 JPEG direct upload")
    print("SERVER_BASE =", SERVER_BASE, " CAMERA_ID =", CAMERA_ID)
    print("=" * 52)
    init_lcd_and_camera()
    if cam is None:
        return

    failures = 0
    while True:
        started = time.time()
        try:
            if not wifi_connect():
                raise RuntimeError("WiFi 未连接")
            data = capture_jpeg()
            if len(data) < JPEG_QUALIFY_MIN_BYTES:
                raise RuntimeError("JPEG 只有 %d 字节，可能是空图/损坏帧" % len(data))
            upload_frame(data)
            failures = 0
            show_status("Upload OK", "%d bytes" % len(data))
            delay = UPLOAD_INTERVAL
        except Exception as exc:
            failures += 1
            print("[FAIL] 第 %d 次：%r" % (failures, exc))
            show_status("Upload failed", str(exc)[:30])
            if failures >= 3:
                # 让下一轮重新初始化网络，避免热点断开后一直卡在坏状态。
                try:
                    wlan.active(False)
                except Exception:
                    pass
            delay = FAILURE_INTERVAL

        gc.collect()
        elapsed = time.time() - started
        time.sleep(max(1, delay - elapsed))


if __name__ == "__main__":
    main()
