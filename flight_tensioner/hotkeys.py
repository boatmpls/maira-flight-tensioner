"""Global keyboard & Windows HOTAS/joystick keybind listener with cross-device modifiers.

Supports:
  - Cross-device Modifier + Trigger combos: hold any button/key on Device A (e.g. VKB HOTAS)
    and press any button/key on Device B (e.g. Gear-Falcon BB9 button box, BU0836X,
    AuthentiKit, same HOTAS, or keyboard).
  - Global keyboard keys and combos via the `keyboard` low-level Windows hook.
  - Global WinMM joystick/HOTAS/button-box buttons (up to 16 devices x 32 buttons + 4-way POV)
    via native Windows `winmm.dll` (`joyGetPosEx` / `joyGetDevCapsW`).
  - Friendly Windows OEM device names via registry lookup + VID/PID slot resilience.
  - Both 'toggle' (press to toggle release) and 'hold' (release while trigger held) modes.
  - Two-slot interactive binding capture that ignores already-latched toggle switches.
"""

from __future__ import annotations

import ctypes
import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, Optional, Set, Tuple

try:
    import keyboard as kb_lib
except ImportError:  # pragma: no cover
    kb_lib = None

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None

logger = logging.getLogger(__name__)

JOY_RETURNPOV = 0x00000040
JOY_RETURNBUTTONS = 0x00000080
JOY_RETURN_BTNS_AND_POV = JOY_RETURNBUTTONS | JOY_RETURNPOV
JOYERR_NOERROR = 0
POV_CENTERED = 0xFFFF

MODIFIER_KEY_NAMES = {"ctrl", "shift", "alt", "windows"}
POV_DIRS = ("up", "right", "down", "left")


class _JOYINFOEX(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint32),
        ("dwFlags", ctypes.c_uint32),
        ("dwXpos", ctypes.c_uint32),
        ("dwYpos", ctypes.c_uint32),
        ("dwZpos", ctypes.c_uint32),
        ("dwRpos", ctypes.c_uint32),
        ("dwUpos", ctypes.c_uint32),
        ("dwVpos", ctypes.c_uint32),
        ("dwButtons", ctypes.c_uint32),
        ("dwButtonNumber", ctypes.c_uint32),
        ("dwPOV", ctypes.c_uint32),
        ("dwReserved1", ctypes.c_uint32),
        ("dwReserved2", ctypes.c_uint32),
    ]


class _JOYCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", ctypes.c_uint16),
        ("wPid", ctypes.c_uint16),
        ("szPname", ctypes.c_wchar * 32),
        ("wXmin", ctypes.c_uint32),
        ("wXmax", ctypes.c_uint32),
        ("wYmin", ctypes.c_uint32),
        ("wYmax", ctypes.c_uint32),
        ("wZmin", ctypes.c_uint32),
        ("wZmax", ctypes.c_uint32),
        ("wNumButtons", ctypes.c_uint32),
        ("wPeriodMin", ctypes.c_uint32),
        ("wPeriodMax", ctypes.c_uint32),
        ("wRmin", ctypes.c_uint32),
        ("wRmax", ctypes.c_uint32),
        ("wUmin", ctypes.c_uint32),
        ("wUmax", ctypes.c_uint32),
        ("wVmin", ctypes.c_uint32),
        ("wVmax", ctypes.c_uint32),
        ("wCaps", ctypes.c_uint32),
        ("wMaxAxes", ctypes.c_uint32),
        ("wNumAxes", ctypes.c_uint32),
        ("wMaxButtons", ctypes.c_uint32),
        ("szRegKey", ctypes.c_wchar * 32),
        ("szOEMVxD", ctypes.c_wchar * 260),
    ]


@dataclass(frozen=True)
class JoyBinding:
    """Parsed joystick button or POV hat binding."""

    slot_id: int
    vid: Optional[int] = None
    pid: Optional[int] = None
    kind: str = "btn"  # "btn" or "pov"
    button: int = 0  # 1..32 when kind == "btn"
    pov_dir: str = ""  # "up"|"right"|"down"|"left" when kind == "pov"


@dataclass
class _JoyDeviceInfo:
    slot_id: int
    vid: int
    pid: int
    name: str


def pov_value_to_dir(dw_pov: int) -> str:
    """Convert WinMM dwPOV (hundredths of a degree, 0..35999) to cardinal direction or ''."""
    if dw_pov == POV_CENTERED or dw_pov >= 36000:
        return ""
    if dw_pov <= 4500 or dw_pov >= 31500:
        return "up"
    if dw_pov <= 13500:
        return "right"
    if dw_pov <= 22500:
        return "down"
    return "left"


