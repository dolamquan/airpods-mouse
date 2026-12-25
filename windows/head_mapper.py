"""Pure head-pose -> cursor logic.

No sockets, no OS calls: every function takes a state and returns a new
state, so all of this is unit-testable without AirPods or Windows.

Angle conventions (degrees, as sent by Apple's CMHeadphoneMotionManager):
    yaw   + = head turned left
    pitch + = head tilted up
    roll  either sign = head tilted toward a shoulder
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

LEFT = "left"
RIGHT = "right"


@dataclass(frozen=True)
class Sample:
    t: float  # seconds (any monotonic clock)
    yaw: float
    pitch: float
    roll: float


@dataclass(frozen=True)
class Click:
    button: str  # LEFT or RIGHT
    position: tuple[int, int]


# --------------------------------------------------------------------------
# Cursor mapping
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class MapperConfig:
    screen_w: int
    screen_h: int
    yaw_range: float = 25.0  # turn this far left/right to reach the screen edge
    pitch_range: float = 15.0  # tilt this far up/down to reach the screen edge
    dead_zone: float = 0.4  # ignore wobble smaller than this (degrees)
    smoothing: float = 0.3  # 0..1, higher = snappier, lower = smoother
    invert_x: bool = False
    invert_y: bool = False


@dataclass(frozen=True)
class MapperState:
    center_yaw: float | None = None  # None until the first sample arrives
    center_pitch: float = 0.0
    center_roll: float = 0.0  # how the head naturally sits; tilt is measured from here
    smooth_yaw: float = 0.0  # smoothed angle relative to center
    smooth_pitch: float = 0.0
    held_yaw: float = 0.0  # angle after the dead zone is applied
    held_pitch: float = 0.0


def wrap_degrees(angle: float) -> float:
    """Wrap an angle into [-180, 180) so turning past 180 degrees doesn't jump."""
    return (angle + 180.0) % 360.0 - 180.0


def recenter(sample: Sample) -> MapperState:
    """Make the current head direction the middle of the screen."""
    return MapperState(center_yaw=sample.yaw, center_pitch=sample.pitch, center_roll=sample.roll)


def _apply_dead_zone(held: float, target: float, dead_zone: float) -> float:
    """Hold still until the target moves past the dead zone, then trail it."""
    diff = target - held
    if diff > dead_zone:
        return target - dead_zone
    if diff < -dead_zone:
        return target + dead_zone
    return held


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def angles_to_screen(yaw: float, pitch: float, cfg: MapperConfig) -> tuple[int, int]:
    nx = _clamp(-yaw / cfg.yaw_range, -1.0, 1.0)  # head left -> cursor left
    ny = _clamp(-pitch / cfg.pitch_range, -1.0, 1.0)  # head up -> cursor up
    if cfg.invert_x:
        nx = -nx
    if cfg.invert_y:
        ny = -ny
    x = round((nx + 1.0) / 2.0 * (cfg.screen_w - 1))
    y = round((ny + 1.0) / 2.0 * (cfg.screen_h - 1))
    return x, y


def step_mapper(
    state: MapperState, sample: Sample, cfg: MapperConfig
) -> tuple[MapperState, tuple[int, int]]:
    """Feed one head sample, get the new state and the cursor position."""
    if state.center_yaw is None:
        state = recenter(sample)

    rel_yaw = wrap_degrees(sample.yaw - state.center_yaw)
    rel_pitch = sample.pitch - state.center_pitch

    a = cfg.smoothing
    smooth_yaw = state.smooth_yaw + a * (rel_yaw - state.smooth_yaw)
    smooth_pitch = state.smooth_pitch + a * (rel_pitch - state.smooth_pitch)

    held_yaw = _apply_dead_zone(state.held_yaw, smooth_yaw, cfg.dead_zone)
    held_pitch = _apply_dead_zone(state.held_pitch, smooth_pitch, cfg.dead_zone)

    new_state = replace(
        state,
        smooth_yaw=smooth_yaw,
        smooth_pitch=smooth_pitch,
        held_yaw=held_yaw,
        held_pitch=held_pitch,
    )
    return new_state, angles_to_screen(held_yaw, held_pitch, cfg)


# --------------------------------------------------------------------------
# Relative ("real mouse") mode: head *speed* moves the cursor
# --------------------------------------------------------------------------
# The cursor only moves while the head turns faster than a threshold, so
# breathing, jitter and slow sensor drift leave it perfectly still, and the
# head never needs recentering.


@dataclass(frozen=True)
class RelativeConfig:
    # Pointer acceleration, like a mouse: gain = px_per_degree * (speed / accel_speed),
    # clamped to [min_accel, max_accel]. Slow head moves aim precisely; a quick
    # small flick crosses the screen, so the neck never has to turn far.
    px_per_degree: float = 40.0  # cursor pixels per degree at accel_speed
    start_speed: float = 4.0  # deg/s the head must exceed before the cursor moves
    stop_speed: float = 2.0  # once moving, the cursor stops below this deg/s
    accel_speed: float = 20.0  # head speed (deg/s) where gain is exactly px_per_degree
    min_accel: float = 0.6  # slow, careful moves get this fraction (precision)
    max_accel: float = 5.0  # fast flicks get up to this multiple (distance)
    y_gain: float = 1.5  # extra vertical gain: nodding is more tiring than turning
    smoothing: float = 0.4  # 0..1, higher = snappier, lower = smoother
    max_gap: float = 0.3  # seconds; a longer gap in data restarts tracking
    invert_x: bool = False
    invert_y: bool = False


