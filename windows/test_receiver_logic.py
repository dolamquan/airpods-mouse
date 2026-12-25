"""Unit tests for the pure logic and the receiver glue. Run: python -m pytest"""

from __future__ import annotations

import json
import math

import pytest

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
    angles_to_screen,
    recenter,
    rest_position,
    step_gestures,
    step_mapper,
    step_relative,
    wrap_degrees,
)
from protocol import Command, ProtocolError, parse_packet
from receiver import Receiver, load_saved_speed, save_speed

SCREEN = MapperConfig(screen_w=1001, screen_h=501, smoothing=1.0, dead_zone=0.0)
CENTER = (500, 250)
RATE = 0.04  # 25 Hz


def feed(cfg: MapperConfig, poses: list[tuple[float, float]]) -> tuple[int, int]:
    state, cursor = MapperState(), CENTER
    for i, (yaw, pitch) in enumerate(poses):
        state, cursor = step_mapper(state, Sample(i * RATE, yaw, pitch, 0.0), cfg)
    return cursor


# ---------------- mapping ----------------

def test_first_sample_becomes_screen_center() -> None:
    assert feed(SCREEN, [(37.0, -12.0)]) == CENTER


def test_turning_head_left_moves_cursor_left_and_up_moves_up() -> None:
    x, y = feed(SCREEN, [(0, 0), (10, 5)])
    assert x < CENTER[0] and y < CENTER[1]


def test_cursor_clamps_at_screen_edges() -> None:
    assert feed(SCREEN, [(0, 0), (-90, -90)]) == (1000, 500)
    assert feed(SCREEN, [(0, 0), (90, 90)]) == (0, 0)


def test_invert_flags_flip_direction() -> None:
    cfg = MapperConfig(1001, 501, invert_x=True, invert_y=True)
    assert angles_to_screen(25, 15, cfg) == (1000, 500)


def test_yaw_wraps_across_180_degrees() -> None:
    assert wrap_degrees(190) == pytest.approx(-170)
    # centered at 179, going to -179 is a small 2 degree turn left (+yaw),
    # not a 358 degree turn that would slam the cursor into the screen edge
    x, _ = feed(SCREEN, [(179, 0), (-179, 0)])
    assert x == CENTER[0] - 40  # 2/25 of the 500 px half-width


def test_dead_zone_ignores_small_wobble() -> None:
    cfg = MapperConfig(1001, 501, smoothing=1.0, dead_zone=1.0)
    assert feed(cfg, [(0, 0), (0.5, -0.5), (-0.5, 0.5)]) == CENTER


def test_smoothing_moves_only_part_way_per_sample() -> None:
    cfg = MapperConfig(1001, 501, smoothing=0.5, dead_zone=0.0)
    x_smooth, _ = feed(cfg, [(0, 0), (-25, 0)])
    assert CENTER[0] < x_smooth < 1000


def test_recenter_uses_current_direction() -> None:
    state = recenter(Sample(0, 40, 10, 0))
    _, cursor = step_mapper(state, Sample(RATE, 40, 10, 0), SCREEN)
    assert cursor == CENTER


# ---------------- gestures ----------------

def run_gestures(pitches_rolls: list[tuple[float, float]], start_t: float = 10.0):
    state, clicks = GestureState(), []
    for i, (pitch, roll) in enumerate(pitches_rolls):
        cursor = (i, i)
        state, click = step_gestures(
            state, Sample(start_t + i * RATE, 0, pitch, roll), cursor, GestureConfig()
        )
        if click:
            clicks.append(click)
    return clicks


NOD = [(0, 0), (-8, 0), (-18, 0), (-9, 0), (-1, 0)]


def test_quick_nod_is_one_left_click_at_pre_nod_position() -> None:
    clicks = run_gestures(NOD)
    assert len(clicks) == 1
    assert clicks[0].button == LEFT and clicks[0].position == (0, 0)


def test_looking_down_and_staying_down_is_not_a_nod() -> None:
    assert run_gestures([(0, 0), (-8, 0), (-15, 0), (-15, 0), (-15, 0)]) == []


def test_small_dip_is_not_a_nod() -> None:
    assert run_gestures([(0, 0), (-3, 0), (-5, 0), (-2, 0), (0, 0)]) == []


