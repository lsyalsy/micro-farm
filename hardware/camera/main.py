# -*- coding: utf-8 -*-
"""
普中科技 ESP32-S3-WROOM-1 (N16R8) 摄像头网页图传 —— 修正版
=========================================================
实验：摄像头网页图传
硬件：TFTLCD 液晶模块 + OV2640 摄像头 + ESP32-S3-WROOM-1 N16R8

接入微农云智平台：
  1. 烧录支持 sensor/lcd 的摄像头固件，把本文件保存为设备上的 main.py；
  2. 上电后 LCD/串口会显示 IP，例如 192.168.43.10；
  3. 实时流地址：http://<IP>:81/stream（MJPEG，81 端口）
     单帧抓拍：http://<IP>/capture（80 端口）
  4. 在平台“视频监控”里只填摄像头 IP（如 192.168.43.10）即可，
     平台会自动补全为 http://<IP>:81/stream，并走 80 端口 /capture 抓拍；
     所属微农园为 SMU微农园（在管理端切换微农园后配置）。

接线（与普中原版一致，不要改动；引脚统一见 hardware/pins.py 与 docs/hardware-pinmap.md）：
    GND  -- GND
    VCC  -- 3V3
    SCL  -- GPIO21 (pins.LCD_SCL_PIN)
    SDI  -- GPIO47 (pins.LCD_SDI_PIN)
    RST  -- EN     (pins.LCD_RST_PIN)
    RS   -- GPIO41 (pins.LCD_RS_PIN)
    BL   -- GPIO14 (pins.LCD_BL_PIN)
    SDO  -- GPIO48 (pins.LCD_SDO_PIN)
    CS   -- GPIO42 (pins.LCD_CS_PIN)
    TP_CS-- GPIO46 (pins.LCD_TP_CS_PIN)
    TP_PEN- GPIO2  (pins.LCD_TP_PEN_PIN)

与普中原版相比改了 4 处：
  1) WiFi 账号密码改为由用户填写，并在连接前清理残留连接状态
  2) WiFi 连接失败时打印 status 状态码含义，而不是只丢一句 Timeout
  3) LCD / 摄像头分别用 try 包裹，失败时能看出到底是哪一段崩的
  4) WIFI_Connect() 补上 return False（原版失败时是隐式返回 None）

运行：Thonny 中点"运行"，或把本文件保存为设备上的 main.py 后重新上电。
退出图传：Thonny 中按 Ctrl-C（cam.stream() 是阻塞的，不会自己返回）。
"""

import time
import network
from machine import Pin

import pins

# ==================== 用户配置区（只改这里） ====================
SSID = "your-wifi"        # 你的 2.4G WiFi 名称（ESP32 不支持 5G 频段）
PASSWORD = "your-password"  # 你的 WiFi 密码，务必填上
WIFI_TIMEOUT = 20         # 连接超时（秒）
# ==============================================================

# 常用颜色
RED = (255, 0, 0)
GREEN = (0, 255, 0)
BLACK = (0, 0, 0)
WHITE = (255, 255, 255)

# MicroPython ESP32 的 WLAN.status() 状态码含义
STATUS_MSG = {
    1000: "IDLE 空闲",
    1001: "CONNECTING 正在连接",
    1002: "WRONG_PASSWORD 密码错误",
    1003: "NO_AP_FOUND 找不到该热点（SSID 拼错或不是 2.4G）",
    1004: "CONNECT_FAIL 连接失败（信号太弱或被路由器拒绝）",
}


# ------------------------------------------------------------------
# 第 1 步：LCD 背光（原版放在最前面，这里保持，用来尽早点亮屏幕）
# ------------------------------------------------------------------
lcd_bk = Pin(pins.LCD_BL_PIN, Pin.OUT, value=1)  # pins.LCD_BL_PIN 输出高电平 → 背光点亮
print("[OK] 背光 GPIO{} = 1".format(pins.LCD_BL_PIN))


# ------------------------------------------------------------------
# 第 2 步：LCD 初始化
# 说明：lcd 是固件内置(frozen)模块，引脚已编译进固件，代码里无法改
# ------------------------------------------------------------------
lcd = None
try:
    from lcd import ST7789
    lcd = ST7789(portrait=1)            # portrait=1 → 竖屏
    lcd.fill(WHITE)                     # 白底
    print("[OK] ST7789 初始化成功")
except Exception as e:
    print("[FAIL] LCD 初始化失败：", repr(e))


# ------------------------------------------------------------------
# 第 3 步：摄像头初始化
# 说明：sensor 同样是 frozen 模块；OV2640 的帧缓冲需要放在 PSRAM
# ------------------------------------------------------------------
cam = None
try:
    import sensor
    cam = sensor.OV2640()               # 约 3~5 秒
    cam.reset()
    cam.set_framesize(sensor.QVGA)      # 320 x 240
    print("[OK] OV2640 初始化成功（QVGA 320x240）")
except Exception as e:
    cam = None
    print("[FAIL] OV2640 初始化失败：", repr(e))
    print("       排查 1：24P FPC 排线是否插到底、金手指朝向是否正确（插反必失败）")
    print("       排查 2：摄像头模块必须是 OV2640，OV7670/OV5640 与本固件不兼容")
    print("       排查 3：排线正常仍失败 → 固件的 cam 引脚表/PSRAM 配置与本板不符，需重刷固件")


