"""Tests for the 100 Hz 5-layer flight-sim mixer."""

from pathlib import Path

from flight_tensioner.mixer import FlightTensionMixer
from flight_tensioner.models import (
    AirframeProfile,
    HardwareConfig,
    TelemetryFrame,
    VerticalGMode,
)
from flight_tensioner.profiles import ProfileManager


def _load_profile(profile_id: str) -> AirframeProfile:
    root = Path(__file__).resolve().parent.parent
    pm = ProfileManager(root)
    return pm.profiles[profile_id].model_copy(deep=True)


def _run_ticks(mixer, frame, profile, hw, n=40, dt=0.01):
    out = None
    for i in range(n):
        f = frame
        # Only deliver one-shot events on first tick
        if i > 0 and (frame.touchdown_sink_ms > 0 or frame.ordnance_released):
            f = TelemetryFrame(**frame.__dict__)
            f.touchdown_sink_ms = 0.0
            f.ordnance_released = False
        out = mixer.step(f, profile, hw, dt=dt, now=10.0 + i * dt)
    return out


def test_level_1g_flight_maps_to_neutral_in_all_three_modes():
    hw = HardwareConfig(min_deg=60, neutral_deg=90, max_deg=120)
    frame = TelemetryFrame(ay_g=1.0, ias_kts=220.0, aoa_deg=2.0, on_ground=False)

    for mode in VerticalGMode:
        profile = _load_profile("p51d_mustang")
        profile.vertical_g.mode = mode
        mixer = FlightTensionMixer()
        out = _run_ticks(mixer, frame, profile, hw, n=60)
        assert out.left_tenths == 900
        assert out.right_tenths == 900
        assert out.left_vib_freq_hz == 0


def test_vertical_g_three_modes_behave_distinctly():
    hw = HardwareConfig(min_deg=60, neutral_deg=90, max_deg=120)
    pull_4g = TelemetryFrame(ay_g=4.5, ias_kts=260.0, aoa_deg=6.0)
    neg_1g = TelemetryFrame(ay_g=-1.0, ias_kts=240.0, aoa_deg=-2.0)

    # Mode 1: +G tightens (>900), <1G relaxes (<900)
    p1 = _load_profile("p51d_mustang")
    p1.vertical_g.mode = VerticalGMode.POS_TIGHTEN_NEG_RELAX
    m1 = FlightTensionMixer()
    out_pos = _run_ticks(m1, pull_4g, p1, hw, n=80)
    out_neg = _run_ticks(m1, neg_1g, p1, hw, n=80)
    assert out_pos.left_tenths > 1050
    assert out_neg.left_tenths < 800

    # Mode 2: Both +G and negative G (<0G) tighten (>900)
    p2 = _load_profile("p51d_mustang")
    p2.vertical_g.mode = VerticalGMode.BOTH_TIGHTEN
    m2 = FlightTensionMixer()
    out_pos2 = _run_ticks(m2, pull_4g, p2, hw, n=80)
    out_neg2 = _run_ticks(m2, neg_1g, p2, hw, n=80)
    assert out_pos2.left_tenths > 1050
    assert out_neg2.left_tenths > 960

    # Mode 3: Negative G tightens (>900), +G relaxes slightly (<900)
    p3 = _load_profile("p51d_mustang")
    p3.vertical_g.mode = VerticalGMode.NEG_TIGHTEN_ONLY
    m3 = FlightTensionMixer()
    out_pos3 = _run_ticks(m3, pull_4g, p3, hw, n=80)
    out_neg3 = _run_ticks(m3, neg_1g, p3, hw, n=80)
    assert out_pos3.left_tenths < 900
    assert out_neg3.left_tenths > 1000


def test_roll_and_slip_differential_tighten_only_vs_push_pull():
    hw = HardwareConfig(min_deg=60, neutral_deg=90, max_deg=120)
    frame = TelemetryFrame(ay_g=1.0, ias_kts=220.0, roll_rate_deg_s=120.0, slip=0.5)

    p = _load_profile("p51d_mustang")
    p.roll_slip.tighten_only = True
    m = FlightTensionMixer()
    out_to = _run_ticks(m, frame, p, hw, n=80)
    assert out_to.left_tenths > 920
    assert out_to.right_tenths == 900  # opposite strap holds at neutral

    p.roll_slip.tighten_only = False
    m2 = FlightTensionMixer()
    out_pp = _run_ticks(m2, frame, p, hw, n=80)
    assert out_pp.left_tenths > 920
    assert out_pp.right_tenths < 880


