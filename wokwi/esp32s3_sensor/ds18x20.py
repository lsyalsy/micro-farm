# -*- coding: utf-8 -*-
"""DS18B20 温度传感器驱动（基于 onewire.OneWire，MicroPython / Wokwi 共用）。"""
import time


class DS18X20:
    def __init__(self, onewire):
        self.ow = onewire
        self.devices = []

    def scan(self):
        devices = []
        if not self.ow.reset():
            self.devices = []
            return devices
        self.ow.writebyte(0x33)
        while True:
            rom = [self.ow.readbyte() for _ in range(8)]
            if not any(rom):
                break
            if self.ow.crc8(rom) == 0 and rom[0] in (0x10, 0x28, 0x22):
                devices.append(bytes(rom[:7]))
            if not self.ow.reset():
                break
        self.devices = devices
        return devices

    def convert_temp(self):
        if not self.ow.reset():
            return False
        self.ow.writebyte(0xCC)
        self.ow.writebyte(0x44)
        return True

    def read_temp(self, rom=None):
        if not self.ow.reset():
            return None
        if rom is None:
            self.ow.writebyte(0xCC)
        else:
            self.ow.writebyte(0x55)
            for b in rom:
                self.ow.writebyte(b)
        self.ow.writebyte(0xBE)
        data = [self.ow.readbyte() for _ in range(9)]
        if self.ow.crc8(data[:8]) != data[8]:
            return None
        raw = data[0] | (data[1] << 8)
        if raw & 0x8000:
            raw -= 0x10000
        return round(raw / 16.0, 2)
