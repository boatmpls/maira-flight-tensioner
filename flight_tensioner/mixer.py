"""100 Hz flight-sim force & cue mixer for MAIRA G-Tensioner (SBT.ino)."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Optional, Tuple

from .models import (
    AirframeProfile,
    HardwareConfig,
    MixerOutput,
    TelemetryFrame,
    VerticalGMode,
)
from .serial_driver import clamp_int, deg_to_tenths


def clamp_float(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * clamp_float(t, 0.0, 1.0)


def apply_deadzone(value: float, deadzone: float) -> float:
    """Sign-preserving continuous deadzone mapping [dz..inf) smoothly from 0."""
    mag = abs(value)
    if mag <= deadzone or deadzone >= 0.999:
        return 0.0
    scaled = (mag - deadzone) / (1.0 - deadzone) if mag <= 1.0 else (mag - deadzone)
    return math.copysign(scaled, value)


def apply_curve(norm_mag: float, curve: float) -> float:
    """Apply exponential curve to a non-negative normalized magnitude.

    curve =  0.0 -> linear
    curve >  0.0 -> sharper / more sensitive at low G (power < 1)
    curve <  0.0 -> softer at low G, ramps harder at high G (power > 1)
    """
    if norm_mag <= 0.0:
        return 0.0
    power = 2.0 ** (-clamp_float(curve, -1.0, 1.0))
    return norm_mag ** power


def soft_limit(value: float, threshold: float = 0.85) -> float:
    """Linear up to threshold, then smooth tanh knee asymptotically approaching +-1.0."""
    mag = abs(value)
    thr = clamp_float(threshold, 0.4, 0.99)
    if mag <= thr:
        return value
    headroom = 1.0 - thr
    excess = (mag - thr) / headroom
    compressed = thr + headroom * math.tanh(excess)
    return math.copysign(min(1.0, compressed), value)


def low_pass(prev: float, target: float, smoothing: float, dt: float) -> float:
    """Time-step independent low-pass filter (smoothing in 0..0.95)."""
    s = clamp_float(smoothing, 0.0, 0.96)
    if s <= 0.001 or dt <= 0.0:
        return target
    factor = s ** (dt / 0.01)
    return prev * factor + target * (1.0 - factor)


@dataclass
class _ActiveTest:
    kind: str
    started_at: float
    duration_s: float


class FlightTensionMixer:
    """Computes left/right target servo angles and vibration commands at 100 Hz."""

    def __init__(self) -> None:
        self._vg_smoothed: float = 0.0
        self._diff_smoothed: float = 0.0
        self._air_surge_smoothed: float = 0.0
        self._gnd_surge_smoothed: float = 0.0
        self._ground_blend: float = 0.0

        # Transient impulse timers (exponential decay envelopes)
        self._touchdown_amp: float = 0.0
        self._touchdown_age: float = 99.0
        self._ordnance_amp: float = 0.0
        self._ordnance_age: float = 99.0

        # Relaxed ramp state (in tenths of a degree)
        self._last_left_tenths: float = 600.0
        self._last_right_tenths: float = 600.0
        self._was_released: bool = False
        self._reengage_blend: float = 1.0

        # Vibration phase-protection hysteresis state
        self._last_vib_source: str = "none"
        self._last_vib_freq_l: int = 0
        self._last_vib_freq_r: int = 0

        # Bench test effect state
        self._active_test: Optional[_ActiveTest] = None

    def reset_filters(self, hw: Optional[HardwareConfig] = None) -> None:
        self._vg_smoothed = 0.0
        self._diff_smoothed = 0.0
        self._air_surge_smoothed = 0.0
        self._gnd_surge_smoothed = 0.0
        self._touchdown_amp = 0.0
        self._touchdown_age = 99.0
        self._ordnance_amp = 0.0
        self._ordnance_age = 99.0
        self._last_vib_source = "none"
        self._last_vib_freq_l = 0
        self._last_vib_freq_r = 0
        if hw is not None:
            min_t = float(deg_to_tenths(hw.min_deg))
            self._last_left_tenths = min_t
            self._last_right_tenths = min_t

    def trigger_test(self, kind: str, now: Optional[float] = None) -> None:
        t = time.monotonic() if now is None else now
        durations = {
            "sweep": 3.0,
            "buffet": 2.4,
            "gunfire": 1.4,
            "touchdown": 0.9,
        }
        if kind not in durations:
            raise ValueError(f"Unknown test kind: {kind}")
        self._active_test = _ActiveTest(kind=kind, started_at=t, duration_s=durations[kind])

    def stop_test(self) -> None:
        self._active_test = None

    @property
    def active_test_kind(self) -> Optional[str]:
        return self._active_test.kind if self._active_test else None

    def _compute_vertical_g(
        self,
        ay_g: float,
        profile: AirframeProfile,
        dt: float,
    ) -> float:
        vg = profile.vertical_g
        if not vg.enabled:
            self._vg_smoothed = low_pass(self._vg_smoothed, 0.0, 0.25, dt)
            return self._vg_smoothed

        delta_g = ay_g - 1.0
        if abs(delta_g) <= vg.deadzone_g:
            raw_norm = 0.0
        else:
            eff_delta = math.copysign(abs(delta_g) - vg.deadzone_g, delta_g)
            pos_span = max(0.5, vg.pos_max_g - 1.0 - vg.deadzone_g)
            neg_span = max(0.25, 1.0 - vg.neg_max_g - vg.deadzone_g)

            if vg.mode == VerticalGMode.POS_TIGHTEN_NEG_RELAX:
                if eff_delta > 0.0:
                    u = clamp_float(eff_delta / pos_span, 0.0, 1.5)
                    raw_norm = apply_curve(u, vg.curve) * vg.pos_gain
                else:
                    u = clamp_float(abs(eff_delta) / neg_span, 0.0, 1.5)
                    raw_norm = -apply_curve(u, vg.curve) * vg.neg_gain

            elif vg.mode == VerticalGMode.BOTH_TIGHTEN:
                if ay_g >= 1.0:
                    u = clamp_float(eff_delta / pos_span, 0.0, 1.5)
                    raw_norm = apply_curve(u, vg.curve) * vg.pos_gain
                elif ay_g >= 0.0:
                    # 1G -> 0G unloading feels lightly weightless before straps catch at <0G
                    unload = clamp_float(abs(eff_delta) / max(0.2, 1.0 - vg.deadzone_g), 0.0, 1.0)
                    raw_norm = -0.25 * unload * vg.neg_gain
                else:
                    # True negative G (<0G): hanging in shoulder straps -> tighten back up
                    neg_hang_span = max(0.5, abs(vg.neg_max_g))
                    u = clamp_float(abs(ay_g) / neg_hang_span, 0.0, 1.5)
                    raw_norm = apply_curve(u, vg.curve) * vg.neg_gain

            else:  # VerticalGMode.NEG_TIGHTEN_ONLY
                if eff_delta < 0.0:
                    u = clamp_float(abs(eff_delta) / neg_span, 0.0, 1.5)
                    raw_norm = apply_curve(u, vg.curve) * vg.neg_gain
                else:
                    u = clamp_float(eff_delta / pos_span, 0.0, 1.5)
                    raw_norm = -0.30 * apply_curve(u, vg.curve) * vg.pos_gain

        self._vg_smoothed = low_pass(self._vg_smoothed, raw_norm, vg.smoothing, dt)
        return self._vg_smoothed

    def _compute_roll_slip(
        self,
        frame: TelemetryFrame,
        profile: AirframeProfile,
        dt: float,
    ) -> float:
        rs = profile.roll_slip
        if not rs.enabled:
            self._diff_smoothed = low_pass(self._diff_smoothed, 0.0, 0.25, dt)
            return self._diff_smoothed

        roll_sign = -1.0 if rs.roll_invert else 1.0
        slip_sign = -1.0 if rs.slip_invert else 1.0

        roll_norm = clamp_float(frame.roll_rate_deg_s / max(10.0, rs.roll_max_deg_s), -1.4, 1.4) * roll_sign
        slip_ball = clamp_float(frame.slip, -1.0, 1.0)
        lat_g = clamp_float(frame.az_g / max(0.1, rs.slip_max_g), -1.4, 1.4)
        slip_combined = (0.6 * slip_ball + 0.4 * lat_g) * slip_sign

        raw = roll_norm * rs.roll_gain + slip_combined * rs.slip_gain
        raw = apply_deadzone(raw, rs.deadzone)
        # Fade out in ground mode so taxi turns don't feel odd
        raw *= 1.0 - self._ground_blend
        self._diff_smoothed = low_pass(self._diff_smoothed, raw, rs.smoothing, dt)
        return self._diff_smoothed

    def _compute_surge(
        self,
        frame: TelemetryFrame,
        profile: AirframeProfile,
        dt: float,
    ) -> float:
        # Airborne longitudinal acceleration (throttle/WEP vs dive brakes/chopping power)
        air_cfg = profile.air_surge
        if air_cfg.enabled:
            # Deceleration (negative ax) throws pilot forward into straps (+tension)
            air_sign = 1.0 if air_cfg.invert else -1.0
            ax_dz = apply_deadzone(frame.ax_g, air_cfg.deadzone_g)
            air_raw = clamp_float((ax_dz * air_sign) / max(0.15, air_cfg.max_g), -1.3, 1.3) * air_cfg.gain
            self._air_surge_smoothed = low_pass(self._air_surge_smoothed, air_raw, air_cfg.smoothing, dt)
        else:
            self._air_surge_smoothed = low_pass(self._air_surge_smoothed, 0.0, 0.25, dt)

        # Ground braking / takeoff acceleration surge
        gnd_cfg = profile.ground
        if gnd_cfg.enabled:
            gnd_sign = 1.0 if gnd_cfg.braking_invert else -1.0
            gnd_raw = clamp_float((frame.ax_g * gnd_sign) / max(0.2, gnd_cfg.braking_max_g), -1.3, 1.3) * gnd_cfg.braking_gain
            self._gnd_surge_smoothed = low_pass(self._gnd_surge_smoothed, gnd_raw, 0.14, dt)
        else:
            self._gnd_surge_smoothed = low_pass(self._gnd_surge_smoothed, 0.0, 0.25, dt)

        return lerp(self._air_surge_smoothed, self._gnd_surge_smoothed, self._ground_blend)

    def _compute_vibration(
        self,
        frame: TelemetryFrame,
        profile: AirframeProfile,
    ) -> Tuple[int, int, int, int, str, float]:
        """Arbitrate single hardware sine generator across warbird vibration sources.

        Priority: Gunfire > AoA Stall Buffet > Runway Rumble > Engine Idle.
        Returns (left_freq, left_amp, right_freq, right_amp, source_name, buffet_intensity).
        """
        buffet_intensity = 0.0
        aoa_cfg = profile.aoa_buffet
        if (
            aoa_cfg.enabled
            and not frame.on_ground
            and frame.ias_kts >= aoa_cfg.min_ias_kts
            and frame.aoa_deg >= aoa_cfg.onset_deg
        ):
            span = max(0.5, aoa_cfg.max_deg - aoa_cfg.onset_deg)
            buffet_intensity = clamp_float((frame.aoa_deg - aoa_cfg.onset_deg) / span, 0.0, 1.0)

        # 1. Gunfire recoil burst (highest priority)
        wpn = profile.weapons
        if wpn.gunfire_enabled and frame.gunfire and wpn.gunfire_amp_deg > 0:
            freq = clamp_int(wpn.gunfire_freq_hz, 1, 50)
            amp = clamp_int(wpn.gunfire_amp_deg, 1, 60)
            return freq, amp, freq, amp, "gunfire", buffet_intensity

        # 2. High-AoA / accelerated stall buffet
        if buffet_intensity > 0.0:
            base_freq = round(lerp(aoa_cfg.min_freq_hz, aoa_cfg.max_freq_hz, buffet_intensity))
            base_amp = lerp(aoa_cfg.min_amp_deg, aoa_cfg.max_amp_deg, buffet_intensity)
            # Optional asymmetric wing-drop bias driven by sideslip
            slip_bias = clamp_float(frame.slip, -1.0, 1.0) * aoa_cfg.slip_asymmetry_gain
            l_amp = max(1, round(base_amp * (1.0 + slip_bias)))
            r_amp = max(1, round(base_amp * (1.0 - slip_bias)))
            l_freq, r_freq = self._stabilize_freq("aoa_buffet", base_freq, base_freq)
            return (
                clamp_int(l_freq, 1, 50),
                clamp_int(l_amp, 1, 60),
                clamp_int(r_freq, 1, 50),
                clamp_int(r_amp, 1, 60),
                "aoa_buffet",
                buffet_intensity,
            )

        # 3. Ground runway rumble
        gnd = profile.ground
        if gnd.enabled and gnd.runway_rumble_enabled and frame.on_ground and frame.tas_kts > 4.0 and gnd.runway_rumble_max_amp_deg > 0:
            spd_norm = clamp_float(frame.tas_kts / max(15.0, gnd.runway_rumble_max_kts), 0.0, 1.0)
            freq = round(lerp(gnd.runway_rumble_min_freq_hz, gnd.runway_rumble_max_freq_hz, spd_norm))
            amp = max(1, round(lerp(1.0, float(gnd.runway_rumble_max_amp_deg), spd_norm)))
            l_freq, r_freq = self._stabilize_freq("runway", freq, freq)
            return l_freq, amp, r_freq, amp, "runway", 0.0

        # 4. Engine idle / prop hum
        eng = profile.engine
        if eng.enabled and eng.max_amp_deg > 0 and frame.rpm_pct > 5.0:
            if (not eng.ground_only or frame.on_ground) and frame.rpm_pct <= eng.max_rpm_pct:
                # Strongest at low idle, smoothly fades out as RPM rises toward takeoff power
                idle_strength = clamp_float(1.0 - (frame.rpm_pct - 10.0) / max(10.0, eng.max_rpm_pct - 10.0), 0.0, 1.0)
                amp = round(idle_strength * eng.max_amp_deg)
                if amp >= 1:
                    l_freq, r_freq = self._stabilize_freq("engine_idle", eng.idle_freq_hz, eng.idle_freq_hz)
                    return l_freq, amp, r_freq, amp, "engine_idle", 0.0

        self._last_vib_source = "none"
        self._last_vib_freq_l = 0
        self._last_vib_freq_r = 0
        return 0, 0, 0, 0, "none", 0.0

    def _stabilize_freq(self, source: str, freq_l: int, freq_r: int) -> Tuple[int, int]:
        """Prevent +-1 Hz jitter from resetting SBT.ino's sine wave phase every frame."""
        if source == self._last_vib_source:
            if abs(freq_l - self._last_vib_freq_l) <= 1 and self._last_vib_freq_l > 0:
                freq_l = self._last_vib_freq_l
            if abs(freq_r - self._last_vib_freq_r) <= 1 and self._last_vib_freq_r > 0:
                freq_r = self._last_vib_freq_r
        self._last_vib_source = source
        self._last_vib_freq_l = freq_l
        self._last_vib_freq_r = freq_r
        return freq_l, freq_r

    def _norm_to_tenths(
        self,
        norm: float,
        min_t: int,
        neu_t: int,
        max_t: int,
        vib_amp_deg: int,
        headroom_protection: bool,
    ) -> int:
        """Map [-1..+1] normalized tension to [min_t..max_t] around neutral, reserving buffet headroom."""
        n = clamp_float(norm, -1.0, 1.0)
        if n >= 0.0:
            raw = neu_t + n * (max_t - neu_t)
        else:
            raw = neu_t + n * (neu_t - min_t)

        if headroom_protection and vib_amp_deg > 0:
            half_amp_t = vib_amp_deg * 5
            safe_low = min(neu_t, min_t + half_amp_t)
            safe_high = max(neu_t, max_t - half_amp_t)
            raw = clamp_float(raw, float(safe_low), float(safe_high))

        return clamp_int(round(raw), min_t, max_t)

    def _update_active_test(
        self,
        hw: HardwareConfig,
        profile: AirframeProfile,
        now: float,
    ) -> Optional[MixerOutput]:
        if self._active_test is None:
            return None
        elapsed = now - self._active_test.started_at
        if elapsed >= self._active_test.duration_s:
            self._active_test = None
            return None

        min_t = deg_to_tenths(hw.min_deg)
        max_t = deg_to_tenths(hw.max_deg)
        if min_t > max_t:
            min_t, max_t = max_t, min_t
        neu_t = clamp_int(deg_to_tenths(hw.neutral_deg), min_t, max_t)
        kind = self._active_test.kind
        u = elapsed / self._active_test.duration_s

        if kind == "sweep":
            # Smooth triangle sweep: Min -> Max -> Neutral
            if u < 0.45:
                pos = round(lerp(min_t, max_t, u / 0.45))
            elif u < 0.85:
                pos = round(lerp(max_t, min_t, (u - 0.45) / 0.40))
            else:
                pos = round(lerp(min_t, neu_t, (u - 0.85) / 0.15))
            self._last_left_tenths = float(pos)
            self._last_right_tenths = float(pos)
            return MixerOutput(
                left_tenths=pos,
                right_tenths=pos,
                active_vib_source="test_sweep",
                cue_breakdown={"test": 1.0},
            )

        if kind == "buffet":
            # Simulate pulling 4.5G into rising stall buffet
            ramp = math.sin(math.pi * u)
            aoa = profile.aoa_buffet
            freq = round(lerp(aoa.min_freq_hz, aoa.max_freq_hz, ramp))
            amp = max(1, round(lerp(aoa.min_amp_deg, aoa.max_amp_deg, ramp)))
            pos = self._norm_to_tenths(0.65 * ramp, min_t, neu_t, max_t, amp, aoa.headroom_protection)
            self._last_left_tenths = float(pos)
            self._last_right_tenths = float(pos)
            return MixerOutput(
                left_tenths=pos,
                right_tenths=pos,
                left_vib_freq_hz=freq,
                left_vib_amp_deg=amp,
                right_vib_freq_hz=freq,
                right_vib_amp_deg=amp,
                active_vib_source="aoa_buffet",
                buffet_intensity=ramp,
                vertical_g_norm=0.65 * ramp,
            )

        if kind == "gunfire":
            wpn = profile.weapons
            amp = max(1, wpn.gunfire_amp_deg)
            pos = self._norm_to_tenths(wpn.gunfire_recoil_gain, min_t, neu_t, max_t, amp, True)
            self._last_left_tenths = float(pos)
            self._last_right_tenths = float(pos)
            return MixerOutput(
                left_tenths=pos,
                right_tenths=pos,
                left_vib_freq_hz=wpn.gunfire_freq_hz,
                left_vib_amp_deg=amp,
                right_vib_freq_hz=wpn.gunfire_freq_hz,
                right_vib_amp_deg=amp,
                active_vib_source="gunfire",
            )

        # touchdown
        pulse = profile.ground.touchdown_gain * math.exp(-elapsed / 0.14) * min(1.0, elapsed / 0.03)
        pos = self._norm_to_tenths(pulse, min_t, neu_t, max_t, 0, False)
        self._last_left_tenths = float(pos)
        self._last_right_tenths = float(pos)
        return MixerOutput(
            left_tenths=pos,
            right_tenths=pos,
            active_vib_source="test_touchdown",
            cue_breakdown={"touchdown": pulse},
        )

    def step(
        self,
        frame: Optional[TelemetryFrame],
        profile: AirframeProfile,
        hw: HardwareConfig,
        dt: float = 0.01,
        relaxed: bool = False,
        now: Optional[float] = None,
    ) -> MixerOutput:
        """Advance mixer by one tick (10 ms at 100 Hz) and return hardware command."""
        now_t = time.monotonic() if now is None else now
        dt = clamp_float(dt, 0.001, 0.1)

        min_t = deg_to_tenths(hw.min_deg)
        max_t = deg_to_tenths(hw.max_deg)
        if min_t > max_t:
            min_t, max_t = max_t, min_t
        neu_t = clamp_int(deg_to_tenths(hw.neutral_deg), min_t, max_t)
        rel_t = clamp_int(deg_to_tenths(hw.release_deg), 0, neu_t)
        fw_min_t = min(min_t, rel_t)

        # Active bench test overrides normal telemetry (unless released)
        if not relaxed:
            test_out = self._update_active_test(hw, profile, now_t)
            if test_out is not None:
                return test_out

        # Harness Release (manual keybind/button) ramps smoothly to release_deg;
        # DCS paused/waiting ramps smoothly to flight min_deg.
        if relaxed or frame is None or frame.paused:
            target_t = float(rel_t if relaxed else min_t)
            ramp_step = max(2.0, hw.max_speed_deg_s * 10.0 * dt * 0.55)
            self._last_left_tenths = self._move_toward(self._last_left_tenths, target_t, ramp_step)
            self._last_right_tenths = self._move_toward(self._last_right_tenths, target_t, ramp_step)
            self._last_vib_source = "none"
            if relaxed:
                self._was_released = True
                self._reengage_blend = 0.0
            return MixerOutput(
                left_tenths=clamp_int(round(self._last_left_tenths), fw_min_t, max_t),
                right_tenths=clamp_int(round(self._last_right_tenths), fw_min_t, max_t),
                active_vib_source="none",
                ground_blend=self._ground_blend,
            )

        # Smoothly blend back in over ~0.35s when re-engaging from Harness Release
        if self._was_released:
            self._reengage_blend = min(1.0, self._reengage_blend + dt / 0.35)
            if self._reengage_blend >= 1.0:
                self._was_released = False

        # Smooth Ground <-> Air crossfade (~250 ms)
        target_ground = 1.0 if frame.on_ground else 0.0
        self._ground_blend = self._move_toward(self._ground_blend, target_ground, 4.0 * dt)

        # Trigger one-shot impulse envelopes
        if profile.ground.enabled and frame.touchdown_sink_ms > 0.0:
            strength = clamp_float(
                frame.touchdown_sink_ms / max(0.5, profile.ground.touchdown_max_sink_ms),
                0.0,
                1.0,
            )
            self._touchdown_amp = strength * profile.ground.touchdown_gain
            self._touchdown_age = 0.0

        if profile.weapons.ordnance_thump_enabled and frame.ordnance_released:
            self._ordnance_amp = profile.weapons.ordnance_thump_gain
            self._ordnance_age = 0.0

        self._touchdown_age += dt
        self._ordnance_age += dt

        touchdown_cue = (
            self._touchdown_amp * math.exp(-self._touchdown_age / 0.11)
            if self._touchdown_age < 0.65
            else 0.0
        )
        ordnance_cue = (
            self._ordnance_amp * math.exp(-self._ordnance_age / 0.08)
            if self._ordnance_age < 0.45
            else 0.0
        )
        gunfire_cue = (
            profile.weapons.gunfire_recoil_gain
            if (profile.weapons.gunfire_enabled and frame.gunfire)
            else 0.0
        )

        # Core continuous axes
        vg_norm = self._compute_vertical_g(frame.ay_g, profile, dt)
        # Attenuate vertical-G pull slightly while parked/rolling on ground so runway bumps don't feel like 3G pulls
        vg_effective = vg_norm * lerp(1.0, 0.35, self._ground_blend)

        diff_norm = self._compute_roll_slip(frame, profile, dt)
        surge_norm = self._compute_surge(frame, profile, dt)

        common = vg_effective + surge_norm + touchdown_cue + gunfire_cue + ordnance_cue

        if profile.roll_slip.tighten_only:
            left_raw = common + max(0.0, diff_norm)
            right_raw = common + max(0.0, -diff_norm)
        else:
            left_raw = common + diff_norm
            right_raw = common - diff_norm

        left_norm = soft_limit(left_raw * profile.master_gain, profile.soft_limiter_threshold)
        right_norm = soft_limit(right_raw * profile.master_gain, profile.soft_limiter_threshold)

        lf, la, rf, ra, vib_src, buffet_intensity = self._compute_vibration(frame, profile)

        protect = profile.aoa_buffet.headroom_protection
        left_tenths = self._norm_to_tenths(left_norm, min_t, neu_t, max_t, la, protect)
        right_tenths = self._norm_to_tenths(right_norm, min_t, neu_t, max_t, ra, protect)

        if self._reengage_blend < 1.0:
            left_tenths = clamp_int(
                round(lerp(self._last_left_tenths, float(left_tenths), self._reengage_blend)),
                fw_min_t,
                max_t,
            )
            right_tenths = clamp_int(
                round(lerp(self._last_right_tenths, float(right_tenths), self._reengage_blend)),
                fw_min_t,
                max_t,
            )

        self._last_left_tenths = float(left_tenths)
        self._last_right_tenths = float(right_tenths)

        return MixerOutput(
            left_tenths=left_tenths,
            right_tenths=right_tenths,
            left_vib_freq_hz=lf,
            left_vib_amp_deg=la,
            right_vib_freq_hz=rf,
            right_vib_amp_deg=ra,
            active_vib_source=vib_src,
            ground_blend=self._ground_blend,
            buffet_intensity=buffet_intensity,
            vertical_g_norm=vg_effective,
            differential_norm=diff_norm,
            surge_norm=surge_norm,
            cue_breakdown={
                "vertical_g": round(vg_effective, 3),
                "surge": round(surge_norm, 3),
                "roll_slip": round(diff_norm, 3),
                "touchdown": round(touchdown_cue, 3),
                "gunfire": round(gunfire_cue, 3),
                "ordnance": round(ordnance_cue, 3),
            },
        )

    @staticmethod
    def _move_toward(current: float, target: float, max_step: float) -> float:
        diff = target - current
        if diff > max_step:
            return current + max_step
        if diff < -max_step:
            return current - max_step
        return target
