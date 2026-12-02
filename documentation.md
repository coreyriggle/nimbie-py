# nimbie-py documentation

nimbie-py controls the Acronova Nimbie NB21 disc autoloader: the robot that takes discs off a stack, places each one in an optical drive, and drops it into an accept or reject bin when you're done with it. macOS may list the unit as "NT21" from "AUTO DUPLICATOR". It's the same device (USB vendor `0x1723`, product `0x0945`).

The project has three parts:

1. **The driver** ([nimbie/driver.py](nimbie/driver.py)), a Python library for controlling the NB21 over USB.
2. **The simulator** ([nimbie/simulator.py](nimbie/simulator.py)), a software NB21 for trying everything without hardware.
3. **The web GUI** (`nimbie-gui`), a control panel in your browser, including the **Copy discs** run.

For installation, see [README.md](README.md).

---

## 1. The driver

```python
from nimbie.driver import Nimbie

def process_disk():
    # Read or rip the disc in the drive here.
    return True  # True accepts the disc, False rejects it

Nimbie().map_over_disks(process_disk)
```

The driver talks to the NB21 over USB using pyusb. libusb is bundled through the `libusb-package` dependency, so you don't install it separately.

### How the NB21 replies

Each command is sent as an 8-byte packet, with the command bytes in positions 2–7. The NB21 replies with several messages:

```
(empty)  "OK"  "{1100011xx}"  "AT+O"  (empty)
```

- `"OK"` means the command was received.
- `{…}` is the machine's state string.
- `AT+…` is the status code: success or an error.

The driver finds the status code and the state string wherever they appear after `"OK"`. It also still works with units that send the status code straight after `"OK"`.

### Low-level messaging

| Method | What it does |
|---|---|
| `send_command(*bytes)` | Sends up to 6 command bytes and returns the status code. The full reply is kept in `last_response`. |
| `get_response()`, `read()`, `read_data()` | Read the reply messages until an empty one. |
| `extract_statuscode(response)` | Returns the first `AT+` message after `"OK"`. |
| `extract_state_string(response)` | Returns the `{…}` state string after `"OK"`. |
| `decode_statuscode(code)` | Turns a status code into a message, or into an error (see below). |
| `try_command(*bytes)` | Sends a command and raises the error if the NB21 reports one. |

### Status codes

| Code | Meaning |
|---|---|
| `AT+O` | Success (lift, drop, place) |
| `AT+S07` | Disc placed on the tray |
| `AT+S00` | `NoDiskInTrayError`: the tray has no disc |
| `AT+S03` | `DropperError`: dropper problem, e.g. placing a disc while the dropper is still holding one |
| `AT+S10` | `TrayInvalidStateError`: the tray is open when it should be closed, or the reverse |
| `AT+S12` | `DiskInTrayError`: the tray already has a disc |
| `AT+S14` | `NoDiskError`: the input stack is empty |

All the errors are subclasses of `HardwareStateError`. If a reply has no `AT+` code at all, the driver raises a `ValueError` that shows what the NB21 actually sent.

### Dropper commands

Each is a single command to the NB21.

| Method | Bytes | What it does |
|---|---|---|
| `place_disk()` | `52 01` | Takes the next disc from the input stack and puts it on the open tray |
| `lift_disk()` | `47 01` | Picks the disc up off the open tray |
| `accept_disk()` | `52 02` | Drops the lifted disc into the accept bin (tray must be closed) |
| `reject_disk()` | `52 03` | Drops the lifted disc into the reject bin (tray must be closed) |

### Sensors

`get_state()` sends `43` and returns four flags read from the state string:

| Flag | Character | Meaning |
|---|---|---|
| `disk_available` | 2 | There are discs in the input stack |
| `disk_in_open_tray` | 4 | A disc is sitting on the open tray |
| `disk_lifted` | 5 | The dropper is holding a disc |
| `tray_out` | 6 | The drive tray is open |

Example: in `{1101011xx}`, discs are available, a disc is on the tray, nothing is lifted, and the tray is open.

There are also shortcuts: `get_state_string()` returns the raw string, and `disk_available()`, `is_tray_out()` and `is_disk_in_open_tray()` each return one flag.

### Tray control

The tray belongs to the optical drive, not the Nimbie, so the operating system opens and closes it. By default the driver picks the right command for the computer ([nimbie/eject.py](nimbie/eject.py)):

