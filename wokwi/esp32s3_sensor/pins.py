# -*- coding: utf-8 -*-
"""微农云智 ESP32-S3 引脚单一来源（MicroPython / CPython 通用）。

所有固件（hardware/sensor/main.py、hardware/camera/*.py）与 Wokwi 工程
（wokwi/esp32s3_sensor）都从本文件导入引脚，禁止在业务代码中再硬编码 GPIO。

硬件基线：普中 ESP32-S3 AI 机器视觉大板（ESP32-S3-WROOM-1 N16R8，8MB Octal PSRAM）。
- 已用：DHT 温湿度 GPIO4、光敏 ADC GPIO5、可选土壤湿度 ADC GPIO6、可选 DS18B20 GPIO7、
        WS2812 RGB GPIO16、继电器 GPIO8（控制端外部 10k 上拉到 3V3，低电平吸合）、
        ST7789/OV2640 摄像头回退（GPIO14/21/41/42/46/47/48/2 + EN）。
- strapping 脚：GPIO0/3/45/46。新设计禁止再占用（继电器已从 GPIO45 迁到 GPIO8）；
        本板 GPIO46（触摸 CS）、GPIO3（原厂 WiFi 灯）属于既有板载走线，作为显式例外保留并在文档中标注。
- 禁止占用：GPIO19/20（USB Serial/JTAG）、GPIO26~32（SPI Flash）、GPIO33~37（Octal PSRAM）、
        GPIO43/44（UART0 调试串口）、GPIO39/40（JTAG；GPIO41/42 已由 ST7789 占用时 JTAG 禁用）。
- 模拟量只能使用 ADC1（GPIO1~10）；GPIO11~20 属 ADC2，Wi-Fi 开启时避免作为 ADC。
"""

BOARD_NAME = "Prechin ESP32-S3 AI Vision Board (N16R8)"
CHIP = "ESP32-S3-WROOM-1 N16R8"

# ---- 传感器与执行器（单板综合节点 sensor/main.py）----
DHT_MODEL = "DHT22"            # 支持 DHT11 / DHT22，同一 DATA 脚
DHT_PIN = 4                    # DHT DATA（模块通常自带 10k 上拉；裸传感器需 4.7k~10k）
LIGHT_ADC_PIN = 5              # 光敏 AO，ADC1_CH4，Wi-Fi 下可用
SOIL_MOISTURE_ADC_PIN = 6      # 土壤湿度 AO（预留，ADC1_CH5，Wi-Fi 下可用）
DS18B20_PIN = 7                # DS18B20 DQ（预留，单总线，需 4.7k 上拉到 3V3）
RGB_PIN = 16                   # 板载 WS2812 DIN（数字输出，非 ADC2 模拟）
RELAY_PIN = 8                  # 继电器 REL（非 strapping；外部 10k 上拉到 3V3，复位高阻时保持释放）
RELAY_ACTIVE_LOW = True
RELAY_INPUT_PULLUP_OHM = 10000  # 控制端 REL/IN 到 3V3 的外部上拉电阻
RELAY_RESET_LEVEL = 1          # GPIO8 复位/上电为高阻，经外部 10k 上拉后的默认电平=高（释放）

# ---- 独立摄像头 / ST7789 回退（camera/main.py、camera/upload_main.py）----
WIFI_LED_PIN = 3               # 原厂摄像头例程板载 WiFi 灯（strapping 例外，仅回退固件使用）
LCD_BL_PIN = 14                # ST7789 背光 BL
LCD_SCL_PIN = 21               # ST7789 SPI SCL
LCD_SDI_PIN = 47               # ST7789 SPI MOSI/SDI
LCD_SDO_PIN = 48               # ST7789 SPI MISO/SDO
LCD_RS_PIN = 41                # ST7789 RS/DC（与 JTAG MTDI 复用，LCD 使用时关闭 JTAG）
LCD_CS_PIN = 42                # ST7789 CS（与 JTAG MTMS 复用，LCD 使用时关闭 JTAG）
LCD_TP_CS_PIN = 46             # ST7789 触摸 TP_CS（strapping 例外，未在代码中驱动）
LCD_TP_PEN_PIN = 2             # ST7789 触摸 TP_PEN
LCD_RST_PIN = "EN"             # ST7789 RST 接 EN
OV2640_FPC = True              # 板载 OV2640 FPC 排线，固件 sensor 模块内部固定引脚

