"""A software model of the Acronova Nimbie NB21 for demos and testing.

The simulator works at the USB endpoint level: it replaces the device's IN
and OUT endpoints with fakes that answer the same 8-byte command packets the
real hardware does, using the same reply sequence (empty message, "OK", then
a status code). Every method of `driver.Nimbie` (send_command, get_response,
extract_statuscode, decode_statuscode, try_command, the high-level helpers
and map_over_disks) runs unmodified on top of it.

pyusb is not needed to use the simulator: if it is missing, a minimal stand-in
for the `usb` package is installed so that `nimbie.driver` can still be imported.
"""

import random
import sys
import threading
import time
import types
from array import array
from collections import deque
from typing import Dict, List, Optional


def ensure_driver_importable() -> bool:
    """Make `import nimbie.driver` work. Returns True if real pyusb is available."""
    try:
        import usb.core  # noqa: F401
        import usb.util  # noqa: F401
        return True
    except ImportError:
        pass

    import array as array_module

    usb = types.ModuleType("usb")
    core = types.ModuleType("usb.core")
    util = types.ModuleType("usb.util")

    def find(*_args, **_kwargs):
        return None  # No real devices without pyusb

    core.find = find
    util.array = array_module
    util.ENDPOINT_IN = 0x80
    util.ENDPOINT_OUT = 0x00
    util.endpoint_direction = lambda address: address & 0x80
    util.find_descriptor = lambda *_a, **_k: None
    usb.core = core
    usb.util = util
    sys.modules.update({"usb": usb, "usb.core": core, "usb.util": util})
    return False


HAS_PYUSB = ensure_driver_importable()
from .driver import Nimbie  # noqa: E402


