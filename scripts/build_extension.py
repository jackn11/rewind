#!/usr/bin/env python3
"""Build the browser extension: extension/dist/firefox and extension/dist/chrome, plus a zip of each.

The two builds share every source file and differ only in the manifest.

    python3 scripts/build_extension.py [--out DIR] [--also-match URL_PATTERN]

--also-match adds a page the tracker runs on, for tests against a local stand-in for YouTube.
"""
import argparse
import json
import re
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXT = ROOT / "extension"
FIREFOX_ID = "rewind@rewind-context"
CHROME_KEY = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAjomICKuXGIF6BqbrZ2Cg6IEY3V4axLALKL7u7XhAvMQNwcKWRB3gMDyifl8lPxGs"
    "fUUTKco3yXTtarU3AAUX4+IyhzTXmGtIeg8W/hiPQ/0F8bD6skXmBg2RG+NSMwrfsehFYQTi/R1Fp/Cf8JvHAUxiHWN1BWsGZm/I897/yFTI"
    "dJjH60LiRZ+JUQW5MHItV/DkrXT7CPRHRPmz+dqIyK9VubYUuwW6+SrqF/aH1sRg9Ge0s0CYHXv8ChVFzeGmFhMmUpqgPHstO59ns+4WMh6B"
    "rbtKAfy/f8aCHPoNkZHR/5R/91Kk4fP0UlD31te7vAA69p6BpbpkHj7uSr3aBQIDAQAB"
)


def version() -> str:
    text = (ROOT / "src" / "rewind_context" / "__init__.py").read_text()
    return re.search(r'__version__ = "([^"]+)"', text).group(1)


def manifest(target: str, also_match) -> dict:
    data = json.loads((EXT / "manifest.json").read_text())
    data["version"] = version()
    if also_match:
        data["host_permissions"] += also_match
        for script in data["content_scripts"]:
            script["matches"] += also_match
    if target == "firefox":
        data["background"] = {"scripts": ["lib/ranges.js", "lib/history.js", "lib/saved.js", "lib/instagram.js", "background.js"]}
        data["browser_specific_settings"] = {
            "gecko": {
                "id": FIREFOX_ID,
                "strict_min_version": "140.0",
                # What the extension passes on, and only to the program on the same computer.
                "data_collection_permissions": {"required": ["browsingActivity"]},
            }
        }
    else:
        data["background"] = {"service_worker": "background.js"}
        data["minimum_chrome_version"] = "111"
        data["key"] = CHROME_KEY
    return data


def build(target: str, also_match, dist: Path) -> Path:
    out = dist / target
    shutil.rmtree(out, ignore_errors=True)
    shutil.copytree(EXT / "src", out)
    shutil.copytree(EXT / "icons", out / "icons", ignore=shutil.ignore_patterns("*.svg"))
    (out / "manifest.json").write_text(json.dumps(manifest(target, also_match), indent=2) + "\n")
    archive = dist / f"rewind-{target}-{version()}.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(out.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(out).as_posix())
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--also-match", action="append", default=[])
    parser.add_argument("--out", type=Path, default=EXT / "dist", help="where to build (default: extension/dist)")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    for target in ("firefox", "chrome"):
        print(build(target, args.also_match, args.out))


if __name__ == "__main__":
    main()
