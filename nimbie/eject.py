"""Default tray control for the optical drive, chosen for the current OS.

The tray belongs to the drive, so the OS opens and closes it:
- macOS: `drutil tray eject` / `drutil tray close`
- Linux and others: `eject` / `eject -t`
"""
import platform
import subprocess


def _commands():
    if platform.system() == "Darwin":
        return ["drutil", "tray", "eject"], ["drutil", "tray", "close"]
    return ["eject"], ["eject", "-t"]


def _run(cmd):
    try:
        result = subprocess.run(cmd, capture_output=True, text=True)
    except FileNotFoundError:
        raise Exception(f"`{cmd[0]}` not found; pass open_tray_fn/close_tray_fn to Nimbie()")
    if result.returncode != 0:
        raise Exception(f"`{' '.join(cmd)}` failed: {result.stderr.strip() or result.returncode}")


def open_tray():
    _run(_commands()[0])


def close_tray():
    _run(_commands()[1])
