"""AirPods head-mouse receiver for Windows.

Listens for head-motion packets from the iPad/iPhone app and moves the cursor
like a real mouse: turning your head moves it, holding still keeps it still.

    Turn head            -> move cursor (works across all monitors)
    AirPods press x1     -> left click      (sent by the app)
    AirPods press x2     -> right click
    AirPods press x3     -> double-click
    F8                   -> pause / resume
    F9                   -> bring the cursor to the middle of the main screen
    Ctrl+C               -> quit

Usage:
    python receiver.py                 # real mouse
    python receiver.py --dry-run       # print positions, don't touch the mouse
    python receiver.py --absolute      # old mode: head angle = cursor position
"""

from __future__ import annotations

import argparse
import json
import logging
import socket
import sys
import time
from collections import deque
from dataclasses import replace
from pathlib import Path

from head_mapper import (
    LEFT,
    RIGHT,
    GestureConfig,
    GestureState,
    MapperConfig,
    MapperState,
    RelativeConfig,
    RelativeState,
    Sample,
    recenter,
    rest_position,
    step_gestures,
    step_mapper,
    step_relative,
)
from mouse_win import VK_F6, VK_F7, VK_F8, VK_F9, HotkeyWatcher, PrintMouse, WindowsMouse
from protocol import MAX_PACKET_BYTES, Command, ProtocolError, parse_packet

DEFAULT_PORT = 5005
POLL_SECONDS = 0.05  # how often hotkeys are checked when no packets arrive
# Absolute mode only: the app's Start/Recenter buttons are tapped while looking
# at the iPad, so wait this long before taking the head direction as screen middle.
RECENTER_DELAY_SECONDS = 2.0
CURSOR_HISTORY_SECONDS = 1.5  # how much cursor history to keep for aiming clicks
SETTINGS_FILE = Path(__file__).with_name("airpods_mouse_settings.json")
SPEED_STEP = 1.25  # F6 / F7 change speed by this factor
SPEED_MIN, SPEED_MAX = 5.0, 400.0
CLICK_COMMANDS = {
    "left_click": (LEFT, 1),
    "right_click": (RIGHT, 1),
    "double_click": (LEFT, 2),
}

log = logging.getLogger("airpods-mouse")


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Use AirPods head tracking as a mouse.")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help="UDP port (default 5005)")
    p.add_argument("--allow", help="only accept packets from this device IP "
                   "(default: lock to the first device that sends data)")
    p.add_argument("--speed", type=float,
                   help="cursor pixels per degree of head turn (default: last F6/F7 "
                        "setting, else 40)")
    p.add_argument("--still", type=float, default=4.0,
                   help="head speed in deg/s needed to start moving; raise it if the "
                        "cursor still creeps, lower it for finer control (default 4)")
    p.add_argument("--absolute", action="store_true",
                   help="head angle sets cursor position (needs recentering) "
                        "instead of moving like a mouse")
    p.add_argument("--yaw-range", type=float, default=25.0,
                   help="absolute mode: degrees of head turn from center to screen edge")
    p.add_argument("--pitch-range", type=float, default=15.0,
                   help="absolute mode: degrees of head tilt from center to screen edge")
    p.add_argument("--smoothing", type=float, default=0.3,
                   help="absolute mode: 0..1, higher = snappier, lower = smoother")
    p.add_argument("--dead-zone", type=float, default=0.4,
                   help="absolute mode: degrees of wobble to ignore")
    p.add_argument("--invert-x", action="store_true", help="flip left/right")
    p.add_argument("--invert-y", action="store_true", help="flip up/down")
    p.add_argument("--head-clicks", action="store_true",
                   help="also click by nodding (left) or tilting the head (right)")
    p.add_argument("--dry-run", action="store_true", help="print instead of moving the mouse")
    p.add_argument("--seconds", type=float, help="stop after this many seconds (for testing)")
    p.add_argument("--debug", action="store_true", help="log raw head angles twice a second")
    args = p.parse_args(argv)
    if not 0 < args.smoothing <= 1:
        p.error("--smoothing must be between 0 and 1")
    if min(args.yaw_range, args.pitch_range, args.still) <= 0:
        p.error("--yaw-range, --pitch-range and --still must be positive")
    if args.speed is not None and not SPEED_MIN <= args.speed <= SPEED_MAX:
        p.error(f"--speed must be between {SPEED_MIN:g} and {SPEED_MAX:g}")
    return args


def load_saved_speed(path: Path = SETTINGS_FILE) -> float | None:
    """The speed last chosen with F6/F7, or None if there isn't a valid one."""
    try:
        speed = json.loads(path.read_text(encoding="utf-8"))["speed"]
    except FileNotFoundError:
        return None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log.warning("Ignoring unreadable settings file %s: %s", path, exc)
        return None
    if isinstance(speed, bool) or not isinstance(speed, (int, float)):
        log.warning("Ignoring settings file %s: speed is not a number", path)
        return None
    return min(SPEED_MAX, max(SPEED_MIN, float(speed)))