| System | Open | Close |
|---|---|---|
| macOS | `drutil tray eject` | `drutil tray close` |
| Linux and others | `eject` | `eject -t` |

To control the tray some other way, pass your own functions:

```python
Nimbie(open_tray_fn=my_open, close_tray_fn=my_close)
```

`maybe_open_tray()` and `maybe_close_tray()` check `tray_out` first and only move the tray if it needs to, so calling them twice does no harm.

### Higher-level sequences

| Method | Steps |
|---|---|
| `load_next_disk()` | open tray → place disc → close tray |
| `accept_current_disk()` | open tray → lift disc → close tray → drop into accept bin |
| `reject_current_disk()` | open tray → lift disc → close tray → drop into reject bin |
| `map_over_disks(func)` | Loads each disc in turn and calls `func()`. Returning `True` accepts the disc and `False` rejects it. Stops when the input stack is empty. |
| `map_over_disks_forever(func)` | Same, but when the stack runs out it waits for more discs, pauses 5 seconds so you can finish loading them, and continues. |

### Detection

`device_present()` reports whether an NB21 is plugged in, without opening or taking control of it. The GUI uses it to connect automatically.

---

## 2. The simulator

[nimbie/simulator.py](nimbie/simulator.py) is a software NB21:

- It replaces the USB connection and answers the same command packets in the same reply format as a real unit, state string included. The unmodified driver runs on top of it.
- It tracks the input stack, the tray, the dropper, and both bins, and returns the same error codes as the real machine when you do things in the wrong order.
- You can set how many discs are readable (`good_ratio`) and add a delay for movements (`latency`).
- It works even without pyusb installed.

To run a quick self-test:

```
python3 -m nimbie.simulator
```

---

## 3. The web GUI

```
nimbie-gui                        # opens http://127.0.0.1:8021/ in your browser
nimbie-gui --port 9000 --no-browser
python3 -m nimbie.gui             # same thing, if nimbie-gui isn't on your PATH
```

### Connecting

- **Automatic:** if an NB21 is plugged in when the page opens, the GUI selects **USB device** and connects by itself.
- **Device:** choose **Simulator** or **USB device**.
- **Tray control:** `drutil` (macOS), `eject` (Linux), or **Manual**, which asks you to open and close the tray yourself (use this on Windows). The right option for your system is preselected.

### Copy discs tab

Copies the files from every disc in the stack, one disc at a time:

1. Load the next disc into the drive.
2. Wait for the operating system to mount it.
3. Copy all its files into a new folder.
4. Unmount the disc.
5. Unload it into the **accept** bin if the copy worked, or the **reject** bin if it didn't.
6. Repeat until the stack is empty.

**Settings** (saved in your browser between visits):

