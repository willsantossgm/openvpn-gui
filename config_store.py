"""Persistent configuration storage for OpenVPN GUI."""

import base64
import json
import os
from pathlib import Path
from typing import Any, Dict


CONFIG_DIR = Path.home() / ".config" / "openvpn-gui"
CONFIG_FILE = CONFIG_DIR / "config.json"


def load_config() -> Dict[str, Any]:
    """Load saved configuration from disk."""
    defaults: Dict[str, Any] = {
        "ovpn_path": "",
        "username": "",
        "password": "",
        "remember_username": True,
        "remember_password": False,
    }
    if not CONFIG_FILE.exists():
        return defaults
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return defaults
        merged = {**defaults, **data}
        if merged.get("password"):
            try:
                merged["password"] = base64.b64decode(
                    merged["password"].encode("ascii")
                ).decode("utf-8")
            except Exception:
                merged["password"] = ""
        return merged
    except Exception:
        return defaults


def save_config(
    ovpn_path: str,
    username: str,
    password: str,
    remember_username: bool,
    remember_password: bool,
) -> None:
    """Save configuration to disk with 0600 permissions."""
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CONFIG_DIR, 0o700)

    encoded_pw = ""
    if remember_password and password:
        encoded_pw = base64.b64encode(password.encode("utf-8")).decode("ascii")

    payload = {
        "ovpn_path": ovpn_path,
        "username": username if remember_username else "",
        "password": encoded_pw,
        "remember_username": remember_username,
        "remember_password": remember_password,
    }
    CONFIG_FILE.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.chmod(CONFIG_FILE, 0o600)
