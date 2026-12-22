"""A newer Goggles Cast on GitHub: find it, download its installer, check it, start it. The way of G2 Bridge's
updates.py. Nothing about this PC is sent, and nothing is downloaded until the person presses Update."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import urllib.request

from . import __version__

LATEST = "https://api.github.com/repos/baldden/goggles-cast/releases/latest"
DOWNLOADS = "https://github.com/baldden/goggles-cast/releases/download/"   # the only place an installer is taken from
NAME = re.compile(r"GogglesCast-Setup-[0-9.]+\.exe")
DETACHED = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in version.lstrip("v").split("."))


def newer(version: str, than: str = __version__) -> bool:
    try:
        return _numbers(version) > _numbers(than)
    except ValueError:   # not a plain 1.2.3: never offered
        return False


def pick(release: dict) -> dict | None:
    """The version, installer address and SHA-256 out of GitHub's answer; None when it is not newer or not usable."""
    if release.get("draft") or release.get("prerelease") or not newer(str(release.get("tag_name", ""))):
        return None
    for asset in release.get("assets", []):
        digest = asset.get("digest") or ""
        if (NAME.fullmatch(asset.get("name", "")) and asset.get("browser_download_url", "").startswith(DOWNLOADS)
                and digest.startswith("sha256:")):
            return {"version": release["tag_name"].lstrip("v"), "url": asset["browser_download_url"],
                    "sha256": digest[7:].lower(), "name": asset["name"], "size": int(asset.get("size") or 0)}
    return None


def find() -> dict | None:
    req = urllib.request.Request(LATEST, headers={"Accept": "application/vnd.github+json",
                                                  "User-Agent": "GogglesCast"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return pick(json.load(r))


def download(update: dict, progress=lambda share: None) -> str:
    """The installer in a new temporary folder; an error when it is not the file the release names."""
    path = os.path.join(tempfile.mkdtemp(prefix="GogglesCast-update-"), update["name"])
    digest, got = hashlib.sha256(), 0
    with urllib.request.urlopen(urllib.request.Request(update["url"], headers={"User-Agent": "GogglesCast"}),
                                timeout=30) as r, open(path, "wb") as fh:
        while block := r.read(1 << 18):
            digest.update(block)
            fh.write(block)
            got += len(block)
            if update["size"]:
                progress(min(1.0, got / update["size"]))
    if digest.hexdigest() != update["sha256"]:
        os.remove(path)
        raise ValueError("the downloaded file is not the one the release names (SHA-256)")
    return path


def command(path: str, lang: str) -> list[str]:
    """The installer with a progress window and no questions, in the program's language; /update=1 makes it start the
    program again at the end (installer.iss)."""
    return [path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/LANG=" + lang, "/update=1"]


def install(path: str, lang: str) -> None:
    """Starts the installer; the program must close right after it, the installer replaces its files."""
    subprocess.Popen(command(path, lang), creationflags=DETACHED, close_fds=True)
