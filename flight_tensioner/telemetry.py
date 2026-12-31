"""UDP telemetry receiver and DCS flight-event detector."""

from __future__ import annotations

import collections
import json
import logging
import socket
import threading
import time
from dataclasses import dataclass
from typing import Deque, Optional, Tuple

from .models import TelemetryFrame

logger = logging.getLogger(__name__)


@dataclass
class ObservedRanges:
    min_ay_g: float = 1.0
    max_ay_g: float = 1.0
    min_ax_g: float = 0.0
    max_ax_g: float = 0.0
    max_aoa_deg: float = 0.0
    max_ias_kts: float = 0.0

    def update(self, frame: TelemetryFrame) -> None:
        self.min_ay_g = min(self.min_ay_g, frame.ay_g)
        self.max_ay_g = max(self.max_ay_g, frame.ay_g)
        self.min_ax_g = min(self.min_ax_g, frame.ax_g)
        self.max_ax_g = max(self.max_ax_g, frame.ax_g)
        if not frame.on_ground and frame.ias_kts > 40.0:
            self.max_aoa_deg = max(self.max_aoa_deg, frame.aoa_deg)
        self.max_ias_kts = max(self.max_ias_kts, frame.ias_kts)

    def reset(self) -> None:
        self.min_ay_g = 1.0
        self.max_ay_g = 1.0
        self.min_ax_g = 0.0
        self.max_ax_g = 0.0
        self.max_aoa_deg = 0.0
        self.max_ias_kts = 0.0


class TelemetryParser:
    """Stateful parser converting raw DCS Export.lua JSON packets into TelemetryFrame events."""

    PAUSE_SIM_TIME_FREEZE_S = 0.25
    PACKET_TIMEOUT_S = 0.55
    GUNFIRE_HOLD_S = 0.14
    WOW_DEBOUNCE_S = 0.08

    def __init__(self) -> None:
        self._last_model: str = ""
        self._last_sim_time: Optional[float] = None
        self._last_sim_advance_wall: float = 0.0
        self._last_packet_wall: float = 0.0

        self._on_ground: bool = False
        self._wow_candidate: bool = False
        self._wow_candidate_since: float = 0.0

        self._recent_vv: Deque[Tuple[float, float]] = collections.deque(maxlen=25)
        self._prev_shells: Optional[int] = None
        self._gunfire_until_wall: float = 0.0
        self._prev_stations: Optional[int] = None
        self._packet_count: int = 0
        self.ranges = ObservedRanges()

    @property
    def packet_count(self) -> int:
        return self._packet_count

    def reset(self) -> None:
        self._last_model = ""
        self._last_sim_time = None
        self._last_sim_advance_wall = 0.0
        self._on_ground = False
        self._wow_candidate = False
        self._wow_candidate_since = 0.0
        self._recent_vv.clear()
        self._prev_shells = None
        self._gunfire_until_wall = 0.0
        self._prev_stations = None

    def parse_packet(self, raw_payload: bytes | str, now_monotonic: Optional[float] = None) -> Optional[TelemetryFrame]:
        now = time.monotonic() if now_monotonic is None else now_monotonic
        try:
            if isinstance(raw_payload, bytes):
                raw_payload = raw_payload.decode("utf-8", errors="ignore")
            data = json.loads(raw_payload)
        except Exception:
            return None

        self._packet_count += 1
        self._last_packet_wall = now

        model = str(data.get("model", "") or "")
        sim_time = float(data.get("t", 0.0))

        # Reset per-aircraft counters on aircraft switch or mission restart
        if model != self._last_model or (self._last_sim_time is not None and sim_time + 0.5 < self._last_sim_time):
            self._prev_shells = None
            self._prev_stations = None
            self._gunfire_until_wall = 0.0
            self._recent_vv.clear()
            self._last_model = model
            self._last_sim_time = sim_time
            self._last_sim_advance_wall = now

        # Pause detection: sim_time must advance when unpaused
        paused = False
        if self._last_sim_time is None:
            self._last_sim_time = sim_time
            self._last_sim_advance_wall = now
        elif sim_time > self._last_sim_time + 1e-6:
            self._last_sim_time = sim_time
            self._last_sim_advance_wall = now
        elif (now - self._last_sim_advance_wall) >= self.PAUSE_SIM_TIME_FREEZE_S:
            paused = True

        ax = float(data.get("ax", 0.0))
        ay = float(data.get("ay", 1.0))
        az = float(data.get("az", 0.0))
        aoa = float(data.get("aoa", 0.0))
        ias = float(data.get("ias", 0.0))
        tas = float(data.get("tas", 0.0))
        vv = float(data.get("vv", 0.0))
        agl = float(data.get("agl", 0.0))
        pitch = float(data.get("pitch", 0.0))
        bank = float(data.get("bank", 0.0))
        # DCS body frame: wx=roll rate, wy=yaw rate, wz=pitch rate
        wx = float(data.get("wx", 0.0))
        wy = float(data.get("wy", 0.0))
        wz = float(data.get("wz", 0.0))
        slip = float(data.get("slip", 0.0))

        wow_l = float(data.get("wow_l", 0.0))
        wow_r = float(data.get("wow_r", 0.0))
        wow_n = float(data.get("wow_n", 0.0))
        gear = float(data.get("gear", 0.0))
        flaps = float(data.get("flaps", 0.0))
        speedbrake = float(data.get("sb", 0.0))
        rpm = float(data.get("rpm", 0.0))
        shells = int(data.get("shells", -1))
        stations = int(data.get("stations", -1))
        gun_trig = int(data.get("gun_trig", 0))

        # Track recent vertical velocity for touchdown impact strength
        self._recent_vv.append((now, vv))
        while self._recent_vv and (now - self._recent_vv[0][0]) > 0.20:
            self._recent_vv.popleft()

        # Weight on wheels detection with short hysteresis to prevent bounce chatter
        raw_on_ground = (
            wow_l > 0.015
            or wow_r > 0.015
            or wow_n > 0.015
            or (agl < 3.0 and abs(vv) < 0.7 and gear > 0.5 and ias < 130.0)
        )
        touchdown_sink_ms = 0.0
        if raw_on_ground != self._wow_candidate:
            self._wow_candidate = raw_on_ground
            self._wow_candidate_since = now

        if raw_on_ground != self._on_ground:
            # Transition immediately into ground on touchdown, debounce leaving ground
            if raw_on_ground or (now - self._wow_candidate_since) >= self.WOW_DEBOUNCE_S:
                prev_ground = self._on_ground
                self._on_ground = raw_on_ground
                if not prev_ground and self._on_ground:
                    # Capture max downward sink speed in last 200 ms
                    min_vv = min((v for _, v in self._recent_vv), default=vv)
                    if min_vv < -0.35:
                        touchdown_sink_ms = abs(min_vv)

        # Gunfire detection: shell decrement OR direct muzzle-flash/trigger fallback
        if shells >= 0:
            if self._prev_shells is not None and shells < self._prev_shells:
                self._gunfire_until_wall = now + self.GUNFIRE_HOLD_S
            self._prev_shells = shells
        if gun_trig > 0:
            self._gunfire_until_wall = now + self.GUNFIRE_HOLD_S
        gunfire_active = now < self._gunfire_until_wall

        # Ordnance release detection (bombs / rockets dropped)
        ordnance_released = False
        if stations >= 0:
            if self._prev_stations is not None and stations < self._prev_stations:
                ordnance_released = True
            self._prev_stations = stations

        frame = TelemetryFrame(
            timestamp_monotonic=now,
            sim_time=sim_time,
            model=model,
            ax_g=ax,
            ay_g=ay,
            az_g=az,
            aoa_deg=aoa,
            ias_kts=ias,
            tas_kts=tas,
            vv_ms=vv,
            agl_m=agl,
            pitch_deg=pitch,
            bank_deg=bank,
            roll_rate_deg_s=wx,
            yaw_rate_deg_s=wy,
            pitch_rate_deg_s=wz,
            slip=slip,
            on_ground=self._on_ground,
            gear=gear,
            flaps=flaps,
            speedbrake=speedbrake,
            rpm_pct=rpm,
            gunfire=gunfire_active,
            ordnance_released=ordnance_released,
            touchdown_sink_ms=touchdown_sink_ms,
            paused=paused,
            source="dcs",
        )
        if not paused:
            self.ranges.update(frame)
        return frame


