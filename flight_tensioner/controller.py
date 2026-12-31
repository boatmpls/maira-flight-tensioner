"""Main 100 Hz control-loop orchestrator for MAIRA FlightTensioner."""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

from .hotkeys import ReleaseHotkeyManager, format_binding_label
from .mixer import FlightTensionMixer
from .models import (
    AirframeProfile,
    HardwareConfig,
    MixerOutput,
    SandboxState,
    TelemetryFrame,
)
from .profiles import ProfileManager
from .serial_driver import SbtSerialDriver
from .telemetry import UdpTelemetryReceiver

logger = logging.getLogger(__name__)


class FlightTensionerController:
    """Coordinates DCS UDP telemetry, 100 Hz mixing, and MAIRA SBT serial output."""

    LOOP_HZ = 100.0
    LOOP_DT = 1.0 / LOOP_HZ

    def __init__(self, base_dir: Path, mock_serial: bool = False) -> None:
        self.base_dir = Path(base_dir)
        self.profile_manager = ProfileManager(self.base_dir)
        self.serial_driver = SbtSerialDriver(mock_mode=mock_serial)
        self.mixer = FlightTensionMixer()
        self.telemetry = UdpTelemetryReceiver(
            host="127.0.0.1",
            port=self.profile_manager.config.hardware.udp_port,
        )

        self._lock = threading.RLock()
        self._sandbox = SandboxState()
        self._last_frame: TelemetryFrame = TelemetryFrame()
        self._last_output: MixerOutput = MixerOutput()
        self._dcs_status: str = "waiting"  # "live", "paused", "waiting", "sandbox"
        self._detected_aircraft: str = ""
        self._last_matched_aircraft: str = ""

        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_serial_keepalive: float = 0.0

        self.hotkeys = ReleaseHotkeyManager(
            get_released=lambda: self.profile_manager.config.relaxed_mode,
            set_released=self.set_relaxed,
            enable_os_hooks=not mock_serial,
        )
        hw0 = self.profile_manager.config.hardware
        self.hotkeys.configure(hw0.release_keybind, hw0.release_mode, modifier=hw0.release_modifier)

    @property
    def is_stopping(self) -> bool:
        return self._stop_event.is_set()

    def start(self) -> None:
        self.mixer.reset_filters(self.profile_manager.config.hardware)
        try:
            self.telemetry.start()
        except OSError as exc:
            logger.warning("Could not bind UDP port %d: %s", self.telemetry.port, exc)

        if self.profile_manager.config.hardware.auto_connect:
            # Connect asynchronously so startup/UI isn't delayed by the ~2s Arduino Nano boot handshake
            threading.Thread(
                target=self.connect_hardware,
                name="SBT-AutoConnect",
                daemon=True,
            ).start()

        self._stop_event.clear()
        self._thread = threading.Thread(target=self._loop, name="FT-100Hz-Loop", daemon=True)
        self._thread.start()
        self.hotkeys.start()

    def stop(self) -> None:
        self.hotkeys.stop()
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.5)
        self.telemetry.stop()
        # Gently relax servos to Min before closing serial
        if self.serial_driver.is_connected:
            hw = self.profile_manager.config.hardware
            min_t = int(round(hw.min_deg * 10))
            self.serial_driver.send_vibration(0, 0, 0, 0, force=True)
            self.serial_driver.send_position(min_t, min_t)
        self.serial_driver.disconnect()

    def connect_hardware(self) -> bool:
        hw = self.profile_manager.config.hardware
        return self.serial_driver.connect(hw)

    def disconnect_hardware(self) -> None:
        self.serial_driver.disconnect()

    def update_hardware(self, hw: HardwareConfig) -> HardwareConfig:
        with self._lock:
            # Ensure min <= neutral <= max, and 0 <= release_deg <= neutral
            if hw.min_deg > hw.max_deg:
                hw.min_deg, hw.max_deg = hw.max_deg, hw.min_deg
            hw.neutral_deg = max(hw.min_deg, min(hw.max_deg, hw.neutral_deg))
            hw.release_deg = max(0.0, min(hw.neutral_deg, hw.release_deg))
            hw.release_mode = "hold" if hw.release_mode == "hold" else "toggle"
            hw.release_modifier = (hw.release_modifier or "").strip().lower()
            hw.release_keybind = (hw.release_keybind or "").strip().lower()
            if hw.release_modifier and hw.release_modifier == hw.release_keybind:
                hw.release_modifier = ""
                hw.release_modifier_label = ""
            if hw.release_modifier and not hw.release_modifier_label:
                hw.release_modifier_label = format_binding_label(hw.release_modifier)
            elif not hw.release_modifier:
                hw.release_modifier_label = ""
            if hw.release_keybind and not hw.release_keybind_label:
                hw.release_keybind_label = format_binding_label(hw.release_keybind)
            elif not hw.release_keybind:
                hw.release_keybind_label = ""
            self.profile_manager.config.hardware = hw
            self.profile_manager.save_config()
            self.hotkeys.configure(hw.release_keybind, hw.release_mode, modifier=hw.release_modifier)
            if self.serial_driver.is_connected:
                self.serial_driver.send_calibration(hw)
            return hw

    def capture_release_keybind(
        self,
        timeout_s: float = 8.0,
        target: str = "trigger",
    ) -> tuple[Optional[HardwareConfig], str]:
        """Capture modifier or trigger input. Returns (updated_hw_or_None, error_msg)."""
        slot = "modifier" if target == "modifier" else "trigger"
        captured = self.hotkeys.capture_next_binding(timeout_s=timeout_s, target=slot)
        if captured is None:
            return None, ""
        code, label = captured
        with self._lock:
            hw = self.profile_manager.config.hardware.model_copy()
            if slot == "modifier":
                if code == (hw.release_keybind or "").strip().lower():
                    return None, "Modifier and Trigger cannot be the exact same button/key."
                hw.release_modifier = code
                hw.release_modifier_label = label
            else:
                if code == (hw.release_modifier or "").strip().lower():
                    return None, "Trigger and Modifier cannot be the exact same button/key."
                hw.release_keybind = code
                hw.release_keybind_label = label
            return self.update_hardware(hw), ""

    def clear_release_keybind(self, target: str = "trigger") -> HardwareConfig:
        with self._lock:
            hw = self.profile_manager.config.hardware.model_copy()
            if target in ("modifier", "all"):
                hw.release_modifier = ""
                hw.release_modifier_label = ""
            if target in ("trigger", "all"):
                hw.release_keybind = ""
                hw.release_keybind_label = ""
            return self.update_hardware(hw)

    def set_relaxed(self, relaxed: bool) -> bool:
        with self._lock:
            self.profile_manager.config.relaxed_mode = bool(relaxed)
            self.profile_manager.save_config()
            if relaxed:
                self.mixer.stop_test()
            return self.profile_manager.config.relaxed_mode

    def set_auto_switch(self, enabled: bool) -> bool:
        with self._lock:
            self.profile_manager.config.auto_switch_profile = bool(enabled)
            self.profile_manager.save_config()
            return self.profile_manager.config.auto_switch_profile

    def select_profile(self, profile_id: str) -> AirframeProfile:
        with self._lock:
            return self.profile_manager.set_active_profile(profile_id)

    def update_profile(self, profile: AirframeProfile) -> AirframeProfile:
        with self._lock:
            self.profile_manager.save_profile(profile)
            return profile

    def clone_profile(self, source_id: str, new_name: str, patterns: Optional[list[str]] = None) -> AirframeProfile:
        with self._lock:
            cloned = self.profile_manager.clone_profile(source_id, new_name, patterns)
            self.profile_manager.set_active_profile(cloned.id)
            return cloned

    def update_sandbox(self, sandbox: SandboxState) -> SandboxState:
        with self._lock:
            self._sandbox = sandbox
            return self._sandbox

    def get_sandbox(self) -> SandboxState:
        with self._lock:
            return self._sandbox.model_copy()

    def trigger_test(self, kind: str) -> None:
        with self._lock:
            if kind == "stop":
                self.mixer.stop_test()
            else:
                self.profile_manager.config.relaxed_mode = False
                self.mixer.trigger_test(kind)

    def reset_diagnostics(self) -> None:
        self.telemetry.reset_ranges()

    def _build_sandbox_frame(self, now: float) -> TelemetryFrame:
        sb = self._sandbox
        return TelemetryFrame(
            timestamp_monotonic=now,
            sim_time=now,
            model="Virtual Sandbox",
            ax_g=sb.ax_g,
            ay_g=sb.ay_g,
            az_g=sb.az_g,
            aoa_deg=sb.aoa_deg,
            ias_kts=sb.ias_kts,
            tas_kts=sb.ias_kts,
            roll_rate_deg_s=sb.roll_rate_deg_s,
            slip=sb.slip,
            on_ground=sb.on_ground,
            rpm_pct=sb.rpm_pct,
            gunfire=sb.gunfire,
            paused=False,
            source="sandbox",
        )

    def _loop(self) -> None:
        prev_time = time.monotonic()
        next_tick = prev_time
        while not self._stop_event.is_set():
            now = time.monotonic()
            dt = now - prev_time
            prev_time = now

            with self._lock:
                hw = self.profile_manager.config.hardware
                relaxed = self.profile_manager.config.relaxed_mode

                if self._sandbox.enabled:
                    frame: Optional[TelemetryFrame] = self._build_sandbox_frame(now)
                    dcs_status = "sandbox"
                else:
                    frame, dcs_status = self.telemetry.consume_latest(now)
                    if frame is not None and frame.model:
                        self._detected_aircraft = frame.model
                        if (
                            self.profile_manager.config.auto_switch_profile
                            and frame.model != self._last_matched_aircraft
                        ):
                            matched = self.profile_manager.match_aircraft(frame.model)
                            self.profile_manager.set_active_profile(matched.id)
                            self._last_matched_aircraft = frame.model
                            logger.info("Auto-matched DCS aircraft '%s' -> profile '%s'", frame.model, matched.name)
                    if dcs_status == "waiting":
                        frame = None

                profile = self.profile_manager.get_active_profile()
                output = self.mixer.step(
                    frame=frame,
                    profile=profile,
                    hw=hw,
                    dt=dt,
                    relaxed=relaxed,
                    now=now,
                )

                self._dcs_status = dcs_status
                if frame is not None:
                    self._last_frame = frame
                self._last_output = output

            # Transmit to hardware outside lock
            if self.serial_driver.is_connected:
                self.serial_driver.send_vibration(
                    output.left_vib_freq_hz,
                    output.left_vib_amp_deg,
                    output.right_vib_freq_hz,
                    output.right_vib_amp_deg,
                )
                self.serial_driver.send_position(output.left_tenths, output.right_tenths)

            next_tick += self.LOOP_DT
            sleep_s = next_tick - time.monotonic()
            if sleep_s > 0.0:
                time.sleep(sleep_s)
            else:
                next_tick = time.monotonic()

    def get_status_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            cfg = self.profile_manager.config
            profile = self.profile_manager.get_active_profile()
            f = self._last_frame
            o = self._last_output
            r = self.telemetry.parser.ranges
            return {
                "hardware": {
                    "connected": self.serial_driver.is_connected,
                    "port": self.serial_driver.port_name,
                    "last_error": self.serial_driver.last_error,
                    "mock_mode": self.serial_driver.mock_mode,
                    "min_deg": cfg.hardware.min_deg,
                    "neutral_deg": cfg.hardware.neutral_deg,
                    "max_deg": cfg.hardware.max_deg,
                    "release_deg": cfg.hardware.release_deg,
                    "release_modifier": cfg.hardware.release_modifier,
                    "release_modifier_label": cfg.hardware.release_modifier_label,
                    "release_keybind": cfg.hardware.release_keybind,
                    "release_keybind_label": cfg.hardware.release_keybind_label,
                    "release_mode": cfg.hardware.release_mode,
                    "modifier_held": self.hotkeys.is_modifier_held,
                },
                "dcs": {
                    "status": self._dcs_status,
                    "aircraft": self._detected_aircraft if not self._sandbox.enabled else "Virtual Sandbox",
                    "packet_count": self.telemetry.parser.packet_count,
                    "on_ground": f.on_ground,
                    "ground_blend": round(o.ground_blend, 2),
                },
                "profile": {
                    "id": profile.id,
                    "name": profile.name,
                    "auto_switch": cfg.auto_switch_profile,
                    "relaxed": cfg.relaxed_mode,
                    "active_test": self.mixer.active_test_kind,
                },
                "telemetry": {
                    "ax_g": round(f.ax_g, 3),
                    "ay_g": round(f.ay_g, 3),
                    "az_g": round(f.az_g, 3),
                    "aoa_deg": round(f.aoa_deg, 2),
                    "ias_kts": round(f.ias_kts, 1),
                    "tas_kts": round(f.tas_kts, 1),
                    "vv_ms": round(f.vv_ms, 2),
                    "agl_m": round(f.agl_m, 1),
                    "pitch_deg": round(f.pitch_deg, 1),
                    "bank_deg": round(f.bank_deg, 1),
                    "roll_rate_deg_s": round(f.roll_rate_deg_s, 1),
                    "slip": round(f.slip, 3),
                    "rpm_pct": round(f.rpm_pct, 1),
                    "gunfire": f.gunfire,
                },
                "output": {
                    "left_deg": round(o.left_tenths / 10.0, 1),
                    "right_deg": round(o.right_tenths / 10.0, 1),
                    "left_vib_freq_hz": o.left_vib_freq_hz,
                    "left_vib_amp_deg": o.left_vib_amp_deg,
                    "right_vib_freq_hz": o.right_vib_freq_hz,
                    "right_vib_amp_deg": o.right_vib_amp_deg,
                    "active_vib_source": o.active_vib_source,
                    "buffet_intensity": round(o.buffet_intensity, 3),
                    "cue_breakdown": o.cue_breakdown,
                },
                "ranges": {
                    "min_ay_g": round(r.min_ay_g, 2),
                    "max_ay_g": round(r.max_ay_g, 2),
                    "min_ax_g": round(r.min_ax_g, 2),
                    "max_ax_g": round(r.max_ax_g, 2),
                    "max_aoa_deg": round(r.max_aoa_deg, 1),
                    "max_ias_kts": round(r.max_ias_kts, 0),
                },
            }
