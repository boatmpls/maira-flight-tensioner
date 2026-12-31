"""Tests for Harness Release global keyboard & HOTAS cross-device modifier manager."""

from flight_tensioner.hotkeys import (
    JoyBinding,
    ReleaseHotkeyManager,
    format_binding_label,
    make_joy_binding_code,
    parse_joy_binding,
    parse_keyboard_combo,
    pov_value_to_dir,
)


def test_binding_parsers_and_labels():
    assert parse_joy_binding("joy:0:btn:5") == JoyBinding(slot_id=0, kind="btn", button=5)
    assert parse_joy_binding("joy:0:231d:0122:btn:4") == JoyBinding(
        slot_id=0, vid=0x231D, pid=0x0122, kind="btn", button=4
    )
    assert parse_joy_binding("joy:2:04d8:e79e:pov:up") == JoyBinding(
        slot_id=2, vid=0x04D8, pid=0xE79E, kind="pov", pov_dir="up"
    )
    assert parse_joy_binding("f12") is None

    code = make_joy_binding_code(0, 0x231D, 0x0122, "btn", button=4)
    assert code == "joy:0:231d:0122:btn:4"
    assert format_binding_label(code, device_name="VKBSim Gunfighter") == "VKBSim Gunfighter Btn 4"
    assert format_binding_label("joy:1:btn:12") == "Joy #2 Btn 12"
    assert format_binding_label("joy:0:pov:left", device_name="VKB") == "VKB POV LEFT"
    assert format_binding_label("ctrl+shift+r") == "CTRL + SHIFT + R"

    assert pov_value_to_dir(0) == "up"
    assert pov_value_to_dir(9000) == "right"
    assert pov_value_to_dir(18000) == "down"
    assert pov_value_to_dir(27000) == "left"
    assert pov_value_to_dir(0xFFFF) == ""

    mods, main = parse_keyboard_combo("ctrl+shift+r")
    assert mods == {"ctrl", "shift"}
    assert main == "r"


def test_toggle_mode_debounces_held_key_repeats():
    state = {"released": False}
    mgr = ReleaseHotkeyManager(
        get_released=lambda: state["released"],
        set_released=lambda v: state.__setitem__("released", v),
        enable_os_hooks=False,
    )
    mgr.configure("f12", "toggle")

    mgr.handle_input_state(True)
    assert state["released"] is True
    mgr.handle_input_state(True)
    mgr.handle_input_state(True)
    assert state["released"] is True

    mgr.handle_input_state(False)
    assert state["released"] is True

    mgr.handle_input_state(True)
    assert state["released"] is False


def test_hold_mode_releases_only_while_held():
    state = {"released": False}
    mgr = ReleaseHotkeyManager(
        get_released=lambda: state["released"],
        set_released=lambda v: state.__setitem__("released", v),
        enable_os_hooks=False,
    )
    mgr.configure("joy:0:btn:3", "hold")

    mgr.handle_input_state(True)
    assert state["released"] is True
    mgr.handle_input_state(True)
    assert state["released"] is True
    mgr.handle_input_state(False)
    assert state["released"] is False


def test_cross_device_modifier_toggle_order_and_live_held():
    """Hold VKB HOTAS modifier + press Gear-Falcon BB9 trigger in Toggle mode."""
    state = {"released": False}
    mgr = ReleaseHotkeyManager(
        get_released=lambda: state["released"],
        set_released=lambda v: state.__setitem__("released", v),
        enable_os_hooks=False,
    )
    mgr.configure(
        binding="joy:3:04d8:e79e:btn:2",
        mode="toggle",
        modifier="joy:0:231d:0122:btn:4",
    )

    # Pressing trigger ALONE must NOT toggle
    mgr.evaluate_state(mod_down=False, trig_down=True)
    assert state["released"] is False
    assert mgr.is_modifier_held is False

    # Pressing modifier AFTER trigger is already held must NOT false-fire!
    mgr.evaluate_state(mod_down=True, trig_down=True)
    assert state["released"] is False
    assert mgr.is_modifier_held is True

    # Release both
    mgr.evaluate_state(mod_down=False, trig_down=False)
    assert mgr.is_modifier_held is False

    # Proper DCS order: hold modifier first, then press trigger -> toggles ON
    mgr.evaluate_state(mod_down=True, trig_down=False)
    assert mgr.is_modifier_held is True
    assert state["released"] is False
    mgr.evaluate_state(mod_down=True, trig_down=True)
    assert state["released"] is True

    # Letting go of both keeps harness released
    mgr.evaluate_state(mod_down=False, trig_down=False)
    assert state["released"] is True

    # Hold modifier + press trigger again -> toggles OFF
    mgr.evaluate_state(mod_down=True, trig_down=False)
    mgr.evaluate_state(mod_down=True, trig_down=True)
    assert state["released"] is False


def test_cross_device_modifier_hold_mode():
    """Hold HOTAS modifier + press trigger in Hold mode stays released until trigger lets go."""
    state = {"released": False}
    mgr = ReleaseHotkeyManager(
        get_released=lambda: state["released"],
        set_released=lambda v: state.__setitem__("released", v),
        enable_os_hooks=False,
    )
    mgr.configure(
        binding="joy:3:04d8:e79e:btn:2",
        mode="hold",
        modifier="joy:0:231d:0122:btn:4",
    )

    # Trigger alone does nothing
    mgr.evaluate_state(mod_down=False, trig_down=True)
    assert state["released"] is False
    mgr.evaluate_state(mod_down=False, trig_down=False)

    # Hold modifier + press trigger -> releases
    mgr.evaluate_state(mod_down=True, trig_down=False)
    mgr.evaluate_state(mod_down=True, trig_down=True)
    assert state["released"] is True

    # Letting go of modifier while keeping trigger held keeps harness released
    mgr.evaluate_state(mod_down=False, trig_down=True)
    assert state["released"] is True

    # Letting go of trigger re-engages harness
    mgr.evaluate_state(mod_down=False, trig_down=False)
    assert state["released"] is False