class UdpTelemetryReceiver:
    """Background UDP listener receiving DCS Export.lua frames."""

    def __init__(self, host: str = "127.0.0.1", port: int = 29765) -> None:
        self.host = host
        self.port = port
        self.parser = TelemetryParser()
        self._lock = threading.Lock()
        self._latest_frame: Optional[TelemetryFrame] = None
        self._pending_touchdown_sink: float = 0.0
        self._pending_ordnance: bool = False
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._sock: Optional[socket.socket] = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._sock.bind((self.host, self.port))
        self._sock.settimeout(0.05)
        self._thread = threading.Thread(target=self._run, name="DCS-UDP-RX", daemon=True)
        self._thread.start()
        logger.info("Listening for DCS Export.lua UDP telemetry on %s:%d", self.host, self.port)

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def _run(self) -> None:
        assert self._sock is not None
        while not self._stop_event.is_set():
            try:
                payload, _ = self._sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            frame = self.parser.parse_packet(payload)
            if frame is not None:
                with self._lock:
                    if frame.touchdown_sink_ms > self._pending_touchdown_sink:
                        self._pending_touchdown_sink = frame.touchdown_sink_ms
                    if frame.ordnance_released:
                        self._pending_ordnance = True
                    self._latest_frame = frame

    def consume_latest(self, now_monotonic: Optional[float] = None) -> Tuple[Optional[TelemetryFrame], str]:
        """Return latest telemetry frame and connection status ('live', 'paused', 'waiting')."""
        now = time.monotonic() if now_monotonic is None else now_monotonic
        with self._lock:
            if self._latest_frame is None:
                return None, "waiting"
            age = now - self._latest_frame.timestamp_monotonic
            if age > TelemetryParser.PACKET_TIMEOUT_S:
                return self._latest_frame, "waiting"

            # Deliver latched one-shot events exactly once to the 100 Hz control loop
            frame = self._latest_frame
            if self._pending_touchdown_sink > 0.0 or self._pending_ordnance:
                frame = TelemetryFrame(**frame.__dict__)
                frame.touchdown_sink_ms = self._pending_touchdown_sink
                frame.ordnance_released = self._pending_ordnance
                self._pending_touchdown_sink = 0.0
                self._pending_ordnance = False
            else:
                if frame.touchdown_sink_ms > 0.0 or frame.ordnance_released:
                    frame = TelemetryFrame(**frame.__dict__)
                    frame.touchdown_sink_ms = 0.0
                    frame.ordnance_released = False

            status = "paused" if frame.paused else "live"
            return frame, status

    def reset_ranges(self) -> None:
        with self._lock:
            self.parser.ranges.reset()