@dataclass(frozen=True)
class RelativeState:
    last_t: float | None = None
    smooth_yaw: float = 0.0
    smooth_pitch: float = 0.0
    moving: bool = False
    carry_x: float = 0.0  # sub-pixel remainders, so slow moves aren't lost
    carry_y: float = 0.0


def step_relative(
    state: RelativeState, sample: Sample, cfg: RelativeConfig
) -> tuple[RelativeState, tuple[int, int]]:
    """Feed one head sample, get the new state and how far to move the cursor (dx, dy)."""
    dt = sample.t - state.last_t if state.last_t is not None else 0.0
    if state.last_t is None or not 0.0 < dt <= cfg.max_gap:
        return RelativeState(sample.t, sample.yaw, sample.pitch), (0, 0)

    a = cfg.smoothing
    smooth_yaw = wrap_degrees(state.smooth_yaw + a * wrap_degrees(sample.yaw - state.smooth_yaw))
    smooth_pitch = state.smooth_pitch + a * (sample.pitch - state.smooth_pitch)
    d_yaw = wrap_degrees(smooth_yaw - state.smooth_yaw)
    d_pitch = smooth_pitch - state.smooth_pitch

    speed = math.hypot(d_yaw, d_pitch) / dt
    threshold = cfg.stop_speed if state.moving else cfg.start_speed
    if speed < threshold:
        return RelativeState(sample.t, smooth_yaw, smooth_pitch), (0, 0)

    accel = min(cfg.max_accel, max(cfg.min_accel, speed / cfg.accel_speed))
    gain = cfg.px_per_degree * accel
    sign_x = 1.0 if cfg.invert_x else -1.0  # head left (+yaw) -> cursor left
    sign_y = 1.0 if cfg.invert_y else -1.0  # head up (+pitch) -> cursor up
    fx = sign_x * d_yaw * gain + state.carry_x
    fy = sign_y * d_pitch * gain * cfg.y_gain + state.carry_y
    dx, dy = int(fx), int(fy)
    new_state = RelativeState(sample.t, smooth_yaw, smooth_pitch, True, fx - dx, fy - dy)
    return new_state, (dx, dy)


def rest_position(
    history: list[tuple[float, tuple[int, int]]],
    now: float,
    lookback: float = 1.0,
    still_for: float = 0.25,
    tolerance: int = 3,
) -> tuple[int, int] | None:
    """Where the cursor last sat still, for aiming clicks.

    Squeezing an AirPod stem jiggles the head, and iOS delivers a single press
    ~0.5 s late (it waits to rule out a double press), so by the time a click
    arrives the cursor has drifted off target. This returns the newest position,
    no older than `lookback` seconds, where the cursor had stayed within
    `tolerance` px for at least `still_for` seconds. None if there is none.
    """
    if not history:
        return None
    first_t = history[0][0]
    for t, pos in reversed(history):
        if now - t > lookback:
            break
        if t - still_for < first_t:
            continue  # not enough history before this point to judge
        window = [p for tt, p in history if t - still_for <= tt <= t]
        if all(abs(p[0] - pos[0]) <= tolerance and abs(p[1] - pos[1]) <= tolerance
               for p in window):
            return pos
    return None


# --------------------------------------------------------------------------
# Gestures: nod = left click, tilt head to a shoulder = right click
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class GestureConfig:
    nod_depth: float = 15.0  # head must dip at least this far (degrees)
    nod_window: float = 0.6  # ...and come back up within this many seconds
    nod_return: float = 4.0  # "back up" = within this many degrees of the start
    # Tilt is measured from the head's natural resting roll (captured at recenter),
    # because AirPods often report 20+ degrees of roll with the head held straight.
    tilt_angle: float = 25.0  # extra shoulder tilt that triggers a right click
    tilt_rearm: float = 10.0  # head must straighten below this before next tilt
    cooldown: float = 0.8  # minimum seconds between any two clicks


@dataclass(frozen=True)
class GestureState:
    # recent (time, pitch, cursor position) entries inside the nod window
    history: tuple[tuple[float, float, tuple[int, int]], ...] = ()
    last_click_t: float = -math.inf
    tilt_armed: bool = True


def _is_nod(
    history: tuple[tuple[float, float, tuple[int, int]], ...], cfg: GestureConfig
) -> bool:
    if len(history) < 3:
        return False
    start_pitch = history[0][1]
    now_pitch = history[-1][1]
    lowest = min(entry[1] for entry in history)
    dipped = start_pitch - lowest >= cfg.nod_depth
    came_back = abs(now_pitch - start_pitch) <= cfg.nod_return
    return dipped and came_back


def step_gestures(
    state: GestureState, sample: Sample, cursor: tuple[int, int], cfg: GestureConfig
) -> tuple[GestureState, Click | None]:
    """Feed one head sample, get the new state and a click if a gesture finished."""
    recent = tuple(h for h in state.history if sample.t - h[0] <= cfg.nod_window)
    history = recent + ((sample.t, sample.pitch, cursor),)
    in_cooldown = sample.t - state.last_click_t < cfg.cooldown

    roll = abs(sample.roll)
    tilt_armed = state.tilt_armed or roll < cfg.tilt_rearm

    if not in_cooldown and tilt_armed and roll >= cfg.tilt_angle:
        return GestureState((), sample.t, False), Click(RIGHT, cursor)

    if not in_cooldown and _is_nod(history, cfg):
        # Click where the cursor was *before* the nod moved it.
        return GestureState((), sample.t, tilt_armed), Click(LEFT, history[0][2])

    return GestureState(history, state.last_click_t, tilt_armed), None
