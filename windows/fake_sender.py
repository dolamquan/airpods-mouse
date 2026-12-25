"""Pretend to be the iPhone app, so the receiver can be tested without AirPods.

Plays a short script: look around in a circle, hold still, nod (left click),
tilt head (right click).

    python receiver.py --dry-run        # terminal 1
    python fake_sender.py               # terminal 2
"""

from __future__ import annotations

import argparse
import json
import math
import socket
import time

RATE_HZ = 25


def head_pose(t: float) -> tuple[float, float, float]:
    """Scripted head pose in degrees (yaw, pitch, roll) at time t seconds."""
    if t < 3.0:  # look around in a circle
        return 15 * math.sin(t * 2.0), 8 * math.cos(t * 2.0) - 8, 0.0
    if t < 4.0:  # hold still
        return 0.0, 0.0, 0.0
    if t < 4.4:  # nod: dip 15 degrees and come back
        return 0.0, -15 * math.sin((t - 4.0) / 0.4 * math.pi), 0.0
    if t < 5.5:  # hold still
        return 0.0, 0.0, 0.0
    if t < 6.0:  # tilt head to the right shoulder
        return 0.0, 0.0, 30.0
    return 0.0, 0.0, 0.0


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=5005)
    p.add_argument("--duration", type=float, default=7.0)
    args = p.parse_args()

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        target = (args.host, args.port)
        sock.sendto(json.dumps({"cmd": "recenter"}).encode(), target)
        start = time.monotonic()
        while (t := time.monotonic() - start) < args.duration:
            yaw, pitch, roll = head_pose(t)
            packet = {"t": t, "yaw": math.radians(yaw),
                      "pitch": math.radians(pitch), "roll": math.radians(roll)}
            sock.sendto(json.dumps(packet).encode(), target)
            time.sleep(1 / RATE_HZ)


if __name__ == "__main__":
    main()
