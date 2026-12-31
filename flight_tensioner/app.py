"""FastAPI web server and 30 Hz WebSocket telemetry broadcaster."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path
from typing import List, Optional

from fastapi import Body, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .controller import FlightTensionerController
from .dcs_installer import discover_dcs_installations, install_dcs_hook, uninstall_dcs_hook
from .models import AirframeProfile, HardwareConfig, SandboxState
from .serial_driver import SbtSerialDriver


class RelaxRequest(BaseModel):
    relaxed: bool


class AutoSwitchRequest(BaseModel):
    enabled: bool


class SelectProfileRequest(BaseModel):
    profile_id: str


class CloneProfileRequest(BaseModel):
    source_id: str
    new_name: str
    auto_match_patterns: List[str] = []


class DcsInstallRequest(BaseModel):
    dcs_dir: str


class HotkeyTargetRequest(BaseModel):
    target: str = "trigger"  # "trigger", "modifier", or "all" (for clear)


def create_app(
    base_dir: Optional[Path] = None,
    mock_serial: bool = False,
    controller: Optional[FlightTensionerController] = None,
) -> FastAPI:
    project_root = Path(base_dir) if base_dir is not None else Path(__file__).resolve().parent.parent
    ui_dir = Path(__file__).resolve().parent / "ui"
    export_lua_src = project_root / "dcs" / "FlightTensionerExport.lua"

    owns_controller = controller is None
    ctrl = controller or FlightTensionerController(base_dir=project_root, mock_serial=mock_serial)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if owns_controller:
            ctrl.start()
        try:
            yield
        finally:
            if owns_controller:
                ctrl.stop()

    app = FastAPI(title="MAIRA FlightTensioner", version="1.0.0", lifespan=lifespan)
    app.state.controller = ctrl

    @app.middleware("http")
    async def no_cache_ui(request, call_next):
        response = await call_next(request)
        if request.url.path == "/" or request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate"
            response.headers["Pragma"] = "no-cache"
        return response

    @app.get("/")
    async def index():
        return FileResponse(ui_dir / "index.html")

    app.mount("/static", StaticFiles(directory=str(ui_dir)), name="static")

    @app.get("/api/state")
    async def get_state():
        return {
            "config": ctrl.profile_manager.config.model_dump(),
            "profiles": [p.model_dump() for p in ctrl.profile_manager.list_profiles()],
            "active_profile": ctrl.profile_manager.get_active_profile().model_dump(),
            "sandbox": ctrl.get_sandbox().model_dump(),
            "ports": [asdict(p) for p in SbtSerialDriver.list_serial_ports()],
            "snapshot": ctrl.get_status_snapshot(),
        }

    @app.get("/api/hardware/ports")
    async def list_ports():
        return {"ports": [asdict(p) for p in SbtSerialDriver.list_serial_ports()]}

    @app.post("/api/hardware/connect")
    async def connect_hw():
        ok = await asyncio.to_thread(ctrl.connect_hardware)
        return {
            "connected": ok,
            "port": ctrl.serial_driver.port_name,
            "last_error": ctrl.serial_driver.last_error,
        }

    @app.post("/api/hardware/disconnect")
    async def disconnect_hw():
        ctrl.disconnect_hardware()
        return {"connected": False}

    @app.put("/api/hardware")
    async def update_hw(hw: HardwareConfig):
        updated = ctrl.update_hardware(hw)
        return {"hardware": updated.model_dump()}

    @app.post("/api/relax")
    async def toggle_relax(req: RelaxRequest):
        return {"relaxed": ctrl.set_relaxed(req.relaxed)}

    @app.post("/api/hotkeys/capture")
    async def capture_hotkey(req: Optional[HotkeyTargetRequest] = Body(default=None)):
        target = req.target if req is not None else "trigger"
        updated, err = await asyncio.to_thread(ctrl.capture_release_keybind, 8.0, target)
        if updated is None:
            return {
                "captured": False,
                "target": target,
                "error": err,
                "hardware": ctrl.profile_manager.config.hardware.model_dump(),
            }
        return {
            "captured": True,
            "target": target,
            "error": "",
            "hardware": updated.model_dump(),
        }

    @app.post("/api/hotkeys/cancel")
    async def cancel_hotkey_capture():
        ctrl.hotkeys.cancel_capture()
        return {"ok": True}

    @app.post("/api/hotkeys/clear")
    async def clear_hotkey(req: Optional[HotkeyTargetRequest] = Body(default=None)):
        target = req.target if req is not None else "trigger"
        updated = ctrl.clear_release_keybind(target=target)
        return {"target": target, "hardware": updated.model_dump()}

    @app.put("/api/config/auto_switch")
    async def set_auto_switch(req: AutoSwitchRequest):
        return {"auto_switch_profile": ctrl.set_auto_switch(req.enabled)}

    @app.post("/api/profiles/select")
    async def select_profile(req: SelectProfileRequest):
        try:
            prof = ctrl.select_profile(req.profile_id)
            return {"active_profile": prof.model_dump()}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.put("/api/profiles/{profile_id}")
    async def update_profile(profile_id: str, profile: AirframeProfile):
        if profile.id != profile_id:
            profile.id = profile_id
        saved = ctrl.update_profile(profile)
        return {"profile": saved.model_dump()}

    @app.post("/api/profiles/clone")
    async def clone_profile(req: CloneProfileRequest):
        try:
            cloned = ctrl.clone_profile(req.source_id, req.new_name, req.auto_match_patterns)
            return {
                "profile": cloned.model_dump(),
                "profiles": [p.model_dump() for p in ctrl.profile_manager.list_profiles()],
            }
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc))

    @app.post("/api/test/{kind}")
    async def trigger_test(kind: str):
        try:
            ctrl.trigger_test(kind)
            return {"ok": True, "kind": kind}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    @app.put("/api/sandbox")
    async def update_sandbox(sb: SandboxState):
        saved = ctrl.update_sandbox(sb)
        return {"sandbox": saved.model_dump()}

    @app.post("/api/diagnostics/reset")
    async def reset_diagnostics():
        ctrl.reset_diagnostics()
        return {"ok": True}

    @app.get("/api/dcs/status")
    async def dcs_status(custom_path: Optional[str] = None):
        targets = discover_dcs_installations([custom_path] if custom_path else None)
        return {
            "targets": [asdict(t) for t in targets],
            "exporter_source": str(export_lua_src),
            "exporter_exists": export_lua_src.exists(),
        }

    @app.post("/api/dcs/install")
    async def dcs_install(req: DcsInstallRequest):
        try:
            result = install_dcs_hook(Path(req.dcs_dir), export_lua_src)
            targets = discover_dcs_installations([req.dcs_dir])
            return {"result": result, "targets": [asdict(t) for t in targets]}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @app.post("/api/dcs/uninstall")
    async def dcs_uninstall(req: DcsInstallRequest):
        try:
            result = uninstall_dcs_hook(Path(req.dcs_dir))
            targets = discover_dcs_installations([req.dcs_dir])
            return {"result": result, "targets": [asdict(t) for t in targets]}
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

    @app.websocket("/ws/telemetry")
    async def ws_telemetry(websocket: WebSocket):
        await websocket.accept()
        try:
            while not ctrl.is_stopping:
                await websocket.send_json(ctrl.get_status_snapshot())
                await asyncio.sleep(1.0 / 30.0)
        except WebSocketDisconnect:
            return
        except Exception:
            return

    return app