# ---- 引脚占用总表（docs/hardware-pinmap.md 与测试的唯一数据源）----
# status: used=代表板当前在用 / reserved=已分配预留 / legacy_strapping=既有板载 strapping 例外
PIN_ASSIGNMENTS = [
    {"id": "dht", "pin": DHT_PIN, "function": "DHT11/DHT22 温湿度 DATA",
     "peripheral": "DHT", "direction": "双向单总线", "level": "3.3V", "status": "used",
     "note": "模块自带 10k 上拉；裸传感器需 4.7k~10k 上拉"},
    {"id": "light", "pin": LIGHT_ADC_PIN, "function": "光敏模拟量 AO（光照）",
     "peripheral": "ADC1_CH4", "direction": "输入", "level": "0~3.3V", "status": "used",
     "note": "ADC1，Wi-Fi 开启时可用；换算 LIGHT_MAX_LUX"},
    {"id": "soil_moisture", "pin": SOIL_MOISTURE_ADC_PIN, "function": "土壤湿度模拟量 AO",
     "peripheral": "ADC1_CH5", "direction": "输入", "level": "0~3.3V", "status": "reserved",
     "note": "预留；未接探头时用 DHT 值替代展示 S-32，Wokwi 用 10k 电位器等价"},
    {"id": "ds18b20", "pin": DS18B20_PIN, "function": "DS18B20 单总线 DQ",
     "peripheral": "1-Wire", "direction": "双向", "level": "3.3V", "status": "reserved",
     "note": "预留；DQ 需 4.7k 上拉到 3.3V；未接时 S-31 用 DHT 温度替代"},
    {"id": "rgb", "pin": RGB_PIN, "function": "板载 WS2812 RGB DIN",
     "peripheral": "RMT/NeoPixel", "direction": "输出", "level": "3.3V 数据", "status": "used",
     "note": "WiFi 状态指示；数字脚，不作 ADC 使用"},
    {"id": "relay", "pin": RELAY_PIN, "function": "继电器/水泵控制 REL",
     "peripheral": "GPIO 输出", "direction": "输出", "level": "3.3V 逻辑", "status": "used",
     "note": "低电平吸合；控制端 REL/IN 外部 10k 上拉到 3V3，GPIO8 复位/上电高阻时由 10k 上拉保持高电平=释放；已从 strapping GPIO45 迁移，低电平吸合逻辑不变"},
    {"id": "lcd_bl", "pin": LCD_BL_PIN, "function": "ST7789 背光 BL",
     "peripheral": "GPIO 输出", "direction": "输出", "level": "3.3V", "status": "used",
     "note": "仅独立摄像头回退固件使用"},
    {"id": "lcd_scl", "pin": LCD_SCL_PIN, "function": "ST7789 SPI SCL",
     "peripheral": "SPI", "direction": "输出", "level": "3.3V", "status": "used",
     "note": "仅独立摄像头回退固件使用"},
    {"id": "lcd_rs", "pin": LCD_RS_PIN, "function": "ST7789 RS/DC",
     "peripheral": "GPIO 输出", "direction": "输出", "level": "3.3V", "status": "used",
     "note": "与 JTAG MTDI 复用；使用 LCD 时板载 JTAG 不可用"},
    {"id": "lcd_cs", "pin": LCD_CS_PIN, "function": "ST7789 CS",
     "peripheral": "GPIO 输出", "direction": "输出", "level": "3.3V", "status": "used",
     "note": "与 JTAG MTMS 复用；使用 LCD 时板载 JTAG 不可用"},
    {"id": "lcd_tp_cs", "pin": LCD_TP_CS_PIN, "function": "ST7789 触摸 TP_CS",
     "peripheral": "GPIO 输入", "direction": "输入", "level": "3.3V", "status": "legacy_strapping",
     "note": "既有板载走线 strapping 例外；当前代码未驱动触摸"},
    {"id": "lcd_tp_pen", "pin": LCD_TP_PEN_PIN, "function": "ST7789 触摸 TP_PEN",
     "peripheral": "GPIO 输入", "direction": "输入", "level": "3.3V", "status": "used",
     "note": "仅独立摄像头回退固件使用；当前代码未驱动触摸"},
    {"id": "lcd_sdi", "pin": LCD_SDI_PIN, "function": "ST7789 SPI MOSI/SDI",
     "peripheral": "SPI", "direction": "输出", "level": "3.3V", "status": "used",
     "note": "仅独立摄像头回退固件使用"},
    {"id": "lcd_sdo", "pin": LCD_SDO_PIN, "function": "ST7789 SPI MISO/SDO",
     "peripheral": "SPI", "direction": "输入", "level": "3.3V", "status": "used",
     "note": "仅独立摄像头回退固件使用"},
    {"id": "wifi_led", "pin": WIFI_LED_PIN, "function": "板载 WiFi 指示灯",
     "peripheral": "GPIO 输出", "direction": "输出", "level": "3.3V", "status": "legacy_strapping",
     "note": "原厂摄像头回退例程既有走线；strapping 脚；单板综合固件改用 WS2812"},
]

