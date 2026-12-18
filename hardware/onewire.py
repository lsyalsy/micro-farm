# -*- coding: utf-8 -*-
"""MicroPython 1-Wire 位操作驱动（DS18B20 使用，Wokwi/真实固件共用）。"""
import time


class OneWireError(Exception):
    pass


class OneWire:
    def __init__(self, pin):
        self.pin = pin

    def reset(self):
        pin = self.pin
        pin.init(pin.OPEN_DRAIN)
        pin.value(0)
        time.sleep_us(480)
        pin.init(pin.IN)
        time.sleep_us(70)
        presence = not pin.value()
        time.sleep_us(410)
        return presence

    def readbit(self):
        pin = self.pin
        pin.init(pin.OPEN_DRAIN)
        pin.value(0)
        time.sleep_us(3)
        pin.init(pin.IN)
        time.sleep_us(10)
        bit = 1 if pin.value() else 0
        time.sleep_us(53)
        return bit

    def readbyte(self):
        value = 0
        for i in range(8):
            value |= self.readbit() << i
        return value

    def writebit(self, bit):
        pin = self.pin
        pin.init(pin.OPEN_DRAIN)
        if bit:
            pin.value(0)
            time.sleep_us(10)
            pin.value(1)
            time.sleep_us(55)
        else:
            pin.value(0)
            time.sleep_us(65)
            pin.value(1)
            time.sleep_us(5)

    def writebyte(self, value):
        for i in range(8):
            self.writebit((value >> i) & 1)

    def crc8(self, data):
        crc = 0
        for byte in data:
            crc ^= byte
            for _ in range(8):
                if crc & 1:
                    crc = (crc >> 1) ^ 0x8C
                else:
                    crc >>= 1
        return crc & 0xFF
