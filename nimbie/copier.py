"""Find the disc in the optical drive, copy its files to a folder, unmount it.

Used by the GUI's "Copy discs" run. Detection is automatic on macOS (drutil +
diskutil) and Linux (lsblk, mounting with udisksctl if needed). On other
systems, or to override detection, give the path the disc mounts at.
"""

import datetime
import os
import platform
import plistlib
import re
import shutil
import subprocess
import time
from typing import Callable, Dict, List, Optional

CHUNK = 1024 * 1024


class DiscNotFound(Exception):
    """No mounted disc appeared in the drive before the timeout."""


def _run(cmd, timeout=20) -> Optional[subprocess.CompletedProcess]:
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


# --------------------------------------------------------------------------
# Detection
# --------------------------------------------------------------------------
def _find_mac() -> Optional[Dict]:
    status = _run(["drutil", "status"])
    if not status or status.returncode != 0:
        return None
    m = re.search(rb"Name:\s*(/dev/disk\d+)", status.stdout)
    if not m:
        return None  # no media inserted
    device = m.group(1).decode()

    info = _run(["diskutil", "info", "-plist", device])
    if info and info.returncode == 0:
        data = plistlib.loads(info.stdout)
        if data.get("MountPoint"):
            return {"device": device, "path": data["MountPoint"],
                    "label": data.get("VolumeName") or os.path.basename(data["MountPoint"])}

    # Some discs mount a partition (disk4s1) rather than the whole disk
    listing = _run(["diskutil", "list", "-plist", device])
    if listing and listing.returncode == 0:
        data = plistlib.loads(listing.stdout)
        for disk in data.get("AllDisksAndPartitions", []):
            for part in [disk] + disk.get("Partitions", []):
                if part.get("MountPoint"):
                    return {"device": device, "path": part["MountPoint"],
                            "label": part.get("VolumeName") or os.path.basename(part["MountPoint"])}
    return None


def _lsblk_roms() -> List[Dict]:
    import json
    out = _run(["lsblk", "-J", "-p", "-o", "NAME,TYPE,MOUNTPOINT,LABEL"])
    if not out or out.returncode != 0:
        return []
    found = []

    def walk(nodes):
        for node in nodes:
            if node.get("type") == "rom":
                found.append(node)
            walk(node.get("children", []))
    walk(json.loads(out.stdout).get("blockdevices", []))
    return found


def _find_linux() -> Optional[Dict]:
    for attempt in range(2):
        for rom in _lsblk_roms():
            if rom.get("mountpoint"):
                return {"device": rom["name"], "path": rom["mountpoint"],
                        "label": rom.get("label") or os.path.basename(rom["mountpoint"])}
        if attempt == 0:
            # Not auto-mounted (e.g. no desktop session): try to mount it ourselves
            for rom in _lsblk_roms():
                _run(["udisksctl", "mount", "--no-user-interaction", "-b", rom["name"]])
    return None


def _find_at(path: str) -> Optional[Dict]:
    try:
        if os.path.isdir(path) and os.listdir(path):
            return {"device": None, "path": path,
                    "label": os.path.basename(os.path.normpath(path)) or "disc"}
    except OSError:
        pass
    return None


def find_disc(disc_path: str = "") -> Optional[Dict]:
    """Return {"device", "path", "label"} for the mounted disc, or None."""
    if disc_path:
        return _find_at(disc_path)
    system = platform.system()
    if system == "Darwin":
        return _find_mac()
    if system == "Linux":
        return _find_linux()
    return None


def auto_detect_supported() -> bool:
    return platform.system() in ("Darwin", "Linux")


def wait_for_disc(timeout: float, check_stop: Callable, disc_path: str = "") -> Dict:
    """Poll until the disc is mounted, or raise DiscNotFound."""
    if not disc_path and not auto_detect_supported():
        raise DiscNotFound(f"Automatic disc detection isn't available on {platform.system()}: "
                           "set the disc location")
    deadline = time.time() + timeout
    while True:
        check_stop()
        disc = find_disc(disc_path)
        if disc:
            return disc
        if time.time() >= deadline:
            raise DiscNotFound(f"No readable disc mounted after {timeout:g}s "
                               "(blank, unreadable, or not a data disc?)")
        time.sleep(1)


