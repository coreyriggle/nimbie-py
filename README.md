# nimbie-py
Python driver for acronova's nimbie NB21


# Using this Project
1. Edit `eject.py` to work with your operating system
2. In your own python source file, import Nimbie (`from driver import Nimbie` should do it). Then, instantiate `Nimbie` and call its `map_over_disks` or `map_over_disks_forever` function, passing it a callback that does whatever you need to do with each disk. The callback can return True or False to accept or reject the disk.

## GUI

```
python3 gui.py            # opens http://127.0.0.1:8021/ in your browser
python3 gui.py --port 9000 --no-browser
```

A local web control panel that uses every part of the driver:

- **Machine diagram and sensors**: a live view of the input stack, dropper, drive tray and bins, plus the four `get_state()` flags and the raw state string.
- **Controls**: the high-level sequences (`load_next_disk`, `accept_current_disk`, `reject_current_disk`), the dropper commands (`place_disk`, `lift_disk`, `accept_disk`, `reject_disk`), the tray functions and the query helpers.
- **Batch run**: `map_over_disks` and `map_over_disks_forever`, with a choice of callback: ask me, random, accept all, reject all, a shell command (exit status 0 accepts), or a simulated read. Includes Stop.
- **Raw commands**: send any 1–6 bytes with `send_command`.
- **Status codes**: what `decode_statuscode` returns for each code.
- **Log**: every USB packet sent and received, tray calls, callback decisions and errors.

Choose **Simulator** to try all of this without hardware ([simulator.py](simulator.py) answers the same USB packets as an NB21 and runs the unmodified driver). Choose **USB device** for a real NB21: this needs `pip install -r requirements.txt` and libusb. For tray control, pick `eject` (Linux), `drutil` (macOS), or Manual, which asks you to move the tray yourself.

The server listens only on 127.0.0.1. API calls require a token that is embedded in the page, so other websites can't send commands to it.

If anyone wants to clean this up and submit it to PyPi as a real package, feel free to. I unfortunately don't have time at the moment to do this myself.