def lookup_oem_joystick_name(vid: int, pid: int, fallback: str = "") -> str:
    """Look up the friendly DirectInput/WinMM device name from Windows Registry."""
    if winreg is not None and (vid or pid):
        key_path = (
            r"System\CurrentControlSet\Control\MediaProperties\PrivateProperties"
            rf"\Joystick\OEM\VID_{vid:04X}&PID_{pid:04X}"
        )
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, key_path) as k:
                    val, _ = winreg.QueryValueEx(k, "OEMName")
                    cleaned = str(val).strip()
                    if cleaned:
                        return cleaned
            except OSError:
                continue
    fb = (fallback or "").strip()
    if fb and fb.lower() != "microsoft pc-joystick driver":
        return fb
    return ""


class _WinMMJoystickPoller:
    """Lightweight Windows winmm.dll joystick button & POV reader with VID/PID resolution."""

    def __init__(self) -> None:
        self._winmm = None
        self._num_devs = 0
        self._devices: Dict[int, _JoyDeviceInfo] = {}
        self._last_scan_wall: float = 0.0
        try:
            self._winmm = ctypes.windll.winmm
            self._num_devs = min(16, int(self._winmm.joyGetNumDevs()))
        except Exception:
            self._winmm = None
            self._num_devs = 0

    def refresh_devices(self, force: bool = False) -> Dict[int, _JoyDeviceInfo]:
        now = time.monotonic()
        if not force and (now - self._last_scan_wall) < 2.5 and self._devices:
            return self._devices
        self._last_scan_wall = now
        found: Dict[int, _JoyDeviceInfo] = {}
        if self._winmm is None or self._num_devs <= 0:
            self._devices = found
            return found

        info = _JOYINFOEX()
        info.dwSize = ctypes.sizeof(_JOYINFOEX)
        info.dwFlags = JOY_RETURN_BTNS_AND_POV
        caps = _JOYCAPSW()

        for joy_id in range(self._num_devs):
            if self._winmm.joyGetPosEx(joy_id, ctypes.byref(info)) == JOYERR_NOERROR:
                vid, pid, fallback = 0, 0, ""
                if self._winmm.joyGetDevCapsW(joy_id, ctypes.byref(caps), ctypes.sizeof(_JOYCAPSW)) == JOYERR_NOERROR:
                    vid = int(caps.wMid)
                    pid = int(caps.wPid)
                    fallback = str(caps.szPname or "").strip()
                name = lookup_oem_joystick_name(vid, pid, fallback) or f"Joy #{joy_id + 1}"
                found[joy_id] = _JoyDeviceInfo(slot_id=joy_id, vid=vid, pid=pid, name=name)

        self._devices = found
        return found

    def get_device_info(self, joy_id: int) -> _JoyDeviceInfo:
        self.refresh_devices()
        dev = self._devices.get(joy_id)
        if dev is not None:
            return dev
        return _JoyDeviceInfo(slot_id=joy_id, vid=0, pid=0, name=f"Joy #{joy_id + 1}")

    def resolve_slot(self, jb: JoyBinding) -> int:
        """Resolve slot ID, following VID/PID if Windows renumbered USB controllers."""
        if jb.vid is None or jb.pid is None or (jb.vid == 0 and jb.pid == 0):
            return jb.slot_id
        self.refresh_devices()
        cur = self._devices.get(jb.slot_id)
        if cur is not None and cur.vid == jb.vid and cur.pid == jb.pid:
            return jb.slot_id
        for slot_id, dev in self._devices.items():
            if dev.vid == jb.vid and dev.pid == jb.pid:
                return slot_id
        return jb.slot_id

    def read_all_states(self) -> Dict[int, Tuple[int, str]]:
        """Return {slot_id: (button_bitmask, pov_dir)} for all connected WinMM devices."""
        if self._winmm is None or self._num_devs <= 0:
            return {}
        states: Dict[int, Tuple[int, str]] = {}
        info = _JOYINFOEX()
        info.dwSize = ctypes.sizeof(_JOYINFOEX)
        info.dwFlags = JOY_RETURN_BTNS_AND_POV
        for joy_id in range(self._num_devs):
            if self._winmm.joyGetPosEx(joy_id, ctypes.byref(info)) == JOYERR_NOERROR:
                states[joy_id] = (int(info.dwButtons), pov_value_to_dir(int(info.dwPOV)))
        return states

    def is_binding_pressed(self, jb: JoyBinding) -> bool:
        if self._winmm is None:
            return False
        slot_id = self.resolve_slot(jb)
        info = _JOYINFOEX()
        info.dwSize = ctypes.sizeof(_JOYINFOEX)
        info.dwFlags = JOY_RETURN_BTNS_AND_POV
        if self._winmm.joyGetPosEx(slot_id, ctypes.byref(info)) != JOYERR_NOERROR:
            return False
        if jb.kind == "pov":
            return pov_value_to_dir(int(info.dwPOV)) == jb.pov_dir
        if 1 <= jb.button <= 32:
            return bool(info.dwButtons & (1 << (jb.button - 1)))
        return False


