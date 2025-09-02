# -*- coding: utf-8 -*-
"""
fsr_reader.py
GT-FSR-1 串口读取线程：
- 自动帧同步：帧头 0x40 0x5C + 3 字节数据 + 1 字节校验
- 校验通过才输出原始整数值（24bit无符号）
- 批量解析，减少GUI/LSL线程压力
- 串口异常时自动重连
"""

import time
import serial
import serial.tools.list_ports
from collections import deque
import threading

HEADER = b"\x40\x5C"
BYTES_PER_FRAME = 6
BAUD = 115200

def prefer_ch340_port():
    """
    优先选择 CH340/CH341 串口；否则选第一个可见串口。
    """
    ports = list(serial.tools.list_ports.comports())
    if not ports:
        raise RuntimeError("未发现串口设备，请检查 CH340 驱动与连接。")
    for p in ports:
        desc = f"{p.description} {p.manufacturer or ''}".upper()
        if "CH340" in desc or "CH341" in desc:
            return p.device
    return ports[0].device

class FSRReader(threading.Thread):
    """
    后台读取线程：
    - self.get_batch() 线程安全地取出最新一批解析好的原始值（int列表）
    - ok/bad 统计帧校验情况
    """
    def __init__(self, port: str, baud: int = BAUD, timeout: float = 0.01):
        super().__init__(daemon=True)
        self.port_name = port
        self.baud = baud
        self.timeout = timeout
        self.running = threading.Event(); self.running.set()
        self.ser = None
        self.buf = bytearray()
        self._values = deque(maxlen=8192)
        self._lock = threading.Lock()
        self.ok = 0
        self.bad = 0

    def open_port(self):
        """
        循环尝试打开串口，直到成功（或线程被停止）
        """
        while self.running.is_set():
            try:
                self.ser = serial.Serial(
                    self.port_name, self.baud,
                    bytesize=serial.EIGHTBITS, parity=serial.PARITY_NONE,
                    stopbits=serial.STOPBITS_ONE,
                    timeout=self.timeout, write_timeout=0.2
                )
                self.ser.reset_input_buffer()
                print(f"[FSR] 串口已连接: {self.port_name} @ {self.baud}")
                return
            except Exception as e:
                print(f"[FSR] 打开串口失败: {e}，2s 后重试...")
                time.sleep(2)

    def close_port(self):
        if self.ser:
            try: self.ser.close()
            except: pass
            self.ser = None
            print("[FSR] 串口已关闭")

    def stop(self):
        self.running.clear()
        self.close_port()

    @staticmethod
    def _checksum_ok(frame: bytes) -> bool:
        """
        校验：前5字节求和 & 0xFF == 第6字节
        """
        return (sum(frame[:5]) & 0xFF) == frame[5]

    @staticmethod
    def _parse_value(frame: bytes) -> int:
        """
        解析 3 字节为 24 bit 无符号整数
        """
        return (frame[2] << 16) | (frame[3] << 8) | frame[4]

    def _parse_buffer(self):
        """
        在 self.buf 中批量解析帧；一次性吞掉尽可能多的完整帧。
        返回解析出的原始值列表（int）。
        """
        out = []
        i = 0
        n = len(self.buf)
        while True:
            idx = self.buf.find(HEADER, i)
            if idx < 0:
                # 保留最后最多 5 字节（可能是半帧）
                keep = self.buf[max(0, n - 5):]
                self.buf[:] = keep
                break
            if n - idx < BYTES_PER_FRAME:
                if idx > 0:
                    self.buf[:] = self.buf[idx:]
                break

            frame = self.buf[idx:idx+BYTES_PER_FRAME]
            del self.buf[:idx+BYTES_PER_FRAME]
            n = len(self.buf); i = 0

            if self._checksum_ok(frame):
                out.append(self._parse_value(frame)); self.ok += 1
            else:
                self.bad += 1
        return out

    def run(self):
        self.open_port()
        while self.running.is_set():
            try:
                to_read = self.ser.in_waiting or 1
                chunk = self.ser.read(to_read)
                if chunk:
                    self.buf.extend(chunk)
                    parsed = self._parse_buffer()
                    if parsed:
                        with self._lock:
                            self._values.extend(parsed)
            except Exception as e:
                print(f"[FSR] 串口异常: {e}，重连中...")
                self.close_port()
                time.sleep(0.5)
                self.open_port()

    def get_batch(self):
        """
        线程安全：取出累积的一批数据（然后清空）。
        """
        with self._lock:
            if not self._values:
                return []
            batch = list(self._values)
            self._values.clear()
            return batch
