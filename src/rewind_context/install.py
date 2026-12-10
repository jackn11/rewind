"""Tell the browsers where the native host is, so the extension can reach it."""
from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

from . import paths

HOST_NAME = "rewind_host"
FIREFOX_EXTENSION_ID = "rewind@rewind-context"
# The id Chrome gives the extension loaded from extension/dist/chrome (fixed by the manifest's key).
CHROME_EXTENSION_IDS = ["oenikkjmheadcfikocadbmhebghejcdo"]

HOME = Path.home()
MAC = HOME / "Library" / "Application Support"
CONFIG = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config")

# browser -> (kind, a file the browser itself writes once it has been used, the manifest folder).
# The folder alone is not a sign of the browser: other programs create it for their own manifests.
BROWSERS = {
    "darwin": {
        "firefox": ("firefox", MAC / "Firefox" / "profiles.ini", MAC / "Mozilla" / "NativeMessagingHosts"),
        "chrome": ("chrome", MAC / "Google" / "Chrome" / "Local State", MAC / "Google" / "Chrome" / "NativeMessagingHosts"),
        "chromium": ("chrome", MAC / "Chromium" / "Local State", MAC / "Chromium" / "NativeMessagingHosts"),
        "brave": ("chrome", MAC / "BraveSoftware" / "Brave-Browser" / "Local State", MAC / "BraveSoftware" / "Brave-Browser" / "NativeMessagingHosts"),
        "edge": ("chrome", MAC / "Microsoft Edge" / "Local State", MAC / "Microsoft Edge" / "NativeMessagingHosts"),
        "vivaldi": ("chrome", MAC / "Vivaldi" / "Local State", MAC / "Vivaldi" / "NativeMessagingHosts"),
        "arc": ("chrome", MAC / "Arc" / "User Data" / "Local State", MAC / "Arc" / "User Data" / "NativeMessagingHosts"),
    },
    "linux": {
        "firefox": ("firefox", HOME / ".mozilla" / "firefox" / "profiles.ini", HOME / ".mozilla" / "native-messaging-hosts"),
        "chrome": ("chrome", CONFIG / "google-chrome" / "Local State", CONFIG / "google-chrome" / "NativeMessagingHosts"),
        "chromium": ("chrome", CONFIG / "chromium" / "Local State", CONFIG / "chromium" / "NativeMessagingHosts"),
        "brave": ("chrome", CONFIG / "BraveSoftware" / "Brave-Browser" / "Local State", CONFIG / "BraveSoftware" / "Brave-Browser" / "NativeMessagingHosts"),
        "edge": ("chrome", CONFIG / "microsoft-edge" / "Local State", CONFIG / "microsoft-edge" / "NativeMessagingHosts"),
        "vivaldi": ("chrome", CONFIG / "vivaldi" / "Local State", CONFIG / "vivaldi" / "NativeMessagingHosts"),
    },
}


def platform_browsers() -> dict:
    key = "darwin" if sys.platform == "darwin" else "linux" if sys.platform.startswith("linux") else None
    if key is None:
        raise SystemExit("rewind install: only macOS and Linux are supported so far.")
    return BROWSERS[key]


def launcher_path() -> Path:
    return paths.home() / "rewind-host"


def write_launcher() -> Path:
    """A fixed-path script for the browsers to start, whatever way Rewind was installed."""
    paths.ensure_home()
    package_parent = Path(__file__).resolve().parent.parent
    script = (
        "#!/bin/sh\n"
        "# Started by the browser for the Rewind extension. Written by `rewind install`.\n"
        f'PYTHONPATH="{package_parent}${{PYTHONPATH:+:$PYTHONPATH}}" exec "{sys.executable}" -m rewind_context host "$@"\n'
    )
    path = launcher_path()
    path.write_text(script)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def manifest(kind: str, launcher: Path, chrome_ids) -> dict:
    data = {
        "name": HOST_NAME,
        "description": "Rewind: saves the YouTube videos you watch for your AI agents",
        "path": str(launcher),
        "type": "stdio",
    }
    if kind == "firefox":
        data["allowed_extensions"] = [FIREFOX_EXTENSION_ID]
    else:
        data["allowed_origins"] = [f"chrome-extension://{ext_id}/" for ext_id in chrome_ids]
    return data


def install(browsers=None, chrome_ids=None, everything: bool = False) -> list:
    """Write the manifests. Returns [(browser, path)] for what was written."""
    known = platform_browsers()
    cfg = paths.load_config()
    ids = list(dict.fromkeys(CHROME_EXTENSION_IDS + list(cfg.get("chrome_extension_ids") or []) + list(chrome_ids or [])))
    extra = [i for i in ids if i not in CHROME_EXTENSION_IDS]
    if extra != list(cfg.get("chrome_extension_ids") or []):
        paths.save_config({"chrome_extension_ids": extra})
    launcher = write_launcher()
    written = []
    for name, (kind, marker, folder) in known.items():
        if browsers and name not in browsers:
            continue
        if not browsers and not everything and not marker.exists():
            continue
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / f"{HOST_NAME}.json"
        target.write_text(json.dumps(manifest(kind, launcher, ids), indent=2) + "\n")
        written.append((name, target))
    return written


def uninstall() -> list:
    removed = []
    for name, (_kind, _marker, folder) in platform_browsers().items():
        target = folder / f"{HOST_NAME}.json"
        if target.exists():
            target.unlink()
            removed.append((name, target))
    if launcher_path().exists():
        launcher_path().unlink()
    return removed


def installed() -> list:
    return [
        (name, folder / f"{HOST_NAME}.json")
        for name, (_kind, _marker, folder) in platform_browsers().items()
        if (folder / f"{HOST_NAME}.json").exists()
    ]