def parse_joy_binding(binding: str) -> Optional[JoyBinding]:
    """Parse joystick button or POV binding string.

    Supported formats:
      - joy:<id>:btn:<1..32>
      - joy:<id>:<vid4>:<pid4>:btn:<1..32>
      - joy:<id>:pov:<up|right|down|left>
      - joy:<id>:<vid4>:<pid4>:pov:<up|right|down|left>
    """
    b = (binding or "").strip().lower()
    m_vp_btn = re.fullmatch(r"joy:(\d+):([0-9a-f]{4}):([0-9a-f]{4}):btn:(\d+)", b)
    if m_vp_btn:
        return JoyBinding(
            slot_id=int(m_vp_btn.group(1)),
            vid=int(m_vp_btn.group(2), 16),
            pid=int(m_vp_btn.group(3), 16),
            kind="btn",
            button=int(m_vp_btn.group(4)),
        )
    m_btn = re.fullmatch(r"joy:(\d+):btn:(\d+)", b)
    if m_btn:
        return JoyBinding(slot_id=int(m_btn.group(1)), kind="btn", button=int(m_btn.group(2)))

    m_vp_pov = re.fullmatch(r"joy:(\d+):([0-9a-f]{4}):([0-9a-f]{4}):pov:(up|right|down|left)", b)
    if m_vp_pov:
        return JoyBinding(
            slot_id=int(m_vp_pov.group(1)),
            vid=int(m_vp_pov.group(2), 16),
            pid=int(m_vp_pov.group(3), 16),
            kind="pov",
            pov_dir=m_vp_pov.group(4),
        )
    m_pov = re.fullmatch(r"joy:(\d+):pov:(up|right|down|left)", b)
    if m_pov:
        return JoyBinding(slot_id=int(m_pov.group(1)), kind="pov", pov_dir=m_pov.group(2))

    return None


def make_joy_binding_code(
    slot_id: int,
    vid: int,
    pid: int,
    kind: str,
    button: int = 0,
    pov_dir: str = "",
) -> str:
    if vid or pid:
        prefix = f"joy:{slot_id}:{vid:04x}:{pid:04x}"
    else:
        prefix = f"joy:{slot_id}"
    if kind == "pov":
        return f"{prefix}:pov:{pov_dir}"
    return f"{prefix}:btn:{button}"


def format_binding_label(binding: str, device_name: str = "") -> str:
    b = (binding or "").strip()
    if not b:
        return ""
    jb = parse_joy_binding(b)
    if jb is not None:
        dev = device_name.strip()
        if not dev and jb.vid is not None and jb.pid is not None:
            dev = lookup_oem_joystick_name(jb.vid, jb.pid)
        if not dev:
            dev = f"Joy #{jb.slot_id + 1}"
        if jb.kind == "pov":
            return f"{dev} POV {jb.pov_dir.upper()}"
        return f"{dev} Btn {jb.button}"
    return " + ".join(part.strip().upper() for part in b.split("+") if part.strip())


def normalize_key_name(name: str) -> str:
    n = (name or "").strip().lower()
    aliases = {
        "left ctrl": "ctrl",
        "right ctrl": "ctrl",
        "left shift": "shift",
        "right shift": "shift",
        "left alt": "alt",
        "right alt": "alt",
        "alt gr": "alt",
        "left windows": "windows",
        "right windows": "windows",
    }
    return aliases.get(n, n)


def parse_keyboard_combo(binding: str) -> Tuple[Set[str], str]:
    """Split 'ctrl+shift+r' into (required_modifiers, main_key)."""
    parts = [normalize_key_name(p) for p in (binding or "").split("+") if p.strip()]
    if not parts:
        return set(), ""
    mods: Set[str] = set()
    main = ""
    for p in parts:
        if p in MODIFIER_KEY_NAMES:
            mods.add(p)
        else:
            main = p
    if not main and mods:
        main = sorted(mods)[0]
        mods.discard(main)
    return mods, main


