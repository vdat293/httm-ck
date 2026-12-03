"""Shared newline-delimited serial transport for the API and test console."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable

import serial


class SerialTransport:
    def __init__(
        self,
        on_line: Callable[[serial.Serial, str], None],
        on_loss: Callable[[Exception], None],
    ) -> None:
        self.on_line = on_line
        self.on_loss = on_loss
        self.handle: serial.Serial | None = None
        self._lock = threading.Lock()

    def open(self, port: str, baudrate: int, timeout: float) -> None:
        with self._lock:
            if self.handle is not None:
                raise RuntimeError("Cổng serial đã mở.")
            # Windows opens COM ports exclusively. Request the OS lock on POSIX too.
            handle = serial.Serial(baudrate=baudrate, timeout=timeout, write_timeout=0.5,
                                   exclusive=True if os.name == "posix" else None)
            handle.port = port
            handle.dtr = False
            handle.rts = False
            handle.open()
            self.handle = handle
            threading.Thread(target=self._read, args=(handle,), name="esp32-uart", daemon=True).start()

    def _close_locked(self) -> None:
        handle, self.handle = self.handle, None
        if handle is not None:
            try:
                handle.close()
            except (OSError, serial.SerialException):
                pass

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def write(self, command: str) -> None:
        if not command or "\r" in command or "\n" in command:
            raise ValueError("UART chỉ nhận một dòng lệnh.")
        payload = (command + "\n").encode("utf-8")
        with self._lock:
            handle = self.handle
            if handle is None:
                raise RuntimeError("ESP32 chưa kết nối.")
            try:
                if handle.write(payload) != len(payload):
                    raise serial.SerialTimeoutException("Không ghi hết lệnh UART.")
            except (OSError, serial.SerialException) as exc:
                self._close_locked()
                error = exc
            else:
                return
        self.on_loss(error)
        raise RuntimeError(f"Lỗi ghi UART: {error}") from error

    def _read(self, handle: serial.Serial) -> None:
        buffer = bytearray()
        overflow = False
        while self.handle is handle:
            try:
                part = handle.read_until(size=2048)
            except (OSError, serial.SerialException) as exc:
                with self._lock:
                    if self.handle is not handle:
                        return
                    self._close_locked()
                self.on_loss(exc)
                return
            if len(buffer) + len(part) > 2048:
                overflow = True
            if not overflow:
                buffer.extend(part)
            if not part.endswith(b"\n"):
                continue
            if not overflow:
                line = buffer.decode("utf-8", errors="replace").strip()
                if line and self.handle is handle:
                    self.on_line(handle, line)
            buffer.clear()
            overflow = False