def test_slow_dip_outside_window_is_not_a_nod() -> None:
    slow = [(-15 * math.sin(i / 40 * math.pi), 0) for i in range(41)]  # 1.6 s
    assert run_gestures(slow) == []


def test_two_nods_inside_cooldown_click_once() -> None:
    assert len(run_gestures(NOD + NOD)) == 1


def test_tilt_right_clicks_once_until_head_straightens() -> None:
    held_tilt = [(0, 30)] * 40  # 1.6 s, longer than the cooldown
    clicks = run_gestures([(0, 0)] + held_tilt)
    assert [c.button for c in clicks] == [RIGHT]


def test_tilt_rearms_after_straightening() -> None:
    tilt, straight = [(0, -30)] * 3, [(0, 0)] * 25  # 1 s straight > cooldown
    clicks = run_gestures(tilt + straight + tilt)
    assert [c.button for c in clicks] == [RIGHT, RIGHT]


# ---------------- protocol ----------------

def packet(obj) -> bytes:
    return json.dumps(obj).encode()


def test_parses_sample_and_converts_radians_to_degrees() -> None:
    s = parse_packet(packet({"t": 1.5, "yaw": math.pi / 2, "pitch": 0, "roll": -math.pi}))
    assert s == Sample(1.5, pytest.approx(90.0), 0.0, pytest.approx(-180.0))


def test_parses_known_commands() -> None:
    assert parse_packet(packet({"cmd": "recenter"})) == Command("recenter")


@pytest.mark.parametrize("data", [
    b"not json",
    b"\xff\xfe",
    packet([1, 2, 3]),
    packet({"cmd": "format_disk"}),
    packet({"t": 1, "yaw": "0", "pitch": 0, "roll": 0}),
    packet({"t": 1, "yaw": True, "pitch": 0, "roll": 0}),
    packet({"t": 1, "pitch": 0, "roll": 0}),
    b'{"t": 1, "yaw": NaN, "pitch": 0, "roll": 0}',
    b"x" * 600,
])
def test_rejects_bad_packets(data: bytes) -> None:
    with pytest.raises(ProtocolError):
        parse_packet(data)


# ---------------- receiver glue ----------------

class FakeMouse:
    def __init__(self) -> None:
        self.moves: list[tuple[int, int]] = []
        self.clicks: list[str] = []

    def position(self) -> tuple[int, int]:
        return self.moves[-1] if self.moves else CENTER

    def move(self, x: int, y: int) -> None:
        self.moves.append((x, y))

    def click(self, button: str) -> None:
        self.clicks.append(button)


def make_receiver(clicks: bool = True) -> tuple[Receiver, FakeMouse]:
    mouse = FakeMouse()
    return Receiver(mouse, SCREEN, GestureConfig(), clicks), mouse


def test_receiver_moves_mouse_and_clicks_on_nod() -> None:
    receiver, mouse = make_receiver()
    for i, (pitch, _) in enumerate(NOD):
        receiver.handle(Sample(i * RATE, 0, pitch, 0))
    assert mouse.moves and mouse.clicks == [LEFT]


def test_receiver_paused_does_not_move_mouse() -> None:
    receiver, mouse = make_receiver()
    receiver.handle(Command("pause"))
    receiver.handle(Sample(0, 10, 0, 0))
    assert mouse.moves == []


def test_receiver_resume_recenters_on_current_direction() -> None:
    receiver, mouse = make_receiver()
    receiver.handle(Sample(0, 0, 0, 0))
    receiver.handle(Command("pause"))
    receiver.handle(Sample(RATE, 20, 0, 0))
    receiver.handle(Command("resume"))
    receiver.handle(Sample(2 * RATE, 20, 0, 0))
    assert mouse.moves[-1] == CENTER


def test_receiver_recenters_two_seconds_after_start() -> None:
    # Start is tapped while looking at the iPad (yaw 40), then the user
    # turns to the PC (yaw 0). After the delay, yaw 0 must be screen middle.
    receiver, mouse = make_receiver(clicks=False)
    receiver.handle(Sample(0.0, 40, 0, 0))
    for i in range(1, 80):  # ~3.2 s looking at the PC
        receiver.handle(Sample(i * RATE, 0, 0, 0))
    assert mouse.moves[-1] == CENTER


