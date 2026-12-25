# AirPods Mouse

Move your Windows cursor by turning your head while wearing AirPods.

```
AirPods ──Bluetooth──► iPhone app ──Wi-Fi (UDP)──► Windows receiver ──► cursor
```

| Gesture | Action |
|---|---|
| Turn head left/right, up/down | Move cursor |
| Quick nod (down and back up) | Left click |
| Tilt head to a shoulder | Right click |
| **F8** on the PC | Pause / resume |
| **F9** on the PC | Recenter (wherever you look becomes screen middle) |

Requires AirPods with head tracking: AirPods Pro (1/2), AirPods 3rd/4th gen, or AirPods Max.

---

## Part 1 — Windows PC (5 minutes)

No packages to install: it uses only Python's standard library.

1. Open a terminal in `airpods-mouse\windows`.
2. Try it without an iPhone first:
   ```
   python receiver.py --dry-run          (terminal 1)
   python fake_sender.py                 (terminal 2)
   ```
   You should see `move ...` lines, then `CLICK left` and `CLICK right`.
3. Run it for real:
   ```
   python receiver.py
   ```
   It prints the PC's IP addresses. Use the one that starts with `192.168.` and
   belongs to your Wi-Fi (check with `ipconfig` → "Wireless LAN adapter Wi-Fi").
   Ignore `192.168.56.x` (VirtualBox) and `100.x.x.x` (VPN/Tailscale).
4. When Windows Firewall asks, allow Python on **Private networks**.
   Make sure your Wi-Fi is set to **Private** (Settings → Network → Wi-Fi → your network).

Tuning options (`python receiver.py --help` for all):

| Option | Effect |
|---|---|
| `--yaw-range 15` | Less head turning needed to cross the screen (default 25°) |
| `--pitch-range 10` | Less head tilting needed vertically (default 15°) |
| `--smoothing 0.15` | Smoother but laggier (default 0.3) |
| `--invert-x` / `--invert-y` | Flip a direction if it feels backwards |
| `--no-clicks` | Movement only, no nod/tilt clicks |
| `--allow 192.168.0.50` | Only accept your iPhone's IP |

By default the receiver locks onto the first device that sends it data and ignores
all others until restarted.

## Part 2 — iPhone app

The source is in `ios/AirPodsMouse/` (3 Swift files). Build it with **one** of:

### Option A: Mac with Xcode
1. Xcode → File → New → Project → iOS → **App**. Name: `AirPodsMouse`, Interface: SwiftUI.
2. Delete the generated `ContentView.swift` and `AirPodsMouseApp.swift`, then drag in
   the 3 files from `ios/AirPodsMouse/` (check "Copy items if needed").
3. Select the project → target → **Info** tab → add two rows:
   | Key | Value |
   |---|---|
   | `Privacy - Motion Usage Description` | `Reads AirPods head movement to control your PC's mouse.` |
   | `Privacy - Local Network Usage Description` | `Sends head movement to your PC on this Wi-Fi network.` |

   **The Motion key is required. Without it the app crashes when you press Start.**
4. **Signing & Capabilities** tab → Team → your Apple ID (a free account works).
5. Plug in the iPhone, select it as the run target, press ▶ Run.
6. First time only: on the iPhone, enable Settings → Privacy & Security → **Developer Mode**
   (restart), then Settings → General → VPN & Device Management → trust your developer certificate.

With a free Apple ID the app stops opening after 7 days. Just press Run in Xcode again.

### Option B: iPad with Swift Playgrounds
1. Swift Playgrounds → **+ App**.
2. Replace the starter files with the 3 Swift files (copy-paste the contents).
3. App Settings → Capabilities → add **Motion & Fitness** with the same description as above.
   (If a Local Network option is shown, add it too.)
4. Run it on the iPad, and pair the AirPods with the iPad instead of the iPhone.

## Part 3 — Use it

1. Put the AirPods in your ears (connected to the iPhone).
2. On the PC: `python receiver.py`
3. In the app: enter the PC's IP, port `5005`, tap **Start**, and allow the Motion and
   Local Network prompts.
4. Look at the middle of your screen and tap **Recenter** (or press F9 on the PC).
5. Turn your head to move, nod to click. Keep the app open on screen while you use it.

## Troubleshooting

| Problem | Fix |
|---|---|
| App says "Waiting for AirPods…" | Make sure the AirPods are in your ears and connected to this phone; your model needs head tracking |
| Numbers change in the app but the PC log shows nothing | Wrong IP, firewall blocked Python, or Wi-Fi is "Public". Also check both devices are on the same Wi-Fi (school/office Wi-Fi often blocks this) |
| Phone never asked for Local Network permission | Settings → AirPods Mouse → enable Local Network |
| Cursor moves the wrong way | `--invert-x` or `--invert-y` |
| Too sensitive / too slow | Lower or raise `--yaw-range` / `--pitch-range` |
| Accidental clicks | `--no-clicks`, or nod more deliberately (default: dip ≥10° and back within 0.6 s) |
| Cursor drifts over time | Press F9 / Recenter |

## Developer notes

- `windows/head_mapper.py`: pure logic (mapping, smoothing, dead zone, gestures)
- `windows/protocol.py`: validates the UDP JSON packets
- `windows/receiver.py`: UDP loop and hotkeys. `windows/mouse_win.py` handles Windows cursor calls
- Tests: `cd windows && python -m pytest`
