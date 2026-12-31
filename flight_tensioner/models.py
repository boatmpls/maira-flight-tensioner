"""Data models and configuration schemas for MAIRA FlightTensioner."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional

from pydantic import BaseModel, Field


class VerticalGMode(str, Enum):
    """How vertical load factor (Ny, 1G = level flight) maps to belt tension."""

    POS_TIGHTEN_NEG_RELAX = "pos_tighten_neg_relax"
    BOTH_TIGHTEN = "both_tighten"
    NEG_TIGHTEN_ONLY = "neg_tighten_only"


class HardwareConfig(BaseModel):
    """MAIRA SBT Arduino Nano calibration and connection settings.

    Pre-seeded with the user's MAIRA Settings.xml calibration (60/90/120 deg, 180 deg/s).
    """

    min_deg: float = Field(default=60.0, ge=0.0, le=180.0)
    neutral_deg: float = Field(default=90.0, ge=0.0, le=180.0)
    max_deg: float = Field(default=120.0, ge=0.0, le=180.0)
    release_deg: float = Field(default=40.0, ge=0.0, le=180.0, description="Target angle when Harness Release is active (can be below flight min_deg for extra slack)")
    release_modifier: str = Field(default="", description="Optional modifier held before pressing release_keybind (HOTAS button or keyboard key)")
    release_modifier_label: str = Field(default="", description="Human-readable label for the bound modifier")
    release_keybind: str = Field(default="", description="Global keyboard combo (e.g. 'f12', 'ctrl+shift+r') or HOTAS/box button")
    release_keybind_label: str = Field(default="", description="Human-readable label for the bound key or HOTAS button")
    release_mode: str = Field(default="toggle", description="'toggle' or 'hold'")
    max_speed_deg_s: int = Field(default=180, ge=5, le=500)
    inverted_arms: bool = Field(default=False)
    com_port: str = Field(default="", description="Empty = auto-discover MAIRA SBT")
    auto_connect: bool = Field(default=True)
    udp_port: int = Field(default=29765, ge=1024, le=65535)
    bind_lan: bool = Field(default=False)


class VerticalGConfig(BaseModel):
    enabled: bool = True
    mode: VerticalGMode = VerticalGMode.POS_TIGHTEN_NEG_RELAX
    pos_max_g: float = Field(default=6.0, ge=1.5, le=12.0)
    neg_max_g: float = Field(default=-1.5, ge=-6.0, le=0.8)
    pos_gain: float = Field(default=0.85, ge=0.0, le=1.5)
    neg_gain: float = Field(default=0.70, ge=0.0, le=1.5)
    deadzone_g: float = Field(default=0.12, ge=0.0, le=1.0)
    curve: float = Field(default=0.20, ge=-1.0, le=1.0)
    smoothing: float = Field(default=0.12, ge=0.0, le=0.95)


class RollSlipConfig(BaseModel):
    enabled: bool = True
    roll_gain: float = Field(default=0.28, ge=0.0, le=1.0)
    roll_max_deg_s: float = Field(default=140.0, ge=20.0, le=400.0)
    roll_invert: bool = False
    slip_gain: float = Field(default=0.25, ge=0.0, le=1.0)
    slip_max_g: float = Field(default=0.6, ge=0.1, le=3.0)
    slip_invert: bool = False
    tighten_only: bool = True
    deadzone: float = Field(default=0.06, ge=0.0, le=0.5)
    smoothing: float = Field(default=0.18, ge=0.0, le=0.95)


class AirSurgeConfig(BaseModel):
    enabled: bool = True
    gain: float = Field(default=0.22, ge=0.0, le=1.0)
    max_g: float = Field(default=0.8, ge=0.2, le=4.0)
    invert: bool = False
    deadzone_g: float = Field(default=0.04, ge=0.0, le=0.5)
    smoothing: float = Field(default=0.20, ge=0.0, le=0.95)


class GroundConfig(BaseModel):
    enabled: bool = True
    braking_gain: float = Field(default=0.75, ge=0.0, le=1.5)
    braking_max_g: float = Field(default=1.2, ge=0.3, le=4.0)
    braking_invert: bool = False
    touchdown_gain: float = Field(default=0.65, ge=0.0, le=1.5)
    touchdown_max_sink_ms: float = Field(default=4.5, ge=1.0, le=12.0)
    runway_rumble_enabled: bool = True
    runway_rumble_max_amp_deg: int = Field(default=3, ge=0, le=15)
    runway_rumble_min_freq_hz: int = Field(default=6, ge=1, le=30)
    runway_rumble_max_freq_hz: int = Field(default=18, ge=2, le=40)
    runway_rumble_max_kts: float = Field(default=95.0, ge=20.0, le=200.0)


class AoABuffetConfig(BaseModel):
    enabled: bool = True
    onset_deg: float = Field(default=12.0, ge=4.0, le=30.0)
    max_deg: float = Field(default=16.5, ge=6.0, le=35.0)
    min_ias_kts: float = Field(default=45.0, ge=10.0, le=150.0)
    min_freq_hz: int = Field(default=10, ge=2, le=40)
    max_freq_hz: int = Field(default=20, ge=4, le=45)
    min_amp_deg: int = Field(default=1, ge=1, le=20)
    max_amp_deg: int = Field(default=5, ge=1, le=30)
    slip_asymmetry_gain: float = Field(default=0.45, ge=0.0, le=1.0)
    headroom_protection: bool = True


class WeaponsConfig(BaseModel):
    gunfire_enabled: bool = True
    gunfire_recoil_gain: float = Field(default=0.18, ge=0.0, le=0.8)
    gunfire_freq_hz: int = Field(default=18, ge=5, le=40)
    gunfire_amp_deg: int = Field(default=3, ge=0, le=20)
    ordnance_thump_enabled: bool = True
    ordnance_thump_gain: float = Field(default=0.35, ge=0.0, le=1.0)


class EngineConfig(BaseModel):
    enabled: bool = True
    max_amp_deg: int = Field(default=1, ge=0, le=10)
    idle_freq_hz: int = Field(default=9, ge=3, le=30)
    ground_only: bool = True
    max_rpm_pct: float = Field(default=55.0, ge=10.0, le=100.0)


class AirframeProfile(BaseModel):
    id: str
    name: str
    description: str = ""
    auto_match_patterns: List[str] = Field(default_factory=list)
    master_gain: float = Field(default=1.0, ge=0.0, le=1.5)
    soft_limiter_threshold: float = Field(default=0.85, ge=0.5, le=1.0)
    vertical_g: VerticalGConfig = Field(default_factory=VerticalGConfig)
    roll_slip: RollSlipConfig = Field(default_factory=RollSlipConfig)
    air_surge: AirSurgeConfig = Field(default_factory=AirSurgeConfig)
    ground: GroundConfig = Field(default_factory=GroundConfig)
    aoa_buffet: AoABuffetConfig = Field(default_factory=AoABuffetConfig)
    weapons: WeaponsConfig = Field(default_factory=WeaponsConfig)
    engine: EngineConfig = Field(default_factory=EngineConfig)


class AppConfig(BaseModel):
    hardware: HardwareConfig = Field(default_factory=HardwareConfig)
    active_profile_id: str = "p51d_mustang"
    auto_switch_profile: bool = True
    relaxed_mode: bool = False


class SandboxState(BaseModel):
    enabled: bool = False
    ay_g: float = Field(default=1.0, ge=-3.0, le=9.0)
    ax_g: float = Field(default=0.0, ge=-3.0, le=3.0)
    az_g: float = Field(default=0.0, ge=-3.0, le=3.0)
    aoa_deg: float = Field(default=2.0, ge=-10.0, le=30.0)
    ias_kts: float = Field(default=220.0, ge=0.0, le=500.0)
    roll_rate_deg_s: float = Field(default=0.0, ge=-300.0, le=300.0)
    slip: float = Field(default=0.0, ge=-1.0, le=1.0)
    on_ground: bool = False
    rpm_pct: float = Field(default=75.0, ge=0.0, le=120.0)
    gunfire: bool = False


@dataclass
class TelemetryFrame:
    """Normalized DCS World telemetry snapshot."""

    timestamp_monotonic: float = 0.0
    sim_time: float = 0.0
    model: str = ""
    ax_g: float = 0.0  # Longitudinal (+ forward accel, - braking/decel)
    ay_g: float = 1.0  # Normal/Vertical (+1.0 = 1G level flight)
    az_g: float = 0.0  # Lateral (+ right / - left)
    aoa_deg: float = 0.0
    ias_kts: float = 0.0
    tas_kts: float = 0.0
    vv_ms: float = 0.0
    agl_m: float = 0.0
    pitch_deg: float = 0.0
    bank_deg: float = 0.0
    roll_rate_deg_s: float = 0.0
    pitch_rate_deg_s: float = 0.0
    yaw_rate_deg_s: float = 0.0
    slip: float = 0.0
    on_ground: bool = False
    gear: float = 0.0
    flaps: float = 0.0
    speedbrake: float = 0.0
    rpm_pct: float = 0.0
    gunfire: bool = False
    ordnance_released: bool = False
    touchdown_sink_ms: float = 0.0
    paused: bool = False
    source: str = "none"  # "dcs", "sandbox", "none"


@dataclass
class MixerOutput:
    """Computed target command for MAIRA SBT hardware."""

    left_tenths: int = 600
    right_tenths: int = 600
    left_vib_freq_hz: int = 0
    left_vib_amp_deg: int = 0
    right_vib_freq_hz: int = 0
    right_vib_amp_deg: int = 0
    active_vib_source: str = "none"
    ground_blend: float = 0.0
    buffet_intensity: float = 0.0
    vertical_g_norm: float = 0.0
    differential_norm: float = 0.0
    surge_norm: float = 0.0
    cue_breakdown: Dict[str, float] = field(default_factory=dict)
