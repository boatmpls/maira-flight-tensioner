"""Safe one-click DCS Export.lua hook installer and status inspector."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import List, Optional

EXPORT_SCRIPT_NAME = "FlightTensionerExport.lua"
HOOK_MARKER = "-- MAIRA FlightTensioner"
HOOK_LINE = (
    'pcall(function() local ftLfs=require(\'lfs\'); '
    'dofile(ftLfs.writedir()..[[Scripts\\FlightTensionerExport.lua]]); end) '
    f"{HOOK_MARKER}"
)


@dataclass
class DcsInstallTarget:
    name: str
    path: str
    exists: bool
    scripts_dir_exists: bool
    export_lua_exists: bool
    script_copied: bool
    hook_installed: bool


def find_saved_games_dir() -> Path:
    user_profile = os.environ.get("USERPROFILE") or str(Path.home())
    return Path(user_profile) / "Saved Games"


def discover_dcs_installations(custom_paths: Optional[List[str]] = None) -> List[DcsInstallTarget]:
    """Find DCS Saved Games folders (DCS, DCS.openbeta, plus any custom paths)."""
    saved_games = find_saved_games_dir()
    candidates: List[Path] = []
    if saved_games.exists():
        for name in ("DCS", "DCS.openbeta"):
            p = saved_games / name
            if p.exists():
                candidates.append(p)
        # Also detect any other real DCS profile folders (must contain Config or Scripts)
        for entry in sorted(saved_games.iterdir()):
            if (
                entry.is_dir()
                and entry.name.upper().startswith("DCS")
                and entry not in candidates
                and ((entry / "Scripts").is_dir() or (entry / "Config").is_dir())
            ):
                candidates.append(entry)

    if not candidates:
        candidates.append(saved_games / "DCS")

    if custom_paths:
        for raw in custom_paths:
            if raw and raw.strip():
                p = Path(raw.strip())
                if p not in candidates:
                    candidates.append(p)

    results: List[DcsInstallTarget] = []
    for target_dir in candidates:
        scripts_dir = target_dir / "Scripts"
        export_lua = scripts_dir / "Export.lua"
        script_dst = scripts_dir / EXPORT_SCRIPT_NAME
        hook_installed = False
        if export_lua.exists():
            try:
                content = export_lua.read_text(encoding="utf-8", errors="ignore")
                hook_installed = EXPORT_SCRIPT_NAME in content
            except Exception:
                hook_installed = False

        results.append(
            DcsInstallTarget(
                name=target_dir.name,
                path=str(target_dir),
                exists=target_dir.exists(),
                scripts_dir_exists=scripts_dir.exists(),
                export_lua_exists=export_lua.exists(),
                script_copied=script_dst.exists(),
                hook_installed=hook_installed,
            )
        )
    return results


def install_dcs_hook(dcs_dir: Path, source_lua: Path) -> dict:
    """Safely back up Export.lua, copy FlightTensionerExport.lua, and append loader line."""
    dcs_dir = Path(dcs_dir)
    source_lua = Path(source_lua)
    if not source_lua.exists():
        raise FileNotFoundError(f"Missing exporter script: {source_lua}")

    scripts_dir = dcs_dir / "Scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)

    dst_lua = scripts_dir / EXPORT_SCRIPT_NAME
    shutil.copy2(source_lua, dst_lua)

    export_lua = scripts_dir / "Export.lua"
    backup_path: Optional[Path] = None

    if export_lua.exists():
        existing = export_lua.read_text(encoding="utf-8", errors="ignore")
        if EXPORT_SCRIPT_NAME not in existing:
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            backup_path = scripts_dir / f"Export.lua.bak.{stamp}"
            shutil.copy2(export_lua, backup_path)
            sep = "" if (not existing or existing.endswith("\n")) else "\n"
            export_lua.write_text(f"{existing}{sep}{HOOK_LINE}\n", encoding="utf-8")
    else:
        export_lua.write_text(f"{HOOK_LINE}\n", encoding="utf-8")

    return {
        "installed": True,
        "dcs_dir": str(dcs_dir),
        "script_path": str(dst_lua),
        "export_lua_path": str(export_lua),
        "backup_path": str(backup_path) if backup_path else None,
    }


def uninstall_dcs_hook(dcs_dir: Path) -> dict:
    """Remove FlightTensionerExport.lua and its single loader line from Export.lua."""
    dcs_dir = Path(dcs_dir)
    scripts_dir = dcs_dir / "Scripts"
    dst_lua = scripts_dir / EXPORT_SCRIPT_NAME
    export_lua = scripts_dir / "Export.lua"

    removed_script = False
    if dst_lua.exists():
        dst_lua.unlink()
        removed_script = True

    removed_line = False
    if export_lua.exists():
        lines = export_lua.read_text(encoding="utf-8", errors="ignore").splitlines(keepends=True)
        filtered = [ln for ln in lines if EXPORT_SCRIPT_NAME not in ln and HOOK_MARKER not in ln]
        if len(filtered) != len(lines):
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            shutil.copy2(export_lua, scripts_dir / f"Export.lua.bak.{stamp}")
            export_lua.write_text("".join(filtered), encoding="utf-8")
            removed_line = True

    return {
        "uninstalled": True,
        "dcs_dir": str(dcs_dir),
        "removed_script": removed_script,
        "removed_line": removed_line,
    }
