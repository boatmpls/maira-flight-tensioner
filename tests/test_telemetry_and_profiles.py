"""Tests for DCS UDP telemetry parsing, profile auto-matching, Export.lua installer, and API."""

import json
from pathlib import Path

from fastapi.testclient import TestClient

from flight_tensioner.app import create_app
from flight_tensioner.dcs_installer import (
    EXPORT_SCRIPT_NAME,
    install_dcs_hook,
    uninstall_dcs_hook,
)
from flight_tensioner.profiles import ProfileManager
from flight_tensioner.telemetry import TelemetryParser


def test_telemetry_parser_pause_touchdown_gunfire_and_ordnance():
    parser = TelemetryParser()

    # Airborne descending at -3.2 m/s with 1800 shells and 2 bombs
    pkt1 = json.dumps({
        "model": "P-51D-30-NA", "t": 100.0, "ax": 0.0, "ay": 1.0, "az": 0.0,
        "aoa": 7.0, "ias": 95.0, "tas": 96.0, "vv": -3.2, "agl": 4.0,
        "wow_l": 0.0, "wow_r": 0.0, "wow_n": 0.0, "gear": 1.0,
        "shells": 1800, "stations": 2, "gun_trig": 0,
    })
    f1 = parser.parse_packet(pkt1, now_monotonic=1.00)
    assert f1 is not None
    assert not f1.on_ground
    assert not f1.gunfire
    assert not f1.paused

    # Fire guns (shells drop) + drop bomb (stations drop)
    pkt2 = json.dumps({
        "model": "P-51D-30-NA", "t": 100.05, "ax": -0.1, "ay": 1.0, "az": 0.0,
        "aoa": 7.0, "ias": 92.0, "tas": 93.0, "vv": -3.0, "agl": 2.0,
        "wow_l": 0.0, "wow_r": 0.0, "wow_n": 0.0, "gear": 1.0,
        "shells": 1794, "stations": 1, "gun_trig": 0,
    })
    f2 = parser.parse_packet(pkt2, now_monotonic=1.05)
    assert f2.gunfire is True
    assert f2.ordnance_released is True

    # Touchdown (left/right struts compress)
    pkt3 = json.dumps({
        "model": "P-51D-30-NA", "t": 100.10, "ax": -0.3, "ay": 1.4, "az": 0.0,
        "aoa": 9.0, "ias": 88.0, "tas": 88.0, "vv": -0.2, "agl": 0.5,
        "wow_l": 0.35, "wow_r": 0.32, "wow_n": 0.0, "gear": 1.0,
        "shells": 1794, "stations": 1, "gun_trig": 0,
    })
    f3 = parser.parse_packet(pkt3, now_monotonic=1.10)
    assert f3.on_ground is True
    assert f3.touchdown_sink_ms >= 3.0

    # Sim time frozen for >0.25s -> paused detected
    f4 = parser.parse_packet(pkt3, now_monotonic=1.50)
    assert f4.paused is True


def test_profile_auto_matching():
    root = Path(__file__).resolve().parent.parent
    pm = ProfileManager(root)

    assert pm.match_aircraft("P-51D-30-NA").id == "p51d_mustang"
    assert pm.match_aircraft("TF-51D").id == "p51d_mustang"
    assert pm.match_aircraft("P-47D-30").id == "p47d_thunderbolt"
    assert pm.match_aircraft("P-47D-40").id == "p47d_thunderbolt"
    assert pm.match_aircraft("SpitfireLFMkIX").id == "default_warbird"


