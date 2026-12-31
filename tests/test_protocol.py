"""Tests for SBT.ino ASCII serial protocol formatting and SbtSerialDriver."""

import re

from flight_tensioner.models import HardwareConfig
from flight_tensioner.serial_driver import (
    SbtSerialDriver,
    format_inverted_arms,
    format_max_position,
    format_max_speed,
    format_min_position,
    format_neutral_position,
    format_set_position,
    format_vibration,
)


def _matches_sbt_lr(cmd: str, prefix: str) -> bool:
    """Validate against SBT.ino parseLR(): prefix + 'L' + 4 digits + 'R' + 4 digits."""
    return re.fullmatch(rf"{prefix}L\d{{4}}R\d{{4}}", cmd) is not None


def test_command_formats_match_sbt_firmware():
    assert format_set_position(900, 1050) == "SL0900R1050"
    assert format_set_position(-50, 2500) == "SL0000R1800"
    assert _matches_sbt_lr(format_min_position(600, 600), "A")
    assert _matches_sbt_lr(format_max_position(1200, 1200), "B")
    assert _matches_sbt_lr(format_neutral_position(900, 900), "N")
    assert format_max_speed(180, 180) == "ML1800R1800"
    assert format_max_speed(1, 999) == "ML0050R5000"
    assert format_inverted_arms(False) == "IL0000R0000"
    assert format_inverted_arms(True) == "IL0001R0001"


def test_vibration_encoding_and_zero_freq_clears_amp():
    assert format_vibration(15, 4, 15, 6) == "EL1504R1506"
    assert format_vibration(0, 5, 20, 3) == "EL0000R2003"
    assert format_vibration(99, 99, -5, 10) == "EL5060R0000"


def test_mock_driver_calibration_and_vibration_deduplication():
    driver = SbtSerialDriver(mock_mode=True)
    hw = HardwareConfig(min_deg=60, neutral_deg=90, max_deg=120, release_deg=35, max_speed_deg_s=180, inverted_arms=False)
    assert driver.connect(hw) is True
    assert driver.is_connected

    # Firmware AL is lowered to min(min_deg, release_deg) = 350 so release works with zero EEPROM writes
    assert driver.mock_log == [
        "AL0350R0350",
        "BL1200R1200",
        "NL0900R0900",
        "ML1800R1800",
        "IL0000R0000",
    ]
    driver.clear_mock_log()

    # When release_deg >= min_deg, firmware AL stays at min_deg
    hw_partial = HardwareConfig(min_deg=60, neutral_deg=90, max_deg=120, release_deg=75, max_speed_deg_s=180, inverted_arms=False)
    driver.send_calibration(hw_partial)
    assert driver.mock_log[0] == "AL0600R0600"
    driver.clear_mock_log()

    # Duplicate vibration commands must be suppressed to preserve SBT.ino sine phase
    driver.send_vibration(14, 3, 14, 3)
    driver.send_vibration(14, 3, 14, 3)
    driver.send_vibration(16, 4, 16, 4)
    driver.send_position(950, 980)

    assert driver.mock_log == [
        "EL1403R1403",
        "EL1604R1604",
        "SL0950R0980",
    ]

    driver.disconnect()
    assert not driver.is_connected
    assert driver.mock_log[-1] == "EL0000R0000"