# strapping 脚：新分配一律避开；既有板载走线在 LEGACY_STRAPPING_EXCEPTIONS 显式登记
# ESP32-S3 复位默认：GPIO0 弱上拉(1)、GPIO3 浮空、GPIO45 弱下拉(0)、GPIO46 弱下拉(0)
# GPIO45 同时选择 VDD_SPI 电压，N16R8（3.3V Flash）复位时必须保持低，禁止外部上拉；
# 原继电器已迁出 GPIO45 到空闲 GPIO8（非 strapping，复位高阻+外部 10k 上拉保持释放）
STRAPPING_PINS = (0, 3, 45, 46)
LEGACY_STRAPPING_EXCEPTIONS = {
    46: "ST7789 触摸 TP_CS（回退固件未驱动）",
    3: "原厂摄像头回退例程 WiFi 指示灯",
}
FORBIDDEN_PINS = {
    19: "USB Serial/JTAG D-",
    20: "USB Serial/JTAG D+",
    26: "SPI Flash", 27: "SPI Flash", 28: "SPI Flash", 29: "SPI Flash",
    30: "SPI Flash", 31: "SPI Flash", 32: "SPI Flash",
    33: "Octal PSRAM", 34: "Octal PSRAM", 35: "Octal PSRAM",
    36: "Octal PSRAM", 37: "Octal PSRAM",
    43: "UART0 TX 调试串口", 44: "UART0 RX 调试串口",
    39: "JTAG MTCK（保留调试）", 40: "JTAG MTDO（保留调试）",
}
ADC2_PINS = tuple(range(11, 21))  # Wi-Fi 开启时避免作为 ADC 使用


def analog_pins():
    """返回当前所有模拟输入引脚（必须落在 ADC1：GPIO1~10）。"""
    return [p for p in (LIGHT_ADC_PIN, SOIL_MOISTURE_ADC_PIN) if p is not None]


def used_pins():
    """返回固件实际占用的数字/模拟引脚集合（含 legacy 例外）。"""
    return [item["pin"] for item in PIN_ASSIGNMENTS]


def declared_pin_constants():
    """返回模块顶层全部整数 GPIO 常量，用于与 PIN_ASSIGNMENTS 交叉校验。"""
    return {name: value for name, value in globals().items()
            if name.endswith("_PIN") and isinstance(value, int)}


def validate_pinmap():
    """校验无重复、未占禁止脚、模拟量未落入 ADC2、strapping 均有显式例外。"""
    errors = []
    seen = {}
    for item in PIN_ASSIGNMENTS:
        pin = item["pin"]
        if pin in seen:
            errors.append("引脚重复：GPIO%s 同时被 %s 与 %s 使用" % (pin, seen[pin], item["id"]))
        seen[pin] = item["id"]
        if pin in FORBIDDEN_PINS:
            errors.append("占用了禁止引脚 GPIO%s：%s（%s）" % (pin, FORBIDDEN_PINS[pin], item["id"]))
        if pin in STRAPPING_PINS and pin not in LEGACY_STRAPPING_EXCEPTIONS:
            errors.append("占用了 strapping 引脚 GPIO%s 且未登记例外（%s）" % (pin, item["id"]))
        if pin in ADC2_PINS and item["peripheral"].startswith("ADC"):
            errors.append("模拟量使用了 ADC2 引脚 GPIO%s（%s）" % (pin, item["id"]))
    assignment_pins = set(seen)
    for name, pin in declared_pin_constants().items():
        if pin not in assignment_pins:
            errors.append("引脚常量 %s=GPIO%s 未登记到 PIN_ASSIGNMENTS" % (name, pin))
    for pin in analog_pins():
        if pin not in range(1, 11):
            errors.append("模拟量 GPIO%s 不在 ADC1（GPIO1~10）范围内" % pin)
    # 继电器控制脚安全校验：禁止 strapping/禁止脚，且上电默认电平必须为释放电平
    if RELAY_PIN in STRAPPING_PINS:
        errors.append("继电器控制脚 GPIO%s 不得使用 strapping 引脚" % RELAY_PIN)
    if RELAY_PIN in FORBIDDEN_PINS:
        errors.append("继电器控制脚 GPIO%s 属于禁止引脚：%s" % (RELAY_PIN, FORBIDDEN_PINS[RELAY_PIN]))
    if RELAY_INPUT_PULLUP_OHM <= 0:
        errors.append("继电器控制脚必须配置外部上拉电阻（当前 %sΩ）" % RELAY_INPUT_PULLUP_OHM)
    release_level = 1 if RELAY_ACTIVE_LOW else 0
    if RELAY_RESET_LEVEL != release_level:
        errors.append("继电器控制脚上电默认电平 %s 不是释放电平 %s" %
                      (RELAY_RESET_LEVEL, release_level))
    return errors