def test_dcs_export_installer_preserves_existing_hooks(tmp_path: Path):
    src_lua = Path(__file__).resolve().parent.parent / "dcs" / EXPORT_SCRIPT_NAME
    dcs_dir = tmp_path / "DCS"
    scripts_dir = dcs_dir / "Scripts"
    scripts_dir.mkdir(parents=True)
    export_lua = scripts_dir / "Export.lua"
    existing_line = "pcall(function() dofile([[Scripts\\SimHub.lua]]) end)\n"
    export_lua.write_text(existing_line, encoding="utf-8")

    res = install_dcs_hook(dcs_dir, src_lua)
    assert res["installed"] is True
    assert res["backup_path"] is not None
    assert (scripts_dir / EXPORT_SCRIPT_NAME).exists()

    content = export_lua.read_text(encoding="utf-8")
    assert existing_line.strip() in content
    assert EXPORT_SCRIPT_NAME in content

    # Re-running install must be idempotent (no duplicate lines)
    install_dcs_hook(dcs_dir, src_lua)
    content2 = export_lua.read_text(encoding="utf-8")
    assert content2.count(EXPORT_SCRIPT_NAME) == 1

    # Uninstall restores clean Export.lua without touching SimHub
    uninstall_dcs_hook(dcs_dir)
    content3 = export_lua.read_text(encoding="utf-8")
    assert existing_line.strip() in content3
    assert EXPORT_SCRIPT_NAME not in content3
    assert not (scripts_dir / EXPORT_SCRIPT_NAME).exists()


def test_fastapi_endpoints_and_sandbox_smoke(tmp_path: Path):
    # Copy presets into isolated tmp_path so tests never mutate user config
    src_profiles = Path(__file__).resolve().parent.parent / "profiles"
    dst_profiles = tmp_path / "profiles"
    dst_profiles.mkdir()
    for f in src_profiles.glob("*.json"):
        (dst_profiles / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")

    app = create_app(base_dir=tmp_path, mock_serial=True)
    with TestClient(app) as client:
        r = client.get("/")
        assert r.status_code == 200
        assert "MAIRA FlightTensioner" in r.text

        state = client.get("/api/state").json()
        assert state["active_profile"]["id"] == "p51d_mustang"

        # Enable sandbox at 5G + stall buffet
        sb = client.put("/api/sandbox", json={
            "enabled": True, "ay_g": 5.0, "ax_g": 0.0, "az_g": 0.0,
            "aoa_deg": 14.5, "ias_kts": 210.0, "roll_rate_deg_s": 0.0,
            "slip": 0.0, "on_ground": False, "rpm_pct": 85.0, "gunfire": False,
        })
        assert sb.status_code == 200

        # Toggle relax
        rel = client.post("/api/relax", json={"relaxed": True})
        assert rel.json()["relaxed"] is True

        # Clone a custom Spitfire profile
        cl = client.post("/api/profiles/clone", json={
            "source_id": "default_warbird",
            "new_name": "Spitfire LF Mk IX",
            "auto_match_patterns": ["Spitfire"],
        })
        assert cl.status_code == 200
        assert cl.json()["profile"]["name"] == "Spitfire LF Mk IX"

        # Configure cross-device modifier + trigger via PUT /api/hardware
        hw = dict(state["config"]["hardware"])
        hw["release_modifier"] = "joy:0:231d:0122:btn:4"
        hw["release_modifier_label"] = "VKBSim Gunfighter Btn 4"
        hw["release_keybind"] = "joy:3:04d8:e79e:btn:2"
        hw["release_keybind_label"] = "Gear-Falcon BB9 Btn 2"
        upd = client.put("/api/hardware", json=hw)
        assert upd.status_code == 200
        assert upd.json()["hardware"]["release_modifier"] == "joy:0:231d:0122:btn:4"

        # Verify snapshot exposes modifier fields & live held flag
        st2 = client.get("/api/state").json()
        assert st2["snapshot"]["hardware"]["release_modifier"] == "joy:0:231d:0122:btn:4"
        assert st2["snapshot"]["hardware"]["modifier_held"] is False

        # Duplicate modifier == trigger is cleared cleanly
        hw_dup = dict(hw)
        hw_dup["release_modifier"] = hw_dup["release_keybind"]
        upd_dup = client.put("/api/hardware", json=hw_dup)
        assert upd_dup.json()["hardware"]["release_modifier"] == ""

        # Clear modifier specifically without wiping trigger
        client.put("/api/hardware", json=hw)
        clr = client.post("/api/hotkeys/clear", json={"target": "modifier"})
        assert clr.status_code == 200
        assert clr.json()["hardware"]["release_modifier"] == ""
        assert clr.json()["hardware"]["release_keybind"] == "joy:3:04d8:e79e:btn:2"