def test_receiver_recenter_command_is_delayed() -> None:
    receiver, mouse = make_receiver(clicks=False)
    for i in range(80):
        receiver.handle(Sample(i * RATE, 0, 0, 0))
    receiver.handle(Command("recenter"))
    t0 = 80 * RATE
    receiver.handle(Sample(t0, 30, 0, 0))  # glancing at the iPad to tap the button
    assert mouse.moves[-1] != CENTER  # not recentered onto the iPad
    for i in range(1, 80):
        receiver.handle(Sample(t0 + i * RATE, -10, 0, 0))  # back to the PC
    assert mouse.moves[-1] == CENTER


def test_receiver_ignores_natural_head_roll_for_right_click() -> None:
    receiver, mouse = make_receiver()
    for i in range(80):  # head rests at 25 degrees roll: should never right-click
        receiver.handle(Sample(i * RATE, 0, 0, -25))
    assert mouse.clicks == []
    for i in range(80, 84):  # a real extra tilt does
        receiver.handle(Sample(i * RATE, 0, 0, -55))
    assert mouse.clicks == [RIGHT]


# ---------------- relative (mouse-like) mode ----------------

REL = RelativeConfig()


def feed_relative(poses: list[tuple[float, float]], cfg: RelativeConfig = REL):
    state, total = RelativeState(), [0, 0]
    for i, (yaw, pitch) in enumerate(poses):
        state, (dx, dy) = step_relative(state, Sample(i * RATE, yaw, pitch, 0), cfg)
        total[0] += dx
        total[1] += dy
    return tuple(total)


def test_relative_ignores_jitter_when_sitting_still() -> None:
    jitter = [(0.15 * math.sin(i * 1.7), 0.15 * math.cos(i * 2.3)) for i in range(200)]
    assert feed_relative(jitter) == (0, 0)


def test_relative_ignores_slow_sensor_drift() -> None:
    drift = [(i * RATE * 1.0, 0) for i in range(250)]  # 1 deg/s for 10 s
    assert feed_relative(drift) == (0, 0)


def test_relative_deliberate_turn_left_moves_cursor_left() -> None:
    turn = [(0, 0)] * 5 + [(i * 1.0, 0) for i in range(1, 21)] + [(20, 0)] * 10  # 25 deg/s
    dx, dy = feed_relative(turn)
    assert dx < -300 and dy == 0


def test_relative_head_up_moves_cursor_up() -> None:
    nod_up = [(0, 0)] * 5 + [(0, i * 1.0) for i in range(1, 11)] + [(0, 10)] * 10
    _, dy = feed_relative(nod_up)
    assert dy < -150


def test_relative_fast_turn_goes_further_than_slow_turn() -> None:
    slow = [(0, 0)] * 5 + [(i * 0.5, 0) for i in range(1, 41)] + [(20, 0)] * 10
    fast = [(0, 0)] * 5 + [(i * 4.0, 0) for i in range(1, 6)] + [(20, 0)] * 10
    assert abs(feed_relative(fast)[0]) > abs(feed_relative(slow)[0])


def test_relative_data_gap_does_not_jump() -> None:
    state, _ = step_relative(RelativeState(), Sample(0, 0, 0, 0), REL)
    state, delta = step_relative(state, Sample(5.0, 60, 0, 0), REL)  # 5 s later
    assert delta == (0, 0)


def make_relative_receiver(mouse: FakeMouse | None = None) -> tuple[Receiver, FakeMouse]:
    mouse = mouse or FakeMouse()
    receiver = Receiver(mouse, SCREEN, GestureConfig(), False, relative_cfg=REL)
    return receiver, mouse


def test_relative_receiver_moves_from_current_cursor_and_stays_still() -> None:
    receiver, mouse = make_relative_receiver()
    for i in range(30):
        receiver.handle(Sample(i * RATE, 0, 0, 0))
    assert mouse.moves == []  # sitting still: no movement at all
    for i in range(30, 45):
        receiver.handle(Sample(i * RATE, -(i - 29) * 1.0, 0, 0))  # turn right
    assert mouse.moves and mouse.moves[-1][0] > CENTER[0]


def test_relative_receiver_clamps_to_whole_desktop_bounds() -> None:
    class TwoScreens(FakeMouse):
        def bounds(self) -> tuple[int, int, int, int]:
            return (-1920, 0, 1000, 500)  # second monitor to the left

    receiver, mouse = make_relative_receiver(TwoScreens())
    for i in range(60):  # long fast turn left
        receiver.handle(Sample(i * RATE, i * 4.0, 0, 0))
    assert mouse.moves[-1][0] < 0  # reached the left monitor
    assert mouse.moves[-1][0] >= -1920