class SimulatedHardware:
    """Mechanical state of a simulated NB21 and its command handler."""

    def __init__(self, disks: int = 6, good_ratio: float = 0.8, latency: float = 0.4):
        self.lock = threading.RLock()
        self.latency = latency
        self.good_ratio = good_ratio
        self._next_id = 1
        self.queue: List[Dict] = []
        self.accepted: List[Dict] = []
        self.rejected: List[Dict] = []
        self.tray_out = False
        self.tray_disk: Optional[Dict] = None
        self.lifted_disk: Optional[Dict] = None
        self.outbox: deque = deque()
        self.add_disks(disks)

    # ----- operator actions (outside the USB protocol) ---------------------
    def add_disks(self, count: int, good_ratio: Optional[float] = None) -> None:
        ratio = self.good_ratio if good_ratio is None else good_ratio
        with self.lock:
            for _ in range(count):
                self.queue.append({"id": self._next_id, "good": random.random() < ratio})
                self._next_id += 1

    def clear_bins(self) -> None:
        with self.lock:
            self.accepted.clear()
            self.rejected.clear()

    def reset(self) -> None:
        with self.lock:
            self.queue.clear()
            self.accepted.clear()
            self.rejected.clear()
            self.tray_out = False
            self.tray_disk = None
            self.lifted_disk = None
            self.outbox.clear()
            self._next_id = 1
            self.add_disks(6)

    def snapshot(self) -> Dict:
        with self.lock:
            return {
                "queue": len(self.queue),
                "accepted": len(self.accepted),
                "rejected": len(self.rejected),
                "accepted_ids": [d["id"] for d in self.accepted],
                "rejected_ids": [d["id"] for d in self.rejected],
                "tray_out": self.tray_out,
                "tray_disk": self.tray_disk,
                "lifted_disk": self.lifted_disk,
                "latency": self.latency,
                "good_ratio": self.good_ratio,
            }

    def current_disk(self) -> Optional[Dict]:
        """The disk in the drive (what a 'read' would see)."""
        with self.lock:
            return self.tray_disk

    # ----- optical drive tray (driven by the OS, not by the Nimbie) --------
    def open_tray(self) -> None:
        time.sleep(self.latency)
        with self.lock:
            self.tray_out = True

    def close_tray(self) -> None:
        time.sleep(self.latency)
        with self.lock:
            self.tray_out = False

    # ----- USB protocol ----------------------------------------------------
    def state_string(self) -> str:
        # Same layout as a real NB21, e.g. "{1100011xx}".
        # driver.get_state reads characters 2, 4, 5 and 6 of this string
        bit = lambda b: "1" if b else "0"
        return ("{1"
                + bit(bool(self.queue)) + "0"
                + bit(self.tray_disk is not None and self.tray_out)
                + bit(self.lifted_disk is not None)
                + bit(self.tray_out) + "1xx}")

    def execute(self, cmd: bytes) -> str:
        op, arg = cmd[0], cmd[1]
        if op == 0x43:  # 'C': query state
            return "AT+O"

        time.sleep(self.latency)  # mechanical movement
        if op == 0x52 and arg == 0x01:  # place next disk on tray
            if not self.tray_out:
                return "AT+S10"
            if self.tray_disk is not None:
                return "AT+S12"
            if self.lifted_disk is not None:
                return "AT+S03"
            if not self.queue:
                return "AT+S14"
            self.tray_disk = self.queue.pop(0)
            return "AT+S07"
        if op == 0x47 and arg == 0x01:  # 'G': lift disk from tray
            if not self.tray_out:
                return "AT+S10"
            if self.lifted_disk is not None:
                return "AT+S03"
            if self.tray_disk is None:
                return "AT+S00"
            self.lifted_disk, self.tray_disk = self.tray_disk, None
            return "AT+O"
        if op == 0x52 and arg in (0x02, 0x03):  # drop to accept/reject
            if self.lifted_disk is None:
                return "AT+S03"
            if self.tray_out:
                return "AT+S10"  # tray must be closed for the disk to fall past it
            (self.accepted if arg == 0x02 else self.rejected).append(self.lifted_disk)
            self.lifted_disk = None
            return "AT+O"
        return "AT+S99"  # unrecognised command

    def receive(self, packet) -> None:
        packet = bytes(packet)
        with self.lock:
            status = self.execute(packet[2:8])
            # Same sequence a real NB21 sends: empty, "OK", the state string
            # (after the command has run), the status code, empty
            for message in ("", "OK", self.state_string(), status, ""):
                data = array("B", message.encode("ascii") + b"\0") if message else array("B")
                self.outbox.append(data)


class _SimOutEndpoint:
    def __init__(self, hw: SimulatedHardware):
        self.hw = hw

    def write(self, data, timeout=None) -> int:
        self.hw.receive(data)
        return len(data)


class _SimInEndpoint:
    def __init__(self, hw: SimulatedHardware):
        self.hw = hw

    def read(self, size, timeout=None):
        with self.hw.lock:
            if self.hw.outbox:
                return self.hw.outbox.popleft()
        return array("B")


class SimulatedNimbie(Nimbie):
    """A `driver.Nimbie` wired to a SimulatedHardware instead of USB."""

    def __init__(self, hw: Optional[SimulatedHardware] = None,
                 open_tray_fn=None, close_tray_fn=None):
        self.hw = hw or SimulatedHardware()
        self.open_tray_fn = open_tray_fn or self.hw.open_tray
        self.close_tray_fn = close_tray_fn or self.hw.close_tray
        self.in_ep = _SimInEndpoint(self.hw)
        self.out_ep = _SimOutEndpoint(self.hw)


if __name__ == "__main__":
    # Quick self-test (python -m nimbie.simulator): run map_over_disks over a simulated stack
    hw = SimulatedHardware(disks=5, latency=0)
    n = SimulatedNimbie(hw)
    n.map_over_disks(lambda: hw.current_disk()["good"])
    s = hw.snapshot()
    print(f"accepted={s['accepted_ids']} rejected={s['rejected_ids']} queue={s['queue']}")
