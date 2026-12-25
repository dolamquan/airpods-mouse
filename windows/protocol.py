"""Parse the UDP messages the iPhone app sends.

Each UDP packet is one small JSON object, either a head sample:
    {"t": 123.45, "yaw": 0.12, "pitch": -0.05, "roll": 0.01}   (radians)
or a command:
    {"cmd": "recenter"} | {"cmd": "pause"} | {"cmd": "resume"}
    {"cmd": "left_click"} | {"cmd": "right_click"} | {"cmd": "double_click"}
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass

from head_mapper import Sample

MAX_PACKET_BYTES = 512
COMMANDS = frozenset({
    "recenter", "pause", "resume",
    "left_click", "right_click", "double_click",  # AirPods stem presses / app buttons
})


class ProtocolError(ValueError):
    """Raised for any packet that isn't a valid sample or command."""


@dataclass(frozen=True)
class Command:
    name: str


def _finite_number(obj: dict, key: str) -> float:
    value = obj.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProtocolError(f"'{key}' must be a number")
    if not math.isfinite(value):
        raise ProtocolError(f"'{key}' must be finite")
    return float(value)


def parse_packet(data: bytes) -> Sample | Command:
    if len(data) > MAX_PACKET_BYTES:
        raise ProtocolError("packet too large")
    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError(f"not valid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise ProtocolError("packet must be a JSON object")

    if "cmd" in obj:
        name = obj["cmd"]
        if name not in COMMANDS:
            raise ProtocolError(f"unknown command: {name!r}")
        return Command(name)

    return Sample(
        t=_finite_number(obj, "t"),
        yaw=math.degrees(_finite_number(obj, "yaw")),
        pitch=math.degrees(_finite_number(obj, "pitch")),
        roll=math.degrees(_finite_number(obj, "roll")),
    )
