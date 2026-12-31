"""Profile and AppConfig persistence & DCS airframe auto-matching."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Dict, List, Optional

from .models import AirframeProfile, AppConfig


class ProfileManager:
    """Manages JSON airframe profiles and top-level application config."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.profiles_dir = self.base_dir / "profiles"
        self.config_path = self.base_dir / "config.json"
        self.profiles_dir.mkdir(parents=True, exist_ok=True)
        self.profiles: Dict[str, AirframeProfile] = {}
        self.config: AppConfig = AppConfig()
        self.load_all()

    def load_all(self) -> None:
        self.profiles.clear()
        for path in sorted(self.profiles_dir.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                profile = AirframeProfile.model_validate(data)
                self.profiles[profile.id] = profile
            except Exception:
                continue

        if "default_warbird" not in self.profiles:
            default_profile = AirframeProfile(
                id="default_warbird",
                name="Default Warbird",
                description="Fallback WWII prop fighter profile.",
            )
            self.profiles[default_profile.id] = default_profile
            self.save_profile(default_profile)

        if self.config_path.exists():
            try:
                raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                self.config = AppConfig.model_validate(raw)
            except Exception:
                self.config = AppConfig()
        else:
            self.save_config()

        if self.config.active_profile_id not in self.profiles:
            self.config.active_profile_id = (
                "p51d_mustang" if "p51d_mustang" in self.profiles else "default_warbird"
            )
            self.save_config()

    def save_config(self) -> None:
        self.config_path.write_text(
            self.config.model_dump_json(indent=2),
            encoding="utf-8",
        )

    def save_profile(self, profile: AirframeProfile) -> None:
        self.profiles[profile.id] = profile
        safe_id = re.sub(r"[^a-zA-Z0-9_\-]", "_", profile.id)
        target = self.profiles_dir / f"{safe_id}.json"
        target.write_text(profile.model_dump_json(indent=2), encoding="utf-8")

    def get_active_profile(self) -> AirframeProfile:
        return self.profiles.get(
            self.config.active_profile_id,
            self.profiles["default_warbird"],
        )

    def set_active_profile(self, profile_id: str) -> AirframeProfile:
        if profile_id not in self.profiles:
            raise KeyError(f"Unknown profile: {profile_id}")
        self.config.active_profile_id = profile_id
        self.save_config()
        return self.profiles[profile_id]

    def clone_profile(
        self,
        source_id: str,
        new_name: str,
        auto_match_patterns: Optional[List[str]] = None,
    ) -> AirframeProfile:
        if source_id not in self.profiles:
            raise KeyError(f"Unknown source profile: {source_id}")
        slug = re.sub(r"[^a-z0-9]+", "_", new_name.lower()).strip("_") or "custom_profile"
        candidate = slug
        idx = 2
        while candidate in self.profiles:
            candidate = f"{slug}_{idx}"
            idx += 1

        cloned = self.profiles[source_id].model_copy(deep=True)
        cloned.id = candidate
        cloned.name = new_name.strip()
        if auto_match_patterns is not None:
            cloned.auto_match_patterns = [p.strip() for p in auto_match_patterns if p.strip()]
        self.save_profile(cloned)
        return cloned

    def match_aircraft(self, dcs_model_name: str) -> AirframeProfile:
        """Find best matching profile for a DCS LoGetSelfData().Name string."""
        if not dcs_model_name:
            return self.get_active_profile()

        needle = dcs_model_name.lower().strip()
        best_profile: Optional[AirframeProfile] = None
        best_pattern_len = -1

        for profile in self.profiles.values():
            for pattern in profile.auto_match_patterns:
                pat = pattern.lower().strip()
                if pat and pat in needle and len(pat) > best_pattern_len:
                    best_profile = profile
                    best_pattern_len = len(pat)

        if best_profile is not None:
            return best_profile
        return self.profiles.get("default_warbird", self.get_active_profile())

    def list_profiles(self) -> List[AirframeProfile]:
        return list(self.profiles.values())
