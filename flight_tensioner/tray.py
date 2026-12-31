"""Windows system tray icon for VR-friendly background operation."""

from __future__ import annotations

import threading
import webbrowser
from pathlib import Path
from typing import Callable

from PIL import Image, ImageDraw, ImageEnhance
import pystray

from .controller import FlightTensionerController

_ICON_PNG = Path(__file__).resolve().parent / "ui" / "icon.png"


def _build_tray_icon_image(relaxed: bool = False) -> Image.Image:
    """Load the WWII G-Tensioner emblem for the tray (dimmed when Harness Release is active)."""
    if _ICON_PNG.exists():
        img = Image.open(_ICON_PNG).convert("RGBA").resize((64, 64), Image.Resampling.LANCZOS)
        if relaxed:
            # Desaturate and slightly dim so tray icon visually reflects Released state
            r, g, b, a = img.split()
            rgb = Image.merge("RGB", (r, g, b))
            rgb = ImageEnhance.Color(rgb).enhance(0.18)
            rgb = ImageEnhance.Brightness(rgb).enhance(0.75)
            img = Image.merge("RGBA", (*rgb.split(), a))
        return img

    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    ring_color = (245, 158, 11, 255) if not relaxed else (100, 116, 139, 255)
    bg_color = (15, 23, 42, 255)
    accent = (34, 197, 94, 255) if not relaxed else (148, 163, 184, 255)
    draw.ellipse((3, 3, size - 4, size - 4), fill=bg_color, outline=ring_color, width=4)
    draw.arc((12, 12, size - 13, size - 13), start=140, end=40, fill=accent, width=4)
    draw.line((32, 34, 48, 20), fill=(248, 250, 252, 255), width=4)
    draw.ellipse((27, 29, 37, 39), fill=ring_color)
    return img


def run_tray(
    controller: FlightTensionerController,
    dashboard_url: str,
    on_quit: Callable[[], None],
) -> None:
    """Run blocking pystray event loop on main thread."""

    def open_dashboard(icon, item):
        webbrowser.open(dashboard_url)

    def toggle_relax(icon, item):
        new_state = not controller.profile_manager.config.relaxed_mode
        controller.set_relaxed(new_state)
        icon.icon = _build_tray_icon_image(relaxed=new_state)

    def is_relaxed(item) -> bool:
        return controller.profile_manager.config.relaxed_mode

    def reconnect_hw(icon, item):
        threading.Thread(target=controller.connect_hardware, daemon=True).start()

    def quit_app(icon, item):
        icon.stop()
        on_quit()

    menu = pystray.Menu(
        pystray.MenuItem("Open Dashboard", open_dashboard, default=True),
        pystray.MenuItem("Release Harness", toggle_relax, checked=is_relaxed),
        pystray.MenuItem("Reconnect MAIRA SBT", reconnect_hw),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit FlightTensioner", quit_app),
    )

    icon = pystray.Icon(
        "MAIRA_FlightTensioner",
        _build_tray_icon_image(relaxed=controller.profile_manager.config.relaxed_mode),
        "MAIRA FlightTensioner (DCS Warbirds)",
        menu,
    )
    icon.run()
