# nimbie-py
Python driver and web control panel for Acronova's Nimbie NB21 disc autoloader.

## Install

You need Python 3.9 or newer. The easiest way is [pipx](https://pipx.pypa.io), which installs the `nimbie-gui` command in its own environment:

```
pipx install git+https://github.com/coreyriggle/nimbie-py
nimbie-gui
```

With plain pip, use a virtual environment:

```
python3 -m venv nimbie-env
nimbie-env/bin/pip install git+https://github.com/coreyriggle/nimbie-py
nimbie-env/bin/nimbie-gui
```

If you install with `pip install --user` (or pip falls back to a user install) and the shell can't find `nimbie-gui`, the folder pip put it in isn't on your PATH. Run `python3 -m nimbie.gui` instead, or use pipx.

To install a specific release, add its tag to the URL, for example `git+https://github.com/coreyriggle/nimbie-py@v0.1.0`.

libusb comes bundled through the `libusb-package` dependency, so you don't need to install it separately on macOS, Linux or Windows.

### Platform notes
- **Linux:** by default only root can open USB devices. To use the Nimbie as a normal user, add a udev rule, then unplug and replug it:
  ```
  echo 'SUBSYSTEM=="usb", ATTR{idVendor}=="1723", ATTR{idProduct}=="0945", MODE="0666"' | sudo tee /etc/udev/rules.d/99-nimbie.rules
  sudo udevadm control --reload-rules
  ```
- **Windows:** use [Zadig](https://zadig.akeo.ie) to assign the WinUSB driver to the Nimbie. The GUI has no built-in tray control on Windows, so choose Manual tray control.
- **macOS:** works as installed. Use the `drutil` tray control.

## GUI

```
nimbie-gui                      # opens http://127.0.0.1:8021/ in your browser
nimbie-gui --port 9000 --no-browser
```

A local web control panel that uses every part of the driver:

- **Copy discs**: loads each disc, waits for it to mount, copies its files into a new folder, unmounts it, and unloads it into the accept bin (copy worked) or reject bin (no disc mounted, unreadable files, or skipped). Then it loads the next disc. Folder names come from a pattern using `{label}` (the disc's volume name), `{n}`, `{date}` and `{time}`, or you can type a name for each disc. If a folder already exists, " (2)" is added. A copy that fails or is stopped partway is renamed "… (incomplete)". The disc is found automatically on macOS and Linux; elsewhere, or if detection fails, enter the path where the disc mounts.
- **Machine diagram and sensors**: a live view of the input stack, dropper, drive tray and bins, plus the four `get_state()` flags and the raw state string.
- **Controls**: the high-level sequences (`load_next_disk`, `accept_current_disk`, `reject_current_disk`), the dropper commands (`place_disk`, `lift_disk`, `accept_disk`, `reject_disk`), the tray functions and the query helpers.
- **Batch run**: `map_over_disks` and `map_over_disks_forever`, with a choice of callback: ask me, random, accept all, reject all, a shell command (exit status 0 accepts), or a simulated read. Includes Stop.
- **Raw commands**: send any 1–6 bytes with `send_command`.
- **Status codes**: what `decode_statuscode` returns for each code.
- **Log**: every USB packet sent and received, tray calls, callback decisions and errors.

Choose **Simulator** to try all of this without hardware ([nimbie/simulator.py](nimbie/simulator.py) answers the same USB packets as an NB21 and runs the unmodified driver). Choose **USB device** for a real NB21. For tray control, pick `eject` (Linux), `drutil` (macOS), or Manual, which asks you to move the tray yourself.

If port 8021 is taken, the GUI picks a free port and prints its address. The server listens only on 127.0.0.1, and API calls require a token embedded in the page, so other websites can't send commands to it.

## Using the driver in your own code

```python
from nimbie.driver import Nimbie

def process_disk():
    # Read or rip the disk in the drive here.
    return True  # True accepts the disk, False rejects it

Nimbie().map_over_disks(process_disk)
```

The tray belongs to the optical drive, so the OS opens and closes it. By default the driver uses `drutil tray eject` / `drutil tray close` on macOS and `eject` / `eject -t` on Linux. On another OS, or to control the tray some other way, pass your own functions:

```python
import subprocess
Nimbie(open_tray_fn=lambda: subprocess.run(["my-tray-tool", "open"], check=True),
       close_tray_fn=lambda: subprocess.run(["my-tray-tool", "close"], check=True))
```

Use `map_over_disks_forever` to wait for more disks after the input stack empties.

## Running from a source checkout

```
git clone https://github.com/coreyriggle/nimbie-py && cd nimbie-py
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/nimbie-gui
```

The top-level `driver.py`, `eject.py` and `gui.py` are kept so that older code using `from driver import Nimbie` still works.