class ReleaseHotkeyManager:
    """Global cross-device Modifier + Trigger listener for Harness Release."""

    def __init__(
        self,
        get_released: Callable[[], bool],
        set_released: Callable[[bool], None],
        enable_os_hooks: bool = True,
    ) -> None:
        self._get_released = get_released
        self._set_released = set_released
        self._enable_os_hooks = enable_os_hooks

        self._lock = threading.RLock()
        self._modifier: str = ""
        self._binding: str = ""
        self._mode: str = "toggle"  # "toggle" or "hold"

        # State machine tracking
        self._prev_trig_down: bool = False
        self._combo_latched: bool = False
        self._modifier_held: bool = False

        self._joy = _WinMMJoystickPoller() if enable_os_hooks else None
        self._pressed_keys: Set[str] = set()
        self._kb_hook = None
        self._stop_event = threading.Event()
        self._poll_thread: Optional[threading.Thread] = None

        # Interactive capture state
        self._capturing: bool = False
        self._capture_target: str = "trigger"  # "trigger" or "modifier"
        self._capture_cancel = threading.Event()
        self._capture_result: Optional[Tuple[str, str]] = None
        self._capture_event = threading.Event()

    @property
    def binding(self) -> str:
        with self._lock:
            return self._binding

    @property
    def modifier(self) -> str:
        with self._lock:
            return self._modifier

    @property
    def mode(self) -> str:
        with self._lock:
            return self._mode

    @property
    def is_modifier_held(self) -> bool:
        with self._lock:
            return self._modifier_held

    def configure(self, binding: str, mode: str = "toggle", modifier: str = "") -> None:
        with self._lock:
            self._binding = (binding or "").strip().lower()
            self._modifier = (modifier or "").strip().lower()
            self._mode = "hold" if mode == "hold" else "toggle"
            self._prev_trig_down = False
            self._combo_latched = False
            self._modifier_held = False

    def start(self) -> None:
        if not self._enable_os_hooks:
            return
        self._stop_event.clear()
        if kb_lib is not None and self._kb_hook is None:
            try:
                self._kb_hook = kb_lib.hook(self._on_kb_event, suppress=False)
            except Exception as exc:
                logger.warning("Could not install global keyboard hook: %s", exc)
        if self._poll_thread is None or not self._poll_thread.is_alive():
            self._poll_thread = threading.Thread(target=self._poll_loop, name="FT-HOTAS-Poll", daemon=True)
            self._poll_thread.start()

    def stop(self) -> None:
        self._capture_cancel.set()
        self._stop_event.set()
        if self._kb_hook is not None and kb_lib is not None:
            try:
                kb_lib.unhook(self._kb_hook)
            except Exception:
                pass
            self._kb_hook = None
        if self._poll_thread and self._poll_thread.is_alive():
            self._poll_thread.join(timeout=1.0)

    def handle_input_state(self, is_down: bool) -> None:
        """Backwards-compatible single-input helper (assumes no modifier)."""
        self.evaluate_state(mod_down=True, trig_down=is_down)

    def evaluate_state(self, mod_down: bool, trig_down: bool) -> None:
        """Unified Modifier + Trigger state transition handler.

        Rules:
          - If no modifier is configured, mod_down is treated as True.
          - Fires ONLY on the rising edge of trig_down while modifier is held
            (prevents false triggers if trigger was already pressed before modifier).
          - In 'toggle' mode: rising edge flips released state.
          - In 'hold' mode: rising edge latches released=True; falling edge of
            trigger clears latch and sets released=False.
        """
        action: Optional[bool] = None
        with self._lock:
            has_mod = bool(self._modifier)
            self._modifier_held = has_mod and mod_down
            eff_mod = True if not has_mod else mod_down
            prev_trig = self._prev_trig_down
            self._prev_trig_down = trig_down
            mode = self._mode

            if trig_down and not prev_trig:
                if eff_mod:
                    self._combo_latched = True
                    if mode == "toggle":
                        action = not self._get_released()
                    else:
                        action = True
            elif not trig_down and prev_trig:
                if self._combo_latched:
                    self._combo_latched = False
                    if mode == "hold":
                        action = False

        if action is not None:
            self._set_released(action)

    def _is_input_down(self, code: str) -> bool:
        if not code:
            return False
        jb = parse_joy_binding(code)
        if jb is not None:
            return self._joy.is_binding_pressed(jb) if self._joy is not None else False
        req_mods, main_key = parse_keyboard_combo(code)
        if not main_key:
            return False
        with self._lock:
            pressed = set(self._pressed_keys)
        return main_key in pressed and req_mods.issubset(pressed)

    def _poll_and_evaluate(self) -> None:
        if self._capturing:
            return
        with self._lock:
            mod_code = self._modifier
            trig_code = self._binding
        if not trig_code and not mod_code:
            with self._lock:
                self._modifier_held = False
            return
        mod_down = self._is_input_down(mod_code) if mod_code else True
        trig_down = self._is_input_down(trig_code) if trig_code else False
        if not trig_code:
            with self._lock:
                self._modifier_held = bool(mod_code) and mod_down
            return
        self.evaluate_state(mod_down=mod_down, trig_down=trig_down)

    def _on_kb_event(self, event) -> None:
        name = normalize_key_name(getattr(event, "name", "") or "")
        etype = getattr(event, "event_type", "")
        if not name:
            return

        with self._lock:
            if etype == "down":
                self._pressed_keys.add(name)
            elif etype == "up":
                self._pressed_keys.discard(name)
            held_mods = sorted(self._pressed_keys & MODIFIER_KEY_NAMES)

        if self._capturing:
            if etype == "down":
                if name == "esc":
                    self._capture_cancel.set()
                    self._capture_event.set()
                    return
                if self._capture_target == "modifier":
                    # Any single key (including Ctrl/Shift/Alt) can be bound as modifier
                    self._capture_result = (name, format_binding_label(name))
                    self._capture_event.set()
                elif name not in MODIFIER_KEY_NAMES:
                    combo = "+".join(held_mods + [name])
                    self._capture_result = (combo, format_binding_label(combo))
                    self._capture_event.set()
            return

        # Re-evaluate immediately for sub-millisecond keyboard responsiveness
        self._poll_and_evaluate()

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            if self._capturing:
                time.sleep(0.03)
                continue

            with self._lock:
                has_any_joy = (
                    parse_joy_binding(self._binding) is not None
                    or parse_joy_binding(self._modifier) is not None
                )

            if not has_any_joy:
                time.sleep(0.12)
                continue

            self._poll_and_evaluate()
            time.sleep(0.02)  # 50 Hz polling

    def capture_next_binding(
        self,
        timeout_s: float = 8.0,
        target: str = "trigger",
    ) -> Optional[Tuple[str, str]]:
        """Wait for the user to press any keyboard key/combo or HOTAS button/POV."""
        if not self._enable_os_hooks:
            return None

        self._capture_target = "modifier" if target == "modifier" else "trigger"
        self._capture_result = None
        self._capture_cancel.clear()
        self._capture_event.clear()

        # Refresh device names and snapshot baseline button/POV masks so latched toggle switches don't fire
        if self._joy is not None:
            self._joy.refresh_devices(force=True)
            baseline_states = self._joy.read_all_states()
        else:
            baseline_states = {}

        self._capturing = True
        try:
            deadline = time.monotonic() + timeout_s
            while time.monotonic() < deadline and not self._capture_cancel.is_set():
                if self._capture_event.is_set():
                    return self._capture_result

                if self._joy is not None:
                    current_states = self._joy.read_all_states()
                    for joy_id, (mask, pov_dir) in current_states.items():
                        prev_mask, prev_pov = baseline_states.get(joy_id, (0, ""))
                        newly_pressed = mask & ~prev_mask
                        if newly_pressed:
                            dev = self._joy.get_device_info(joy_id)
                            for bit in range(32):
                                if newly_pressed & (1 << bit):
                                    code = make_joy_binding_code(joy_id, dev.vid, dev.pid, "btn", button=bit + 1)
                                    return code, format_binding_label(code, device_name=dev.name)
                        if pov_dir and pov_dir != prev_pov:
                            dev = self._joy.get_device_info(joy_id)
                            code = make_joy_binding_code(joy_id, dev.vid, dev.pid, "pov", pov_dir=pov_dir)
                            return code, format_binding_label(code, device_name=dev.name)
                        baseline_states[joy_id] = (mask, pov_dir)

                time.sleep(0.02)
            return None
        finally:
            self._capturing = False

    def cancel_capture(self) -> None:
        self._capture_cancel.set()
        self._capture_event.set()
