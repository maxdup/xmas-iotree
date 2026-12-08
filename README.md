# xmas-iotree

This project offers a straightforward Python runtime designed for managing positional LED sequences on Raspberry Pi controllers. It features a machine vision workflow for 3D LED position mapping, an intuitive runtime for creating dynamic LED sequences, and a webapp for uploading and switching between different LED sequences.

(This project was originally designed for setting up a Christmas tree with individually addressable LEDs. But it should work well enough for any 2D or 3D LED arrangement)

Largely inspired by Matt Parker's experiment. https://www.youtube.com/watch?v=v7eHTNm1YtU

## Write your own light sequence

You only need Python 3.8 or newer, and no tree to get started.

```sh
git clone https://github.com/maxdup/xmas-iotree.git && cd xmas-iotree
python tree.py new my_lights               # creates scripts/my_lights.py and scripts/my_lights.json
python tree.py sim scripts/my_lights.py    # opens a 3D preview in your browser
```

Edit `scripts/my_lights.py`, save, and run `sim` again. Without a tree, the simulator uses a made-up demo tree.

When you're on the same Wi-Fi as the tree:

```sh
python tree.py pull 192.168.3.129          # get the real tree's light layout (address is remembered)
python tree.py live scripts/my_lights.py   # run on your computer, shown on the real tree (Ctrl+C to stop)
python tree.py send scripts/my_lights.py   # test it, upload it to the tree and play it there
```

`send` first runs your script for 3 seconds without lights to catch crashes; `python tree.py check scripts/my_lights.py` does just that check. It also warns about Python syntax newer than the tree's Python 3.9.

Other commands: `python tree.py list`, `play NAME`, `stop`, and `pull --scripts` to download everyone's scripts. Run `python tree.py` for help. If the tree has an upload password, `tree.py` asks for it once and remembers it in `data/tree.json`.

### How a script works

```python
from _runtime import Runtime, NLED, COORDS

rt = Runtime()
while True:
    for i in range(NLED):        # NLED = number of lights
        x, y, z = COORDS[i]      # position of light i, each -1..1, z is up
        rt[i] = (255, 0, 0) if z > 0 else (0, 0, 255)   # (red, green, blue), 0-255
    rt.show()                    # send the frame
```

The scripts in `scripts/` are good examples, from simple (`twinkle.py`, `mo.py`) to 3D (`candy_cane.py`, `lighthouse.py`). Files starting with `_` are helpers, not sequences. Scripts that `import numpy` need `pip install numpy`.

### Script details (the .json sidecar)

Each script can have a `.json` file with the same name, shown on the tree's web page:

```json
{
  "title": "Candy cane",
  "author": "claude",
  "description": "Red and white stripes spiral around the tree.",
  "added": "2026-12-08",
  "tags": ["3D", "classic"]
}
```

Every field is optional. `python tree.py new` fills it in for you, and `send` uploads it along with the script.

## Live calibration (phone camera)

Instead of scanning one LED at a time from 4 fixed angles, every LED blinks its own index at once and a phone decodes them live while you walk around the tree. The tree shows its progress: lights go red → orange → yellow → green as they are located, so you just follow the red ones.

How it works:
- `calibration/protocol.py`: the blink code (sync flash + Manchester-coded index with parity, ~3 s per cycle).
- `webapp/src/calibrate/`: the phone page (`/calibrate`), which detects and decodes lights from the camera feed and posts one view per cycle.
- `calibration/live_engine.py`: runs on the Pi, drives the LEDs and solves 3D positions incrementally (`calibration/sfm.py`: PnP, triangulation and bundle adjustment, with the focal length estimated as it goes).
- On **Finish**, the result is written to `data/coordinates.json` in the same format as before, and the tree plays a sweep along the new coordinates so you can check it.

To calibrate:
1. Camera access needs a secure origin. In Chrome on Android, open `chrome://flags/#unsafely-treat-insecure-origin-as-secure`, add `http://<pi-address>` and relaunch.
2. Open `http://<pi-address>/calibrate`, tap **Start new calibration** and walk slowly around the tree in a dark room, holding steady for a moment now and then.

The settings panel has the light contrast and blink controls and, when the phone supports it, manual exposure/ISO and focus lock. Lower exposure until only the lights show.

To re-solve a saved session offline: `python calibration/solve_session.py -i calibration_session.json` (copy it from `data/` on the Pi).

Tests: `python calibration/test_sfm.py` (synthetic tree) and `npm test` in `webapp/` (synthetic camera frames).

## Set up the Pi

You need a Raspberry Pi with Raspberry Pi OS (tested on Raspbian 11 on a Pi 3) and a WS2811/WS2812 strip:

- **Data:** the strip's data line (DIN) goes to GPIO18 (pin 12), through a ~330 Ω resistor.
- **Ground:** the strip's ground is shared with the Pi (pin 6).
- **Power:** power the strip from its own 5 V supply, with a 1000 µF capacitor across it.

Set the number of lights in `config.py` (`NLED`), then on the Pi:

```sh
sudo git clone https://github.com/maxdup/xmas-iotree.git /var/www/xmas-iotree
sudo chown -R $USER /var/www/xmas-iotree
cd /var/www/xmas-iotree
sudo pi/setup.sh
```

`setup.sh` installs everything: Apache serves the page and API, RabbitMQ carries messages, and a `neopixel` service drives the lights. It's safe to run again.

The web page is built on your computer, because the Pi is too slow to build it. From your checkout, after pushing your branch:

```sh
pi/deploy.sh 192.168.3.129
```

This builds the page, updates the Pi's checkout to your branch, copies the build over and restarts the services.

### Security

Uploaded scripts run as root on the Pi, so anyone who can reach the tree can run code on it. On a home network that's usually fine. To lock it down, `setup.sh` offers an upload password (stored in `data/settings.json` on the Pi). With a password set:

- **Needs the password:** uploading scripts, editing their details, and replacing light positions.
- **Stays open:** playing and stopping scripts, live streaming and calibration.

Don't expose the tree to the internet.

### Troubleshooting

- **Lights don't respond:** check `sudo journalctl -u neopixel -f` on the Pi. A message like "Can't open /dev/mem" means the worker isn't running as root.
- **The page shows an error:** check `sudo tail /var/log/apache2/error.log`.
- **`tree.py` can't reach the tree:** make sure you're on the same Wi-Fi and that `http://<pi-address>` opens in a browser.