def unmount(disc: Dict) -> Optional[str]:
    """Unmount the disc so the tray can open. Returns an error message or None."""
    system = platform.system()
    if system == "Darwin" and disc.get("device"):
        cmds = [["diskutil", "unmountDisk", disc["device"]]]
    elif system == "Linux":
        cmds = ([["udisksctl", "unmount", "--no-user-interaction", "-b", disc["device"]]]
                if disc.get("device") else []) + [["umount", disc["path"]]]
    else:
        return None  # nothing we can do; the tray command may handle it
    last = None
    for cmd in cmds:
        res = _run(cmd)
        if res and res.returncode == 0:
            return None
        last = (res.stderr.decode(errors="replace").strip() if res else "") or f"{cmd[0]} failed"
    return last


# --------------------------------------------------------------------------
# Folder naming
# --------------------------------------------------------------------------
def render_name(pattern: str, label: str, n: int, now: Optional[datetime.datetime] = None) -> str:
    """Fill {label} {n} {date} {time} in the pattern."""
    now = now or datetime.datetime.now()
    values = {"label": label, "n": str(n), "date": now.strftime("%Y-%m-%d"),
              "time": now.strftime("%H%M%S")}
    return re.sub(r"\{(\w+)\}", lambda m: values.get(m.group(1), m.group(0)), pattern or "{label}")


def safe_name(name: str, fallback: str) -> str:
    """Make a single, safe folder name (no path separators or leading dots)."""
    name = re.sub(r'[\x00-\x1f/\\:*?"<>|]', "_", name).strip().strip(".").strip()
    return name[:200] or fallback


def unique_dir(base: str, name: str) -> str:
    path = os.path.join(base, name)
    i = 2
    while os.path.exists(path):
        path = os.path.join(base, f"{name} ({i})")
        i += 1
    return path


# --------------------------------------------------------------------------
# Copying
# --------------------------------------------------------------------------
def copy_tree(src: str, dest: str, check_stop: Callable,
              progress: Callable[[int, int, str], None]) -> Dict:
    """Copy every file under src into dest (which must not exist yet).

    Keeps going past unreadable files and returns {"files", "bytes", "errors"}.
    """
    errors: List[str] = []
    files = []
    total = 0
    for root, dirs, names in os.walk(src, onerror=lambda e: errors.append(f"{e.filename}: {e.strerror}")):
        dirs.sort()
        for name in sorted(names):
            path = os.path.join(root, name)
            try:
                size = 0 if os.path.islink(path) else os.path.getsize(path)
            except OSError as e:
                errors.append(f"{path}: {e.strerror}")
                continue
            files.append((path, size))
            total += size

    os.makedirs(dest)
    done = 0
    copied = 0
    for path, size in files:
        check_stop()
        rel = os.path.relpath(path, src)
        target = os.path.join(dest, rel)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        progress(done, total, rel)
        try:
            if os.path.islink(path):
                os.symlink(os.readlink(path), target)
            else:
                with open(path, "rb") as fin, open(target, "wb") as fout:
                    while True:
                        check_stop()
                        chunk = fin.read(CHUNK)
                        if not chunk:
                            break
                        fout.write(chunk)
                        done += len(chunk)
                        progress(done, total, rel)
                try:
                    shutil.copystat(path, target)
                except OSError:
                    pass
            copied += 1
        except OSError as e:
            errors.append(f"{rel}: {e.strerror or e}")
    # Copy empty directories too
    for root, dirs, _ in os.walk(src):
        for d in dirs:
            os.makedirs(os.path.join(dest, os.path.relpath(os.path.join(root, d), src)), exist_ok=True)
    progress(total, total, "")
    return {"files": copied, "bytes": done, "errors": errors}