def test_aoa_stall_buffet_airframe_thresholds_and_headroom_protection():
    hw = HardwareConfig(min_deg=60, neutral_deg=90, max_deg=120)
    p51 = _load_profile("p51d_mustang")
    p47 = _load_profile("p47d_thunderbolt")

    # At 12.5 deg AoA and 180 kts: P-51D (onset 11.5) is buffeting, P-47D (onset 13.5) is not yet!
    frame_125 = TelemetryFrame(ay_g=4.0, ias_kts=180.0, aoa_deg=12.5, on_ground=False)
    out_p51 = _run_ticks(FlightTensionMixer(), frame_125, p51, hw, n=20)
    out_p47 = _run_ticks(FlightTensionMixer(), frame_125, p47, hw, n=20)
    assert out_p51.active_vib_source == "aoa_buffet"
    assert out_p51.left_vib_freq_hz >= p51.aoa_buffet.min_freq_hz
    assert out_p47.active_vib_source == "none"

    # Below IAS gate (30 kts) or on ground -> no stall buffet
    frame_slow = TelemetryFrame(ay_g=1.0, ias_kts=30.0, aoa_deg=16.0, on_ground=False)
    assert _run_ticks(FlightTensionMixer(), frame_slow, p51, hw, n=10).active_vib_source == "none"

    # Headroom protection: pulling 6.5G + deep stall buffet must reserve half-amplitude below 1200
    frame_hard = TelemetryFrame(ay_g=6.5, ias_kts=220.0, aoa_deg=16.0, on_ground=False)
    out_hard = _run_ticks(FlightTensionMixer(), frame_hard, p51, hw, n=60)
    assert out_hard.active_vib_source == "aoa_buffet"
    assert out_hard.left_vib_amp_deg == p51.aoa_buffet.max_amp_deg
    assert out_hard.left_tenths <= 1200 - (out_hard.left_vib_amp_deg * 5)


def test_gunfire_overrides_buffet_and_touchdown_creates_impulse():
    hw = HardwareConfig(min_deg=60, neutral_deg=90, max_deg=120)
    p47 = _load_profile("p47d_thunderbolt")

    # Gunfire takes priority over AoA buffet
    frame_gun = TelemetryFrame(ay_g=3.0, ias_kts=220.0, aoa_deg=17.0, gunfire=True)
    out_gun = _run_ticks(FlightTensionMixer(), frame_gun, p47, hw, n=10)
    assert out_gun.active_vib_source == "gunfire"
    assert out_gun.left_vib_freq_hz == p47.weapons.gunfire_freq_hz
    assert out_gun.left_vib_amp_deg == p47.weapons.gunfire_amp_deg

    # Touchdown impulse spikes above neutral then decays
    m = FlightTensionMixer()
    td_frame = TelemetryFrame(ay_g=1.0, ias_kts=85.0, tas_kts=85.0, on_ground=True, touchdown_sink_ms=3.5)
    out_peak = m.step(td_frame, p47, hw, dt=0.01, now=1.0)
    assert out_peak.left_tenths > 950
    assert out_peak.active_vib_source == "runway"


def test_pause_and_relax_ramps_to_min_and_kills_vibration():
    hw = HardwareConfig(min_deg=60, neutral_deg=90, max_deg=120, release_deg=30)
    p51 = _load_profile("p51d_mustang")
    m = FlightTensionMixer()
    _run_ticks(m, TelemetryFrame(ay_g=5.0, ias_kts=220.0, aoa_deg=15.0), p51, hw, n=50)

    # DCS paused ramps smoothly to flight MinAngle (60 deg = 600)
    paused = TelemetryFrame(ay_g=5.0, ias_kts=220.0, aoa_deg=15.0, paused=True)
    out = _run_ticks(m, paused, p51, hw, n=150)
    assert out.left_tenths == 600
    assert out.right_tenths == 600
    assert out.left_vib_freq_hz == 0
    assert out.right_vib_freq_hz == 0

    # Manual Harness Release ramps all the way down to release_deg (30 deg = 300)
    active = TelemetryFrame(ay_g=1.0, ias_kts=220.0, aoa_deg=2.0)
    out_rel = None
    for i in range(150):
        out_rel = m.step(active, p51, hw, dt=0.01, relaxed=True, now=20.0 + i * 0.01)
    assert out_rel.left_tenths == 300
    assert out_rel.right_tenths == 300

    # Re-engaging blends smoothly rather than jumping straight to 900 on tick 1
    out_tick1 = m.step(active, p51, hw, dt=0.01, relaxed=False, now=25.0)
    assert 300 < out_tick1.left_tenths < 500
    out_settled = _run_ticks(m, active, p51, hw, n=80)
    assert out_settled.left_tenths == 900