def save_speed(speed: float, path: Path = SETTINGS_FILE) -> None:
    try:
        path.write_text(json.dumps({"speed": round(speed, 1)}), encoding="utf-8")
    except OSError as exc:
        log.warning("Couldn't save speed to %s: %s", path, exc)


def local_ips() -> list[str]:
    try:
        _, _, addrs = socket.gethostbyname_ex(socket.gethostname())
    except OSError:
        return []
    return [a for a in addrs if not a.startswith("127.")]


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


class Receiver:
    """Glues the pure head logic to a mouse. Holds the only mutable state."""

    def __init__(self, mouse, mapper_cfg: MapperConfig, gesture_cfg: GestureConfig,
                 clicks_enabled: bool, debug: bool = False,
                 relative_cfg: RelativeConfig | None = None,
                 clock=time.monotonic) -> None:
        self._clock = clock
        self._history: deque[tuple[float, tuple[int, int]]] = deque()
        self._mouse = mouse
        self._mapper_cfg = mapper_cfg
        self._gesture_cfg = gesture_cfg
        self._clicks_enabled = clicks_enabled
        self._debug = debug
        self._relative_cfg = relative_cfg  # None = absolute mode
        bounds = getattr(mouse, "bounds", None)
        self._bounds = bounds() if bounds else (0, 0, mapper_cfg.screen_w - 1,
                                                mapper_cfg.screen_h - 1)
        self._mapper = MapperState()
        self._relative = RelativeState()
        self._gestures = GestureState()
        self._last_sample: Sample | None = None
        self._center_roll: float | None = None
        self._recenter_pending = relative_cfg is None  # absolute: first data is from Start
        self._recenter_at: float | None = None
        self._last_debug_t = float("-inf")
        self.paused = False

    def handle(self, message: Sample | Command) -> None:
        if isinstance(message, Command):
            self._handle_command(message.name)
        else:
            self._handle_sample(message)

    def recenter(self) -> None:
        sample = self._last_sample
        if sample is not None:
            self._center_roll = sample.roll
            self._mapper = recenter(sample)
        self._relative = RelativeState()
        self._gestures = GestureState()
        if self._relative_cfg is not None:
            self._mouse.move(self._mapper_cfg.screen_w // 2, self._mapper_cfg.screen_h // 2)
        log.info("Recentered")

    def adjust_speed(self, factor: float) -> float | None:
        """F6/F7: scale cursor speed (mouse-like mode only). Returns the new speed."""
        if self._relative_cfg is None:
            return None
        speed = min(SPEED_MAX, max(SPEED_MIN, self._relative_cfg.px_per_degree * factor))
        self._relative_cfg = replace(self._relative_cfg, px_per_degree=speed)
        log.info("Speed %.0f (F6 slower, F7 faster)", speed)
        return speed

    def set_paused(self, paused: bool) -> None:
        if paused == self.paused:
            return
        self.paused = paused
        if not paused and self._relative_cfg is None:
            self.recenter()  # absolute mode: resume from wherever you're now looking
        self._relative = RelativeState()
        log.info("Paused" if paused else "Resumed")

    # ----- commands -----

    def _handle_command(self, name: str) -> None:
        if name in CLICK_COMMANDS:
            self._click(*CLICK_COMMANDS[name])
        elif name == "recenter":
            if self._relative_cfg is None:
                self._recenter_pending = True  # give time to look at the PC
            else:
                self.recenter()
        elif name in ("pause", "resume"):
            self.set_paused(name == "pause")

    def _click(self, button: str, count: int) -> None:
        if self.paused:
            log.info("Ignored %s click while paused", button)
            return
        # Aim at where the cursor last rested, not where squeezing the stem nudged it.
        aim = rest_position(list(self._history), self._clock())
        if aim is not None and aim != self._mouse.position():
            self._mouse.move(*aim)
        for _ in range(count):
            self._mouse.click(button)
        log.info("%s %s at %s", button, "double-click" if count == 2 else "click",
                 aim or "current position")

    def _remember_cursor(self) -> None:
        now = self._clock()
        self._history.append((now, self._mouse.position()))
        while self._history and now - self._history[0][0] > CURSOR_HISTORY_SECONDS:
            self._history.popleft()

    # ----- head samples -----

    def _update_delayed_recenter(self, sample: Sample) -> None:
        if self._recenter_pending:
            self._recenter_pending = False
            self._recenter_at = sample.t + RECENTER_DELAY_SECONDS
            log.info("Look at the middle of your PC screen: recentering in %.0f s",
                     RECENTER_DELAY_SECONDS)
        if self._recenter_at is not None and sample.t >= self._recenter_at:
            self._recenter_at = None
            self.recenter()

    def _relative_target(self, sample: Sample) -> tuple[int, int] | None:
        self._relative, (dx, dy) = step_relative(self._relative, sample, self._relative_cfg)
        if dx == 0 and dy == 0:
            return None
        x, y = self._mouse.position()
        left, top, right, bottom = self._bounds
        return _clamp(x + dx, left, right), _clamp(y + dy, top, bottom)

    def _absolute_target(self, sample: Sample) -> tuple[int, int]:
        self._update_delayed_recenter(sample)
        self._mapper, cursor = step_mapper(self._mapper, sample, self._mapper_cfg)
        return cursor

    def _handle_sample(self, sample: Sample) -> None:
        self._last_sample = sample
        if self._center_roll is None:
            self._center_roll = sample.roll
        if self._relative_cfg is not None:
            target = self._relative_target(sample)
        else:
            target = self._absolute_target(sample)

        if self._debug and sample.t - self._last_debug_t >= 0.5:
            self._last_debug_t = sample.t
            log.info("raw yaw %7.1f  pitch %7.1f  roll %7.1f | move to %s",
                     sample.yaw, sample.pitch, sample.roll, target)
        if self.paused:
            return
        if target is not None:
            self._mouse.move(*target)
        self._remember_cursor()
        if self._clicks_enabled:
            self._head_gesture_click(sample, target)

    def _head_gesture_click(self, sample: Sample, target: tuple[int, int] | None) -> None:
        cursor = target if target is not None else self._mouse.position()
        # Measure tilt from the head's natural resting roll, not from zero.
        relative = replace(sample, roll=sample.roll - (self._center_roll or 0.0))
        self._gestures, click = step_gestures(self._gestures, relative, cursor, self._gesture_cfg)
        if click is not None:
            self._mouse.move(*click.position)
            self._mouse.click(click.button)
            log.info("%s click (head gesture) at %s", click.button, click.position)


def _handle_hotkeys(hotkeys: HotkeyWatcher, receiver: Receiver) -> None:
    for vk in hotkeys.pressed():
        if vk == VK_F8:
            receiver.set_paused(not receiver.paused)
        elif vk == VK_F9:
            receiver.recenter()
        elif vk in (VK_F6, VK_F7):
            speed = receiver.adjust_speed(SPEED_STEP if vk == VK_F7 else 1 / SPEED_STEP)
            if speed is not None:
                save_speed(speed)


def run(sock: socket.socket, receiver: Receiver, allow: str | None,
        seconds: float | None) -> None:
    hotkeys = HotkeyWatcher([VK_F6, VK_F7, VK_F8, VK_F9])
    locked_ip = allow
    deadline = time.monotonic() + seconds if seconds else None

    while deadline is None or time.monotonic() < deadline:
        _handle_hotkeys(hotkeys, receiver)
        try:
            data, (ip, _port) = sock.recvfrom(MAX_PACKET_BYTES + 1)
        except (socket.timeout, ConnectionResetError):
            continue  # nothing arrived (Windows also raises reset for UDP)

        if locked_ip is None:
            locked_ip = ip
            log.info("Connected to device at %s (ignoring other senders)", ip)
        if ip != locked_ip:
            log.debug("Ignored packet from %s", ip)
            continue

        try:
            message = parse_packet(data)
        except ProtocolError as exc:
            log.warning("Ignored bad packet from %s: %s", ip, exc)
            continue
        receiver.handle(message)


def build_receiver(args: argparse.Namespace, mouse) -> Receiver:
    width, height = mouse.screen_size()
    mapper_cfg = MapperConfig(
        screen_w=width, screen_h=height,
        yaw_range=args.yaw_range, pitch_range=args.pitch_range,
        dead_zone=args.dead_zone, smoothing=args.smoothing,
        invert_x=args.invert_x, invert_y=args.invert_y,
    )
    speed = args.speed or load_saved_speed() or RelativeConfig().px_per_degree
    relative_cfg = None if args.absolute else RelativeConfig(
        px_per_degree=speed, start_speed=args.still,
        stop_speed=args.still / 2, invert_x=args.invert_x, invert_y=args.invert_y,
    )
    return Receiver(mouse, mapper_cfg, GestureConfig(), args.head_clicks,
                    args.debug, relative_cfg)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s",
                        datefmt="%H:%M:%S")
    args = parse_args(argv)

    try:
        mouse = PrintMouse() if args.dry_run else WindowsMouse()
    except OSError as exc:
        log.error("%s", exc)
        return 1
    receiver = build_receiver(args, mouse)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.bind(("0.0.0.0", args.port))
    except OSError as exc:
        log.error("Can't listen on port %d: %s (is another receiver running?)", args.port, exc)
        return 1
    sock.settimeout(POLL_SECONDS)

    ips = ", ".join(local_ips()) or "unknown (run ipconfig)"
    log.info("Listening on UDP port %d. This PC's addresses: %s", args.port, ips)
    log.info("Mode: %s. F6/F7 = slower/faster, F8 = pause, F9 = cursor to middle, Ctrl+C = quit.",
             "absolute" if args.absolute else "mouse-like")

    try:
        with sock:
            run(sock, receiver, args.allow, args.seconds)
    except KeyboardInterrupt:
        log.info("Stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