# ------------------------------------------------------------------
# 第 4 步：WiFi 连接
# ------------------------------------------------------------------
def wifi_connect():
    wlan = network.WLAN(network.STA_IF)

    # 关键：先关再开，清掉上一次残留的 CONNECTING 状态
    wlan.active(False)
    time.sleep_ms(500)
    wlan.active(True)
    time.sleep_ms(500)

    if wlan.isconnected():
        wlan.disconnect()
        time.sleep_ms(300)

    print("[WIFI] 正在连接 %s ..." % SSID)
    wlan.connect(SSID, PASSWORD)

    led = Pin(pins.WIFI_LED_PIN, Pin.OUT)  # 板载 WiFi 指示灯（pins.WIFI_LED_PIN）
    t0 = time.time()
    while not wlan.isconnected():
        if time.time() - t0 > WIFI_TIMEOUT:
            code = wlan.status()
            print("[FAIL] 连接超时，status=%d（%s）" %
                  (code, STATUS_MSG.get(code, "未知状态")))
            led.value(0)
            return None                 # 原版这里漏了 return False，导致后面判空失效
        led.value(1)
        time.sleep_ms(250)
        led.value(0)
        time.sleep_ms(250)

    led.value(1)
    ip, mask, gw, dns = wlan.ifconfig()
    print("[OK] WiFi 已连接  IP=%s  掩码=%s  网关=%s" % (ip, mask, gw))

    # 把 IP 显示到 LCD 上，方便手机/电脑访问
    if lcd is not None:
        lcd.printStr('Network:', 10, 10, RED, size=2)
        lcd.printStr('IP: ' + ip, 10, 50, BLACK, size=1)
        lcd.printStr('Sub: ' + mask, 10, 90, BLACK, size=1)
        lcd.printStr('GW: ' + gw, 10, 130, BLACK, size=1)

    return wlan


# ------------------------------------------------------------------
# 第 5 步：程序入口
# ------------------------------------------------------------------
if __name__ == "__main__":
    print("=" * 46)
    print("普中 ESP32-S3 摄像头网页图传 —— 自检启动")
    print("=" * 46)

    wlan = wifi_connect()

    if wlan is None:
        print("[END] WiFi 未连上，图传无法启动。")
        print("      → 请把文件顶部 SSID / PASSWORD 改成你自己的路由器账号。")
    elif cam is None:
        print("[END] 摄像头未就绪，图传无法启动。")
        print("      → 按上面 排查 1/2/3 逐项确认。")
    else:
        ip = wlan.ifconfig()[0]
        print("[RUN] 服务已启动，浏览器访问： http://%s:81/stream" % ip)
        cam.stream()                    # 阻塞运行，Ctrl-C 退出




####################################################
# '''
# 深圳市普中科技有限公司（PRECHIN 普中）
# 在线视频：https://space.bilibili.com/2146492485/video
# 技术支持：www.prechin.net
# PRECHIN
#  普中
# 
# 实验名称：摄像头网页图传
# 
# 接线说明：TFTLCD液晶模块-->ESP32 IO
#         (GND)-->(GND)
#         (VCC)-->(3V3)
#         (SCL)-->(21)
#         (SDI)-->(47)
#         (RST)-->(EN)
#         (RS)-->(41)
#         (BL)-->(14)
#         (SDO)-->(48)
#         (CS)-->(42)
#         (TP_CS)-->(46)
#         (TP_PEN)-->(2)
#          
# 实验现象：程序下载成功后，LCD上显示IP地址，可在电脑或手机端浏览器输入该IP地址即可显示摄像头画面
#          
# 注意事项：
# 
# '''
# 
# #导入Pin模块
# from machine import Pin
# import network,sensor,time
# from lcd import ST7789
# 
# 
# #定义LCD背光控制引脚对象，并输出高电平点亮
# lcd_bk=Pin(14, Pin.OUT, value=1) 
# #定义颜色
# RED = (255,0,0)
# GREEN = (0,255,0)
# BLUE = (0,0,255)
# BLACK = (0,0,0)
# WHITE = (255,255,255)
# #创建LCD对象，默认设置为竖屏显示
# lcd=ST7789(portrait=1) 
# lcd.fill(WHITE) #填充
# 
# #摄像头初始化，约3~5秒
# cam = sensor.OV2640()
# cam.reset()
# cam.set_framesize(sensor.QVGA) #320*240分辨率
# 
# WIFI_LED=Pin(3, Pin.OUT) #初始化WIFI指示灯
# 
# #路由器WIFI账号和密码
# ssid="your-wifi"
# password="your-password"
# #WIFI连接函数
# def WIFI_Connect():
#     wlan = network.WLAN(network.STA_IF) #STA模式
#     wlan.active(True)                   #激活接口
#     start_time=time.time()              #记录时间做超时判断
# 
#     if not wlan.isconnected():
#         print('connecting to network...')
#         wlan.connect(ssid, password) #输入WIFI账号密码
# 
#         while not wlan.isconnected():
# 
#             #LED闪烁提示
#             WIFI_LED.value(1)
#             time.sleep_ms(300)
#             WIFI_LED.value(0)
#             time.sleep_ms(300)
# 
#             #超时判断,15秒没连接成功判定为超时
#             if time.time()-start_time > 15 :
#                 print('WIFI Connected Timeout!')
#                 break
# 
#     if wlan.isconnected():
#         #LED点亮
#         WIFI_LED.value(1)
# 
#         #串口打印信息
#         print('network information:', wlan.ifconfig())
#         
#         #LCD显示IP信息
#         lcd.printStr('Network:', 10, 10, RED, size=2)
#         lcd.printStr('IP: ' + wlan.ifconfig()[0], 10, 50, BLACK, size=1)
#         lcd.printStr('Subnet: ' + wlan.ifconfig()[1], 10, 90, BLACK, size=1)
#         lcd.printStr('Gateway: ' + wlan.ifconfig()[2], 10, 130, BLACK, size=1)
#         
#         return True #连接成功
# 
# #程序入口
# if __name__=="__main__":
#     if WIFI_Connect(): #连接成功
#         cam.stream() #进入图传