def test_relative_receiver_recenter_moves_cursor_to_main_screen_middle() -> None:
    receiver, mouse = make_relative_receiver()
    receiver.handle(Command("recenter"))
    assert mouse.moves[-1] == CENTER


@pytest.mark.parametrize("cmd, expected", [
    ("left_click", [LEFT]),
    ("right_click", [RIGHT]),
    ("double_click", [LEFT, LEFT]),
])
def test_airpods_press_commands_click(cmd: str, expected: list[str]) -> None:
    receiver, mouse = make_relative_receiver()
    receiver.handle(Command(cmd))
    assert mouse.clicks == expected


# ---------------- click aiming (stem squeeze jiggle + iOS press delay) ----------------

def test_rest_position_returns_spot_before_jiggle() -> None:
    history = [(i * 0.04, (100, 100)) for i in range(20)]  # resting 0.8 s
    history += [(0.8 + i * 0.04, (100 + 15 * i, 100)) for i in range(1, 8)]  # squeeze jiggle
    assert rest_position(history, now=1.15) == (100, 100)


def test_rest_position_none_while_continuously_moving() -> None:
    history = [(i * 0.04, (10 * i, 0)) for i in range(40)]
    assert rest_position(history, now=1.6) is None


def test_rest_position_ignores_rests_older_than_lookback() -> None:
    history = [(i * 0.04, (5, 5)) for i in range(10)]  # rested long ago
    history += [(0.4 + i * 0.04, (10 * i, 0)) for i in range(1, 50)]  # then kept moving
    assert rest_position(history, now=2.4) is None


def test_airpods_click_aims_at_resting_spot_not_jiggled_spot() -> None:
    now = [0.0]
    mouse = FakeMouse()
    receiver = Receiver(mouse, SCREEN, GestureConfig(), False, relative_cfg=REL,
                        clock=lambda: now[0])
    for i in range(25):  # head still for 1 s: cursor rests at CENTER
        now[0] = i * RATE
        receiver.handle(Sample(now[0], 0, 0, 0))
    for i in range(25, 35):  # squeezing the stem jerks the head
        now[0] = i * RATE
        receiver.handle(Sample(now[0], -(i - 24) * 2.0, 0, 0))
    assert mouse.position() != CENTER
    receiver.handle(Command("left_click"))
    assert mouse.position() == CENTER and mouse.clicks == [LEFT]


def test_airpods_press_ignored_while_paused() -> None:
    receiver, mouse = make_relative_receiver()
    receiver.handle(Command("pause"))
    receiver.handle(Command("left_click"))
    assert mouse.clicks == []


def test_receiver_no_clicks_option() -> None:
    receiver, mouse = make_receiver(clicks=False)
    for i, (pitch, _) in enumerate(NOD):
        receiver.handle(Sample(i * RATE, 0, pitch, 0))
    assert mouse.clicks == []


# ---------------- comfort: speed keys, saved speed, vertical boost ----------------

def test_adjust_speed_scales_and_clamps() -> None:
    receiver, _ = make_relative_receiver()
    assert receiver.adjust_speed(2.0) == pytest.approx(80.0)
    assert receiver.adjust_speed(100.0) == 400.0


def test_adjust_speed_does_nothing_in_absolute_mode() -> None:
    receiver, _ = make_receiver()
    assert receiver.adjust_speed(2.0) is None


def test_speed_setting_round_trips_through_file(tmp_path) -> None:
    path = tmp_path / "settings.json"
    save_speed(55.56, path)
    assert load_saved_speed(path) == pytest.approx(55.6)


def test_missing_or_broken_settings_file_is_ignored(tmp_path) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("{oops", encoding="utf-8")
    assert load_saved_speed(broken) is None
    assert load_saved_speed(tmp_path / "missing.json") is None


def test_vertical_head_moves_get_extra_gain() -> None:
    sideways = [(0, 0)] * 5 + [(i * 1.0, 0) for i in range(1, 11)] + [(10, 0)] * 10
    vertical = [(0, 0)] * 5 + [(0, i * 1.0) for i in range(1, 11)] + [(0, 10)] * 10
    assert abs(feed_relative(vertical)[1]) > 1.3 * abs(feed_relative(sideways)[0])
