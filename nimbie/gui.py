"""Web GUI for the Nimbie NB21 driver.

Run:  nimbie-gui [--port 8021] [--no-browser]   (or: python -m nimbie.gui)

Starts a local web server (127.0.0.1 only) and opens the control panel in your
browser. Choose "Simulator" to try every feature without hardware, or
"USB device" to drive a real NB21 (requires pyusb and libusb).
"""

import argparse
import json
import os
import platform
import random
import secrets
import subprocess
import threading
import time
import traceback
import webbrowser
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Dict, Optional

from . import copier
from .simulator import HAS_PYUSB, SimulatedHardware, SimulatedNimbie
from .driver import DropperError, HardwareStateError, Nimbie, device_present

WEB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
STATIC = {"/": ("index.html", "text/html"),
          "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}


class Cancelled(Exception):
    """Raised inside a job when the user presses Stop."""


# --------------------------------------------------------------------------
# Tray backends: the optical drive's tray is controlled by the OS, not the
# Nimbie, so the driver takes open/close functions as arguments.
# --------------------------------------------------------------------------
def _run(cmd):
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise Exception(f"`{' '.join(cmd)}` failed: {result.stderr.strip() or result.returncode}")


TRAY_BACKENDS = {
    "eject": ("eject command (Linux)", lambda: _run(["eject"]), lambda: _run(["eject", "-t"])),
    "drutil": ("drutil (macOS)", lambda: _run(["drutil", "tray", "eject"]),
               lambda: _run(["drutil", "tray", "close"])),
}


class Controller:
    def __init__(self):
        self.nimbie: Optional[Nimbie] = None
        self.hw: Optional[SimulatedHardware] = None
        self.mode: Optional[str] = None
        self.tray_backend: Optional[str] = None
        self.device_lock = threading.Lock()
        self.job: Optional[str] = None
        self.stop_event = threading.Event()
        self.local = threading.local()
        self.log = deque(maxlen=2000)
        self.log_id = 0
        self.log_lock = threading.Lock()
        self.state = None
        self.raw_state = None
        self.prompt = None  # {"id", "kind", "title", "text", "buttons", "input"}
        self._prompt_event = threading.Event()
        self._prompt_answer = None
        self._prompt_text = None
        self.batch = None
        self.last_result = None

    # ----- logging ---------------------------------------------------------
    def emit(self, kind: str, text: str, **extra) -> None:
        if getattr(self.local, "quiet", False) and kind in ("tx", "rx"):
            kind = "poll-" + kind
        with self.log_lock:
            self.log_id += 1
            self.log.append({"id": self.log_id, "t": time.time(), "kind": kind, "text": text, **extra})

    def logs_since(self, since: int):
        with self.log_lock:
            return [e for e in self.log if e["id"] > since]

    # ----- connection ------------------------------------------------------
    def connect(self, mode: str, tray: str) -> None:
        if self.job:
            raise Exception("Busy: stop the running job first")
        if mode == "sim":
            self.hw = SimulatedHardware()
            open_fn, close_fn = self.hw.open_tray, self.hw.close_tray
            tray = "sim"
        else:
            self.hw = None
            open_fn, close_fn = self._tray_functions(tray)

        def logged(name, fn):
            def wrapper():
                self.check_stop()
                self.emit("tray", f"{name} (tray backend: {tray})")
                fn()
            return wrapper

        open_fn, close_fn = logged("open_tray()", open_fn), logged("close_tray()", close_fn)
        if mode == "sim":
            n = SimulatedNimbie(self.hw, open_fn, close_fn)
        else:
            if not HAS_PYUSB:
                raise Exception("pyusb is not installed. Run: pip install pyusb libusb-package")
            n = Nimbie(open_fn, close_fn)  # raises ValueError if not found
        self._instrument(n)
        self.nimbie, self.mode, self.tray_backend = n, mode, tray
        self.state = self.raw_state = None
        self.emit("info", f"Connected to {'simulated NB21' if mode == 'sim' else 'NB21 over USB'}")

    def disconnect(self) -> None:
        if self.job:
            raise Exception("Busy: stop the running job first")
        self.nimbie = self.hw = self.mode = None
        self.state = self.raw_state = None
        self.emit("info", "Disconnected")

    def _tray_functions(self, tray: str):
        if tray in TRAY_BACKENDS:
            return TRAY_BACKENDS[tray][1], TRAY_BACKENDS[tray][2]
        if tray == "manual":
            return (lambda: self.ask("tray", "Open the tray",
                                     "Open the drive tray now (the button on the drive), then continue.",
                                     ["Continue"]),
                    lambda: self.ask("tray", "Close the tray",
                                     "Close the drive tray now, then continue.", ["Continue"]))
        raise Exception(f"Unknown tray backend {tray}")

    def _instrument(self, n: Nimbie) -> None:
        """Wrap the endpoints so all USB traffic shows up in the log."""
        controller, out_ep, read_data = self, n.out_ep, n.read_data

        class LoggedOut:
            def write(self_, data, *args):
                controller.check_stop()
                payload = bytes(data)
                controller.emit("tx", payload.hex(" "), ascii=_printable(payload))
                return out_ep.write(data, *args)

        def logged_read():
            data = read_data()
            payload = bytes(data)
            controller.emit("rx", payload.hex(" ") or "(empty)", ascii=_printable(payload))
            return data

        n.out_ep = LoggedOut()
        n.read_data = logged_read

    # ----- jobs ------------------------------------------------------------
    def check_stop(self) -> None:
        if self.stop_event.is_set() and getattr(self.local, "cancellable", False):
            raise Cancelled()

    def start_job(self, name: str, fn: Callable, cancellable: bool = False) -> None:
        if self.nimbie is None:
            raise Exception("Not connected")
        if not self.device_lock.acquire(blocking=False):
            raise Exception(f"Busy running {self.job}")
        self.job = name
        self.stop_event.clear()

        def run():
            self.local.cancellable = cancellable
            self.emit("call", name)
            try:
                result = fn()
                self.last_result = {"job": name, "ok": True, "value": _jsonable(result)}
                self.emit("result", f"{name} → {result!r}" if result is not None else f"{name} → done")
            except Cancelled:
                self.last_result = {"job": name, "ok": False, "value": "stopped"}
                self.emit("warn", f"{name} stopped by user")
            except HardwareStateError as e:
                self.last_result = {"job": name, "ok": False, "value": f"{type(e).__name__}: {e}"}
                self.emit("error", f"{type(e).__name__}: {e}")
            except Exception as e:  # noqa: BLE001
                self.last_result = {"job": name, "ok": False, "value": f"{type(e).__name__}: {e}"}
                self.emit("error", f"{type(e).__name__}: {e}")
                traceback.print_exc()
            finally:
                self.local.cancellable = False
                try:
                    self._refresh_state()
                except Exception:  # noqa: BLE001
                    pass
                self.job = None
                self.batch = self.batch and {**self.batch, "running": False}
                self.device_lock.release()

        threading.Thread(target=run, daemon=True).start()

    def _refresh_state(self) -> None:
        self.local.quiet = True
        try:
            self.raw_state = self.nimbie.get_state_string()
            self.state = _parse_state(self.raw_state)
        except (HardwareStateError, ValueError) as e:
            # e.g. the NB21 answers with AT+S03 while in a dropper error
            self.raw_state = f"{type(e).__name__}: {e}"
            self.state = None
        finally:
            self.local.quiet = False

    def poll_state(self) -> None:
        """Refresh the sensor state if the device is idle."""
        if self.nimbie is None or not self.device_lock.acquire(blocking=False):
            return
        try:
            self._refresh_state()
        finally:
            self.device_lock.release()

    def stop(self) -> None:
        self.stop_event.set()
        if self.prompt:
            self.answer(None)
        self.emit("warn", "Stop requested")

    # ----- prompts (callbacks that need a human) ---------------------------
    def ask(self, kind, title, text, buttons, input=None):
        """Show a prompt and wait. With `input`, also shows a text field
        prefilled with it; read the typed text from self._prompt_text."""
        self._prompt_event.clear()
        self._prompt_text = input
        self.prompt = {"id": secrets.token_hex(4), "kind": kind, "title": title,
                       "text": text, "buttons": buttons, "input": input}
        self._prompt_event.wait()
        self.prompt = None
        self.check_stop()
        return self._prompt_answer

    def answer(self, value, text=None) -> None:
        self._prompt_answer = value
        if text is not None:
            self._prompt_text = str(text)
        self._prompt_event.set()

    # ----- batch processing via map_over_disks -----------------------------
    def start_batch(self, opts: Dict) -> None:
        strategy = opts.get("strategy", "simulated")
        forever = bool(opts.get("forever"))
        read_time = float(opts.get("read_time", 1.0))
        probability = float(opts.get("probability", 0.5))
        command = opts.get("command", "").strip()
        if strategy == "simulated" and self.mode != "sim":
            raise Exception("The simulated read check only works in simulator mode")
        if strategy == "command" and not command:
            raise Exception("Enter a shell command")
        self.batch = {"running": True, "strategy": strategy, "forever": forever,
                      "processed": 0, "accepted": 0, "rejected": 0, "current": None}

        def callback() -> bool:
            self.check_stop()
            disk = self.hw.current_disk() if self.hw else None
            label = f"disk #{disk['id']}" if disk else f"disk {self.batch['processed'] + 1}"
            self.batch["current"] = label
            self.emit("info", f"Callback: processing {label}")

            if strategy == "command":
                self.emit("info", f"$ {command}")
                proc = subprocess.run(command, shell=True, capture_output=True, text=True)
                for line in (proc.stdout + proc.stderr).strip().splitlines()[-10:]:
                    self.emit("info", "  " + line)
                decision = proc.returncode == 0
                self.emit("info", f"exit status {proc.returncode}")
            else:
                deadline = time.time() + read_time
                while time.time() < deadline:
                    self.check_stop()
                    time.sleep(0.05)
                if strategy == "accept":
                    decision = True
                elif strategy == "reject":
                    decision = False
                elif strategy == "random":
                    decision = random.random() < probability
                elif strategy == "simulated":
                    decision = bool(disk and disk["good"])
                    self.emit("info", f"Read {'succeeded' if decision else 'failed (bad disk)'}")
                else:  # ask
                    decision = self.ask("decide", f"Accept {label}?",
                                        "map_over_disks is waiting for your callback to return "
                                        "True (accept) or False (reject).",
                                        ["Accept", "Reject"]) == "Accept"
            self.batch["processed"] += 1
            self.batch["accepted" if decision else "rejected"] += 1
            self.emit("decision", f"callback returned {decision} → {'accept' if decision else 'reject'} {label}")
            return decision

        def run():
            self._clear_dropper()
            if forever:
                self.emit("info", "map_over_disks_forever: waits for more disks when the queue empties")
                self.nimbie.map_over_disks_forever(callback)
            else:
                self.nimbie.map_over_disks(callback)
                self.emit("info", "Input queue empty: map_over_disks finished")

        name = "map_over_disks_forever(callback)" if forever else "map_over_disks(callback)"
        self.start_job(name, run, cancellable=True)

    # ----- copy each disc to a folder --------------------------------------
    def start_copy(self, opts: Dict) -> None:
        """Load each disc, copy its files to a new folder, then accept it
        (copy succeeded) or reject it (copy failed), and load the next."""
        base = os.path.abspath(os.path.expanduser(str(opts.get("dest", "")).strip() or "~/Nimbie Copies"))
        pattern = str(opts.get("pattern", "")).strip() or "{label}"
        ask_name = bool(opts.get("ask_name"))
        disc_path = os.path.expanduser(str(opts.get("disc_path", "")).strip())
        timeout = max(5.0, float(opts.get("mount_timeout", 90)))
        forever = bool(opts.get("forever"))
        sim = self.mode == "sim"
        if not sim and not disc_path and not copier.auto_detect_supported():
            raise Exception(f"Automatic disc detection isn't available on {platform.system()}. "
                            "Enter the disc location (for example D:\\).")
        os.makedirs(base, exist_ok=True)
        if not os.access(base, os.W_OK):
            raise Exception(f"Can't write to {base}")

        self.batch = {"running": True, "kind": "copy", "strategy": "copy", "forever": forever,
                      "processed": 0, "accepted": 0, "rejected": 0, "current": None,
                      "dest": base, "copy": None, "history": []}

        def set_copy(**kw):
            self.batch["copy"] = {**(self.batch.get("copy") or {}), **kw}

        def finish(entry, ok):
            self.batch["processed"] += 1
            self.batch["accepted" if ok else "rejected"] += 1
            self.batch["history"] = ([{**entry, "ok": ok}] + self.batch["history"])[:50]
            set_copy(result="accept" if ok else "reject")
            self.emit("decision", f"{'Copied' if ok else 'Failed'} {entry['label']} → "
                                  f"{'accept' if ok else 'reject'} bin")
            return ok

        def callback() -> bool:
            self.check_stop()
            n = self.batch["processed"] + 1
            self.batch["current"] = f"disc {n}"
            self.batch["copy"] = {"phase": "waiting for disc to mount", "label": None,
                                  "folder": None, "done": 0, "total": 0, "file": ""}
            entry = {"n": n, "label": f"disc {n}", "folder": None, "files": 0, "bytes": 0, "error": None}
            disc = None
            folder = None
            try:
                if sim:
                    d = self.hw.current_disk()
                    disc = {"device": None, "path": None, "label": f"SIM_DISC_{d['id'] if d else n}"}
                    entry["label"] = disc["label"]
                    if d and not d["good"]:
                        raise copier.DiscNotFound("Simulated disc is unreadable")
                else:
                    self.emit("info", "Waiting for the disc to mount"
                                      + (f" at {disc_path}" if disc_path else "") + "…")
                    disc = copier.wait_for_disc(timeout, self.check_stop, disc_path)
                    self.emit("info", f"Found disc \"{disc['label']}\" at {disc['path']}")
                entry["label"] = disc["label"]
                self.batch["current"] = disc["label"]
                set_copy(label=disc["label"])

                name = copier.render_name(pattern, disc["label"], n)
                if ask_name:
                    set_copy(phase="waiting for a folder name")
                    choice = self.ask("name", f"Name the folder for \"{disc['label']}\"",
                                      f"The disc's files will be copied into a new folder in {base}.",
                                      ["Copy", "Skip disc"], input=name)
                    if choice != "Copy":
                        entry["error"] = "skipped"
                        self.emit("warn", f"Skipped {disc['label']}")
                        return finish(entry, False)
                    name = self._prompt_text or name
                folder = copier.unique_dir(base, copier.safe_name(name, f"disc {n}"))
                entry["folder"] = folder
                set_copy(phase="copying", folder=folder)
                self.emit("info", f"Copying to {folder}")

                def progress(done, total, file):
                    set_copy(done=done, total=total, file=file)

                if sim:
                    result = self._simulated_copy(disc, folder, progress)
                else:
                    result = copier.copy_tree(disc["path"], folder, self.check_stop, progress)
                entry["files"], entry["bytes"] = result["files"], result["bytes"]
                for err in result["errors"][:10]:
                    self.emit("error", "  " + err)
                if result["errors"]:
                    raise Exception(f"{len(result['errors'])} file(s) couldn't be read")
                if result["files"] == 0:
                    raise Exception("The disc has no files")
                self.emit("result", f"Copied {result['files']} files ({_size(result['bytes'])}) to {folder}")
                return finish(entry, True)
            except Cancelled:
                if folder and os.path.isdir(folder):
                    self._mark_incomplete(folder)
                raise
            except Exception as e:  # noqa: BLE001
                entry["error"] = str(e)
                self.emit("error", f"{disc['label'] if disc else 'Disc'}: {e}")
                if folder and os.path.isdir(folder):
                    entry["folder"] = self._mark_incomplete(folder)
                return finish(entry, False)
            finally:
                if disc and not sim:
                    set_copy(phase="unmounting")
                    err = copier.unmount(disc)
                    if err:
                        self.emit("warn", f"Unmount: {err}")
                # The driver now opens the tray and moves the disc to a bin
                set_copy(phase="unloading")

        def run():
            self._clear_dropper()
            self.emit("info", f"Copying discs into {base}")
            if forever:
                self.nimbie.map_over_disks_forever(callback)
            else:
                self.nimbie.map_over_disks(callback)
                self.emit("info", f"Input queue empty: {self.batch['accepted']} copied, "
                                  f"{self.batch['rejected']} failed")

        self.start_job("copy discs" + (" (forever)" if forever else ""), run, cancellable=True)

    def _mark_incomplete(self, folder: str) -> str:
        target = copier.unique_dir(os.path.dirname(folder), os.path.basename(folder) + " (incomplete)")
        try:
            os.rename(folder, target)
            self.emit("warn", f"Partial copy left at {target}")
            return target
        except OSError:
            return folder

    def _simulated_copy(self, disc, folder, progress) -> Dict:
        """Simulator stand-in for copy_tree: writes one small info file."""
        total = 4 * 1024 * 1024
        steps = 20
        for i in range(steps + 1):
            self.check_stop()
            progress(total * i // steps, total, f"DATA/TRACK{i // 5 + 1:02}.BIN")
            time.sleep(0.06)
        os.makedirs(folder)
        with open(os.path.join(folder, "SIMULATED_DISC.txt"), "w") as f:
            f.write(f"Simulated copy of {disc['label']} made {time.ctime()}\n")
        return {"files": 1, "bytes": total, "errors": []}

    def _clear_dropper(self) -> None:
        """Before a run: if the dropper is still holding a disc (e.g. an
        earlier run stopped while unloading), ask which bin to drop it in."""
        n = self.nimbie
        try:
            st = n.get_state()
        except DropperError:
            st = None  # NB21 is in a dropper error; most likely holding a disc
        if st is not None and not st["disk_lifted"]:
            return
        self.emit("warn", "The dropper is holding a disc" if st else
                  "The NB21 reports a dropper error (AT+S03): it may be holding a disc")
        choice = self.ask("dropper", "The dropper is holding a disc",
                          "Probably left from an earlier run that stopped while unloading. "
                          "Drop it into a bin before starting? The tray will close first.",
                          ["Drop into reject bin", "Drop into accept bin"])
        self.emit("info", f"Closing the tray and dropping the held disc ({choice.lower()})")
        n.close_tray_fn()
        n.accept_disk() if "accept" in choice else n.reject_disk()
        st = n.get_state()  # raises if the NB21 is still in an error state
        if st["disk_lifted"]:
            raise DropperError("The dropper is still holding a disc. Clear it by hand, then start again.")

    def status(self, since: int) -> Dict:
        return {
            "connected": self.nimbie is not None,
            "mode": self.mode,
            "tray_backend": self.tray_backend,
            "job": self.job,
            "state": self.state,
            "raw_state": self.raw_state,
            "sim": self.hw.snapshot() if self.hw else None,
            "prompt": self.prompt,
            "batch": self.batch,
            "last_result": self.last_result,
            "log": self.logs_since(since),
        }


def _parse_state(state_str: str) -> Dict[str, bool]:
    # Mirrors Nimbie.get_state, reusing one response for both raw and parsed views
    return {"disk_available": state_str[2] == "1",
            "disk_in_open_tray": state_str[4] == "1",
            "disk_lifted": state_str[5] == "1",
            "tray_out": state_str[6] == "1"}


def _size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def _printable(b: bytes) -> str:
    return "".join(chr(c) if 32 <= c < 127 else "·" for c in b)


def _jsonable(value):
    try:
        json.dumps(value)
        return value
    except TypeError:
        return repr(value)


# Methods the GUI can call directly on the Nimbie
ACTIONS = {
    "get_state", "disk_available", "is_tray_out", "is_disk_in_open_tray",
    "place_disk", "lift_disk", "accept_disk", "reject_disk",
    "maybe_open_tray", "maybe_close_tray", "load_next_disk",
    "accept_current_disk", "reject_current_disk",
}


def status_code_table():
    rows = []
    for code, meaning in [("S07", "place_disk succeeded"), ("O", "lift / accept / reject succeeded"),
                          ("S00", ""), ("S03", ""), ("S10", ""), ("S12", ""), ("S14", ""), ("S99", "")]:
        decoded = Nimbie.decode_statuscode("AT+" + code)
        is_err = isinstance(decoded, Exception)
        rows.append({"code": "AT+" + code, "error": is_err,
                     "name": type(decoded).__name__ if is_err else "status",
                     "message": str(decoded), "note": meaning})
    return rows


# --------------------------------------------------------------------------
# HTTP layer
# --------------------------------------------------------------------------
def make_handler(ctl: Controller, token: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def _guard(self) -> bool:
            # Block DNS rebinding and cross-site requests: the page carries a
            # per-run token that other sites cannot read.
            port = self.server.server_port
            if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
                self._send(403, {"error": "bad host"})
                return False
            if self.path.startswith("/api/") and self.headers.get("X-Nimbie-Token") != token:
                self._send(403, {"error": "bad token"})
                return False
            return True

        def do_GET(self):
            if not self._guard():
                return
            path = self.path.split("?")[0]
            if path in STATIC:
                name, ctype = STATIC[path]
                with open(os.path.join(WEB_DIR, name), "rb") as f:
                    body = f.read()
                if name == "index.html":
                    body = body.replace(b"__TOKEN__", token.encode())
                self._send(200, body, ctype + "; charset=utf-8")
            elif path == "/api/status":
                since = int(self.path.partition("since=")[2] or 0)
                self._send(200, ctl.status(since))
            elif path == "/api/info":
                default_tray = "drutil" if platform.system() == "Darwin" else "eject"
                self._send(200, {
                    "has_pyusb": HAS_PYUSB, "platform": platform.system(),
                    "usb_detected": HAS_PYUSB and device_present(),
                    "default_tray": default_tray,
                    "tray_backends": [{"id": k, "label": v[0]} for k, v in TRAY_BACKENDS.items()]
                    + [{"id": "manual", "label": "Manual (prompt me)"}],
                    "codes": status_code_table(),
                    "default_dest": os.path.join(os.path.expanduser("~"), "Nimbie Copies"),
                    "auto_detect": copier.auto_detect_supported(),
                })
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            if not self._guard():
                return
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            try:
                self._send(200, self.route(self.path, body) or {"ok": True})
            except Exception as e:  # noqa: BLE001
                self._send(400, {"error": f"{type(e).__name__}: {e}"})

        def route(self, path, body):
            n = ctl.nimbie
            if path == "/api/connect":
                ctl.connect(body.get("mode", "sim"), body.get("tray", "sim"))
                ctl.poll_state()
            elif path == "/api/disconnect":
                ctl.disconnect()
            elif path == "/api/poll":
                ctl.poll_state()
            elif path == "/api/action":
                name = body.get("name")
                if name not in ACTIONS:
                    raise Exception(f"Unknown action {name}")
                ctl.start_job(f"{name}()", getattr(n, name) if n else None)
            elif path == "/api/tray":
                which = body.get("which")
                if which not in ("open", "close"):
                    raise Exception("which must be open or close")
                fn = n.open_tray_fn if which == "open" else n.close_tray_fn
                ctl.start_job(f"open_tray_fn()" if which == "open" else "close_tray_fn()", fn)
            elif path == "/api/raw":
                data = [int(b) & 0xFF for b in body.get("bytes", [])]
                if not 1 <= len(data) <= 6:
                    raise Exception("Send between 1 and 6 bytes")

                def raw():
                    status = n.send_command(*data)
                    if status.startswith("AT+"):
                        decoded = Nimbie.decode_statuscode(status)
                        kind = type(decoded).__name__ if isinstance(decoded, Exception) else "status"
                        return f"{status}  ({kind}: {decoded})"
                    return status
                ctl.start_job("send_command(" + ", ".join(f"0x{b:02X}" for b in data) + ")", raw)
            elif path == "/api/batch":
                ctl.start_batch(body)
            elif path == "/api/copy":
                ctl.start_copy(body)
            elif path == "/api/stop":
                ctl.stop()
            elif path == "/api/answer":
                if ctl.prompt and ctl.prompt["id"] == body.get("id"):
                    ctl.answer(body.get("value"), body.get("text"))
            elif path == "/api/sim":
                hw = ctl.hw
                if hw is None:
                    raise Exception("Simulator not connected")
                op = body.get("op")
                if op == "add":
                    hw.add_disks(int(body.get("count", 5)))
                    ctl.emit("sim", f"Operator loaded {body.get('count', 5)} disks into the input spindle")
                elif op == "clear":
                    hw.clear_bins()
                    ctl.emit("sim", "Operator emptied the accept and reject bins")
                elif op == "settings":
                    hw.latency = max(0.0, min(3.0, float(body.get("latency", hw.latency))))
                    hw.good_ratio = max(0.0, min(1.0, float(body.get("good_ratio", hw.good_ratio))))
                elif op == "reset":
                    if ctl.job:
                        raise Exception("Busy")
                    hw.reset()
                    ctl.emit("sim", "Simulator reset")
                else:
                    raise Exception("Unknown op")
                ctl.poll_state()
            else:
                raise Exception("Unknown endpoint")

    return Handler


def _ensure_system_path() -> None:
    """Make sure the OS's own tool folders are on PATH.

    The tray backends (drutil, eject), disc detection (diskutil, lsblk) and
    opening the browser (osascript on macOS) all run system programs. If the
    user's shell PATH has lost /usr/bin or /usr/sbin, add them back for this
    process so those programs are still found.
    """
    if os.name != "posix":
        return
    parts = [p for p in os.environ.get("PATH", "").split(os.pathsep) if p]
    missing = [d for d in ("/usr/bin", "/bin", "/usr/sbin", "/sbin")
               if d not in parts and os.path.isdir(d)]
    if missing:
        os.environ["PATH"] = os.pathsep.join(parts + missing)
        print(f"Note: added {', '.join(missing)} to PATH (missing from your shell's PATH)", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8021)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    _ensure_system_path()

    token = secrets.token_urlsafe(16)
    ctl = Controller()
    handler = make_handler(ctl, token)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    except OSError:
        print(f"Port {args.port} is in use; picking a free one", flush=True)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Nimbie GUI running at {url}  (Ctrl+C to quit)", flush=True)
    if not HAS_PYUSB:
        print("pyusb not installed: simulator mode only", flush=True)
    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nBye")


if __name__ == "__main__":
    main()
