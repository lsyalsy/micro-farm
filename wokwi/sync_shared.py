# -*- coding: utf-8 -*-
"""把 hardware/ 下的共享模块同步到 Wokwi 工程目录。

用法：python3 wokwi/sync_shared.py
测试 app/tests/test_hardware_pins.py 会校验副本与源文件逐字节一致。
"""
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
HW = ROOT / "hardware"
WOKWI = ROOT / "wokwi" / "esp32s3_sensor"
FILES = ("pins.py", "farm_core.py", "onewire.py", "ds18x20.py")


def main():
    WOKWI.mkdir(parents=True, exist_ok=True)
    for name in FILES:
        shutil.copyfile(HW / name, WOKWI / name)
        print(f"synced {name}")


if __name__ == "__main__":
    main()
