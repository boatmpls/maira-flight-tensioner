"""USB Serial driver for the MAIRA G-Tensioner Arduino Nano (SBT.ino protocol).

Protocol reference (from SBT.ino):
  - 115200 baud, 8N1, LF/CRLF line-delimited ASCII
  - Handshake: "WHAT ARE YOU?" -> "MAIRA SBT"
  - SLxxxxRyyyy : Set left/right target positions in tenths of a degree (0000-1800)
  - NLxxxxRyyyy : Set neutral positions (EEPROM persisted)
  - ALxxxxRyyyy : Set minimum limits (EEPROM persisted)
  - BLxxxxRyyyy : Set maximum limits (EEPROM persisted)
  - MLxxxxRyyyy : Set max speed in tenths-of-a-degree/sec (0050-5000, EEPROM persisted)
  - ILxxxxRyyyy : Set inverted arms flag (0000 or 0001, EEPROM persisted)
  - ELXXxxRYYyy : Per-arm sine vibration overlay (XX=freq 00-50 Hz, xx=amp 00-60 deg)
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import List, Optional, Tuple

from .models import HardwareConfig

try:
    import serial
    from serial.tools import list_ports
except ImportError:  # pragma: no cover
    serial = None
    list_ports = None

logger = logging.getLogger(__name__)

BAUD_RATE = 115200
HANDSHAKE_QUERY = "WHAT ARE YOU?"
HANDSHAKE_RESPONSE = "MAIRA SBT"
USB_BRIDGE_TOKENS = ("CH340", "CH341", "FTDI", "CP210", "ARDUINO", "USB-SERIAL", "USB SERIAL", "VID_1A86", "VID_0403", "VID_2341")


def clamp_int(value: int, low: int, high: int) -> int:
    return max(low, min(high, int(value)))


def deg_to_tenths(deg: float) -> int:
    return clamp_int(round(deg * 10.0), 0, 1800)


def format_set_position(left_tenths: int, right_tenths: int) -> str:
    l_val = clamp_int(left_tenths, 0, 1800)
    r_val = clamp_int(right_tenths, 0, 1800)
    return f"SL{l_val:04d}R{r_val:04d}"


def format_min_position(left_tenths: int, right_tenths: int) -> str:
    l_val = clamp_int(left_tenths, 0, 1800)
    r_val = clamp_int(right_tenths, 0, 1800)
    return f"AL{l_val:04d}R{r_val:04d}"


def format_max_position(left_tenths: int, right_tenths: int) -> str:
    l_val = clamp_int(left_tenths, 0, 1800)
    r_val = clamp_int(right_tenths, 0, 1800)
    return f"BL{l_val:04d}R{r_val:04d}"


def format_neutral_position(left_tenths: int, right_tenths: int) -> str:
    l_val = clamp_int(left_tenths, 0, 1800)
    r_val = clamp_int(right_tenths, 0, 1800)
    return f"NL{l_val:04d}R{r_val:04d}"


def format_max_speed(left_deg_s: int, right_deg_s: int) -> str:
    l_val = clamp_int(round(left_deg_s * 10), 50, 5000)
    r_val = clamp_int(round(right_deg_s * 10), 50, 5000)
    return f"ML{l_val:04d}R{r_val:04d}"


def format_inverted_arms(inverted: bool) -> str:
    flag = 1 if inverted else 0
    return f"IL{flag:04d}R{flag:04d}"


def format_vibration(
    left_freq_hz: int,
    left_amp_deg: int,
    right_freq_hz: int,
    right_amp_deg: int,
) -> str:
    lf = clamp_int(left_freq_hz, 0, 50)
    la = clamp_int(left_amp_deg, 0, 60)
    rf = clamp_int(right_freq_hz, 0, 50)
    ra = clamp_int(right_amp_deg, 0, 60)
    if lf == 0:
        la = 0
    if rf == 0:
        ra = 0
    left_code = lf * 100 + la
    right_code = rf * 100 + ra
    return f"EL{left_code:04d}R{right_code:04d}"


@dataclass
class PortInfo:
    device: str
    description: str
    hwid: str
    is_usb_bridge: bool


class SbtSerialDriver:
    """Thread-safe serial controller for MAIRA SBT hardware."""

    def __init__(self, mock_mode: bool = False) -> None:
        self.mock_mode = mock_mode
        self._lock = threading.RLock()
        self._serial: Optional["serial.Serial"] = None
        self._port_name: str = ""
        self._connected: bool = False
        self._last_error: str = ""
        self._last_vib_tuple: Optional[Tuple[int, int, int, int]] = None
        self._last_sent_commands: List[str] = []
        self._mock_log: List[str] = []

    @property
    def is_connected(self) -> bool:
        with self._lock:
            if self.mock_mode:
                return self._connected
            return self._connected and self._serial is not None and self._serial.is_open

    @property
    def port_name(self) -> str:
        with self._lock:
            return self._port_name

    @property
    def last_error(self) -> str:
        with self._lock:
            return self._last_error

    @property
    def mock_log(self) -> List[str]:
        with self._lock:
            return list(self._mock_log)

    def clear_mock_log(self) -> None:
        with self._lock:
            self._mock_log.clear()

    @staticmethod
    def list_serial_ports() -> List[PortInfo]:
        if list_ports is None:
            return []
        ports: List[PortInfo] = []
        for p in list_ports.comports():
            combined = f"{p.description or ''} {p.hwid or ''}".upper()
            is_bridge = any(tok in combined for tok in USB_BRIDGE_TOKENS)
            ports.append(
                PortInfo(
                    device=p.device,
                    description=p.description or p.device,
                    hwid=p.hwid or "",
                    is_usb_bridge=is_bridge,
                )
            )
        # Prioritize USB-serial bridges (CH340, FTDI, Arduino) first
        ports.sort(key=lambda x: (not x.is_usb_bridge, x.device))
        return ports

    def _probe_port(self, port_device: str, timeout_s: float = 3.2) -> Optional["serial.Serial"]:
        if serial is None:
            raise RuntimeError("pyserial is not installed")

        ser = serial.Serial(
            port=port_device,
            baudrate=BAUD_RATE,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=0.15,
            write_timeout=0.5,
        )
        try:
            # Arduino Nano (CH340) resets on DTR when the port opens.
            # Retry handshake every ~250 ms until the bootloader finishes.
            deadline = time.monotonic() + timeout_s
            time.sleep(0.35)
            ser.reset_input_buffer()
            while time.monotonic() < deadline:
                ser.write(f"{HANDSHAKE_QUERY}\n".encode("ascii"))
                ser.flush()
                time.sleep(0.22)
                raw = ser.read(ser.in_waiting or 64)
                if raw:
                    text = raw.decode("ascii", errors="ignore")
                    if HANDSHAKE_RESPONSE in text:
                        ser.reset_input_buffer()
                        return ser
            ser.close()
            return None
        except Exception:
            try:
                ser.close()
            except Exception:
                pass
            return None

    def connect(self, hw: HardwareConfig) -> bool:
        with self._lock:
            self.disconnect()
            self._last_error = ""

            if self.mock_mode:
                self._connected = True
                self._port_name = hw.com_port or "MOCK-COM"
                self._last_vib_tuple = None
                self.send_calibration(hw)
                return True

            if serial is None:
                self._last_error = "pyserial is not installed"
                return False

            candidates: List[str] = []
            if hw.com_port.strip():
                candidates.append(hw.com_port.strip().upper())
            else:
                discovered = self.list_serial_ports()
                # Try USB-serial bridges first; fall back to remaining ports if none matched
                bridges = [p.device for p in discovered if p.is_usb_bridge]
                others = [p.device for p in discovered if not p.is_usb_bridge]
                candidates = bridges + others

            if not candidates:
                self._last_error = "No COM ports detected"
                return False

            for port_dev in candidates:
                logger.info("Probing %s for MAIRA SBT...", port_dev)
                try:
                    ser = self._probe_port(port_dev)
                    if ser is not None:
                        self._serial = ser
                        self._port_name = port_dev
                        self._connected = True
                        self._last_vib_tuple = None
                        logger.info("Connected to MAIRA SBT on %s", port_dev)
                        self.send_calibration(hw)
                        return True
                except Exception as exc:
                    self._last_error = f"{port_dev}: {exc}"
                    logger.warning("Failed probing %s: %s", port_dev, exc)

            if not self._last_error:
                self._last_error = "MAIRA SBT did not respond on any COM port"
            return False

    def disconnect(self) -> None:
        with self._lock:
            if self._connected:
                try:
                    # Ensure vibration is stopped before closing
                    self._write_line_unlocked("EL0000R0000")
                except Exception:
                    pass
            if self._serial is not None:
                try:
                    self._serial.close()
                except Exception:
                    pass
                self._serial = None
            self._connected = False
            self._last_vib_tuple = None

    def _write_line_unlocked(self, cmd: str) -> bool:
        if self.mock_mode:
            if not self._connected:
                return False
            self._mock_log.append(cmd)
            if len(self._mock_log) > 2000:
                self._mock_log = self._mock_log[-1000:]
            return True

        if not self._connected or self._serial is None or not self._serial.is_open:
            return False
        try:
            self._serial.write(f"{cmd}\n".encode("ascii"))
            return True
        except Exception as exc:
            logger.error("Serial write error on %s: %s", self._port_name, exc)
            self._last_error = f"Serial error: {exc}"
            self._connected = False
            try:
                self._serial.close()
            except Exception:
                pass
            self._serial = None
            return False

    def send_calibration(self, hw: HardwareConfig) -> bool:
        """Send EEPROM calibration commands (A, B, N, M, I). Call on connect or UI change only.

        Sets firmware AL (min) to min(min_deg, release_deg) so Harness Release can unwind
        past flight min_deg via normal SL commands without writing to EEPROM on every toggle.
        """
        with self._lock:
            min_t = deg_to_tenths(hw.min_deg)
            max_t = deg_to_tenths(hw.max_deg)
            if min_t > max_t:
                min_t, max_t = max_t, min_t
            neu_t = clamp_int(deg_to_tenths(hw.neutral_deg), min_t, max_t)
            rel_t = clamp_int(deg_to_tenths(hw.release_deg), 0, neu_t)
            fw_min_t = min(min_t, rel_t)

            commands = [
                format_min_position(fw_min_t, fw_min_t),
                format_max_position(max_t, max_t),
                format_neutral_position(neu_t, neu_t),
                format_max_speed(hw.max_speed_deg_s, hw.max_speed_deg_s),
                format_inverted_arms(hw.inverted_arms),
            ]
            ok = True
            for cmd in commands:
                if not self._write_line_unlocked(cmd):
                    ok = False
                    break
            return ok

    def send_position(self, left_tenths: int, right_tenths: int) -> bool:
        with self._lock:
            return self._write_line_unlocked(format_set_position(left_tenths, right_tenths))

    def send_vibration(
        self,
        left_freq_hz: int,
        left_amp_deg: int,
        right_freq_hz: int,
        right_amp_deg: int,
        force: bool = False,
    ) -> bool:
        """Send E command only when frequency/amplitude actually changes to preserve sine phase."""
        with self._lock:
            lf = clamp_int(left_freq_hz, 0, 50)
            la = clamp_int(left_amp_deg, 0, 60) if lf > 0 else 0
            rf = clamp_int(right_freq_hz, 0, 50)
            ra = clamp_int(right_amp_deg, 0, 60) if rf > 0 else 0
            state = (lf, la, rf, ra)
            if not force and state == self._last_vib_tuple:
                return True
            ok = self._write_line_unlocked(format_vibration(lf, la, rf, ra))
            if ok:
                self._last_vib_tuple = state
            return ok
