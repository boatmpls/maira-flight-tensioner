"""Entrypoint for MAIRA FlightTensioner (Web Server + 100 Hz Controller + System Tray)."""

from __future__ import annotations

import argparse
import logging
import os
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from .app import create_app
from .controller import FlightTensionerController


def main() -> None:
    parser = argparse.ArgumentParser(description="MAIRA FlightTensioner — DCS Warbird G-Tensioner Controller")
    parser.add_argument("--port", type=int, default=8765, help="Web dashboard HTTP port (default: 8765)")
    parser.add_argument("--lan", action="store_true", help="Bind to 0.0.0.0 so tablets/phones on LAN can open the UI")
    parser.add_argument("--no-tray", action="store_true", help="Run in console without Windows system tray icon")
    parser.add_argument("--no-browser", action="store_true", help="Do not automatically open dashboard on startup")
    parser.add_argument("--mock", action="store_true", help="Run with mock serial driver (no hardware required)")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    project_root = Path(__file__).resolve().parent.parent
    controller = FlightTensionerController(base_dir=project_root, mock_serial=args.mock)
    bind_host = "0.0.0.0" if (args.lan or controller.profile_manager.config.hardware.bind_lan) else "127.0.0.1"
    dashboard_url = f"http://127.0.0.1:{args.port}"

    app = create_app(base_dir=project_root, mock_serial=args.mock, controller=controller)
    controller.start()

    config = uvicorn.Config(app, host=bind_host, port=args.port, log_level="warning")
    server = uvicorn.Server(config)

    if args.no_tray:
        if not args.no_browser:
            threading.Timer(0.8, lambda: webbrowser.open(dashboard_url)).start()
        try:
            server.run()
        finally:
            controller.stop()
        return

    # Run uvicorn in background thread so Windows system tray owns the main thread
    server_thread = threading.Thread(target=server.run, name="Uvicorn-Server", daemon=True)
    server_thread.start()

    if not args.no_browser:
        threading.Timer(0.9, lambda: webbrowser.open(dashboard_url)).start()

    def shutdown():
        server.should_exit = True
        controller.stop()

    try:
        from .tray import run_tray

        run_tray(controller, dashboard_url, on_quit=shutdown)
    except KeyboardInterrupt:
        shutdown()
    finally:
        server.should_exit = True
        controller.stop()
        time.sleep(0.25)
        os._exit(0)


if __name__ == "__main__":
    main()