| Setting | What it does |
|---|---|
| Save folders in | Where the folders are created. Default: `~/Nimbie Copies`. |
| Folder name | A pattern using `{label}` (the disc's name), `{n}` (its number in this run), `{date}` and `{time}`. Default: `{label}`. The tab shows an example as you type. |
| Ask me to name each folder | Pops up a box for each disc with the name filled in from the pattern. Edit it, or choose **Skip disc** to send the disc to the reject bin. |
| Disc location | Leave blank to find the disc automatically (macOS: `drutil` and `diskutil`; Linux: `lsblk`, mounting with `udisksctl` if needed). Set a path only if detection doesn't work, or on Windows (for example `D:\`). |
| Wait up to … s | How long to wait for the disc to mount before rejecting it as blank or unreadable. Default: 90 seconds. |
| Keep going | When the stack is empty, wait for more discs instead of stopping. |

**Folder names:**
- If a folder with the same name already exists, " (2)", " (3)" and so on is added.
- Characters that aren't allowed in folder names, such as `/` and `:`, are replaced with `_`.

**When something goes wrong:**

| Situation | Result |
|---|---|
| No disc mounts in time (blank, damaged, or not a data disc) | Disc goes to the reject bin |
| Some files can't be read | The rest are still copied; the disc goes to the reject bin and its folder is renamed "… (incomplete)" |
| You press **Stop** during a copy | The partial folder is renamed "… (incomplete)" |

**While it runs:** you see the disc name, what's happening now (waiting to mount, copying, unmounting), a progress bar with the current file, totals for copied and failed discs, and a table of each disc's result and folder.

**In simulator mode** nothing is read from a real disc. Each "copied" disc gets a folder containing a small `SIMULATED_DISC.txt` file, and unreadable simulated discs are rejected.

### Controls tab

Buttons for every driver function:
- the high-level sequences
- the four dropper commands
- open and close tray (always, or only if needed)
- the status queries

The result of each one is shown below the buttons. Using the dropper commands in the wrong order is a good way to see the error codes.

### Batch run tab

Runs `map_over_disks` (or `map_over_disks_forever`) with a choice of what decides accept or reject:

| Option | Decision |
|---|---|
| Simulated read | Accept readable simulated discs, reject bad ones (simulator only) |
| Ask me | A prompt for each disc |
| Random | Accept with a probability you set |
| Accept all / Reject all | Always the same |
| Shell command | Runs your command for each disc; exit code 0 accepts, anything else rejects |

You can also set the read time per disc. **Stop** ends the run.

### Raw commands tab

Send any 1–6 hex bytes (for example `52 01`) and see the decoded reply. Presets cover state, place, lift, accept and reject.

### Status codes tab

A table of what each `AT+` code means.

### Machine panel and sensors

- **Machine diagram:** a live picture of the input stack, dropper, drive tray and bins. On real hardware it shows only what the sensors report; bin counts and a disc inside a closed drive can't be sensed.
- **Sensors:** the four `get_state()` flags as lights, plus the raw state string. They update live when **Live** is ticked.
- **Simulator panel:** shown in simulator mode. Add discs, empty the bins, reset, and set movement time and readable percentage.

### Log

Every USB packet sent (`TX`) and received (`RX`), every tray command, every accept or reject decision, and every error, with timestamps. Tick **USB packets** to show or hide the raw packets, and **State polls** to include the background state checks. When something goes wrong, the log shows exactly what the NB21 sent.

### Security and startup

- The server listens only on `127.0.0.1`, so other computers can't reach it.
- Every API call needs a token embedded in the page, so other websites open in your browser can't send commands to it.
- If port 8021 is taken, it picks a free port and prints the address.
- At startup it makes sure the system folders `/usr/bin` and `/usr/sbin` are on its PATH, so `drutil`, `diskutil` and the browser launcher are still found if your shell's PATH is broken.

---

## Platform notes

**macOS:**
- Works as installed.
- The first time a copy reads a disc, macOS may ask to allow Terminal to access removable volumes. Allow it.
- If other apps open or pop up when a disc goes in, turn that off in the CDs & DVDs settings (set the actions to **Ignore**), if your macOS version has them, so they don't interrupt a run.

**Linux:**
- Add a udev rule so you don't need root to use the NB21:
  ```
  echo 'SUBSYSTEM=="usb", ATTR{idVendor}=="1723", ATTR{idProduct}=="0945", MODE="0666"' | sudo tee /etc/udev/rules.d/99-nimbie.rules
  sudo udevadm control --reload-rules
  ```
  Then unplug the NB21 and plug it back in.

**Windows:**
- Use [Zadig](https://zadig.akeo.ie) to assign the WinUSB driver to the NB21.
- Choose **Manual** tray control.
- In Copy discs, set **Disc location** to the drive letter, for example `D:\`.

**`nimbie-gui: command not found` after `pip install --user`:** pip put the command in a folder that isn't on your PATH (on macOS, `~/Library/Python/3.X/bin`). Run `python3 -m nimbie.gui` instead, or add that folder to your PATH, keeping the existing folders:

```
echo 'export PATH="$HOME/Library/Python/3.9/bin:$PATH"' >> ~/.zprofile
```

---

## Files

| File | Contents |
|---|---|
| [nimbie/driver.py](nimbie/driver.py) | The `Nimbie` class, errors, `device_present()` |
| [nimbie/eject.py](nimbie/eject.py) | Default tray commands for each OS |
| [nimbie/copier.py](nimbie/copier.py) | Disc detection, folder naming, file copying, unmounting |
| [nimbie/simulator.py](nimbie/simulator.py) | The simulated NB21 |
| [nimbie/gui.py](nimbie/gui.py) | The GUI's web server and run logic |
| [nimbie/web/](nimbie/web/) | The GUI page (HTML, JavaScript, CSS) |
| `driver.py`, `eject.py`, `gui.py` (top level) | Kept so older code using `from driver import Nimbie` still works |
