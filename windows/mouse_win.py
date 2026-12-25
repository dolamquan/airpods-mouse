"""Thin wrappers over the Windows API (ctypes, no extra packages)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import sys

from head_mapper import LEFT

VK_F6 = 0x75
VK_F7 = 0x76
VK_F8 = 0x77
VK_F9 = 0x78

_LEFTDOWN, _LEFTUP = 0x0002, 0x0004
_RIGHTDOWN, _RIGHTUP = 0x0008, 0x0010
_KEY_DOWN_BIT = 0x8000
# GetSystemMetrics indexes for the virtual desktop spanning every monitor
_SM_XVIRTUALSCREEN, _SM_YVIRTUALSCREEN = 76, 77
_SM_CXVIRTUALSCREEN, _SM_CYVIRTUALSCREEN = 78, 79


def _user32():
    if sys.platform != "win32":
        raise OSError("mouse_win only works on Windows; use --dry-run elsewhere")
    return ctypes.windll.user32


class WindowsMouse:
    def __init__(self) -> None:
        self._u = _user32()
        # Without this, Windows display scaling (125%, 150%) shifts the cursor.
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except (AttributeError, OSError):
            self._u.SetProcessDPIAware()

    def screen_size(self) -> tuple[int, int]:
        return self._u.GetSystemMetrics(0), self._u.GetSystemMetrics(1)

    def bounds(self) -> tuple[int, int, int, int]:
        """(left, top, right, bottom) of the whole desktop across all monitors."""
        left = self._u.GetSystemMetrics(_SM_XVIRTUALSCREEN)
        top = self._u.GetSystemMetrics(_SM_YVIRTUALSCREEN)
        width = self._u.GetSystemMetrics(_SM_CXVIRTUALSCREEN)
        height = self._u.GetSystemMetrics(_SM_CYVIRTUALSCREEN)
        return left, top, left + width - 1, top + height - 1

    def position(self) -> tuple[int, int]:
        point = ctypes.wintypes.POINT()
        self._u.GetCursorPos(ctypes.byref(point))
        return point.x, point.y

    def move(self, x: int, y: int) -> None:
        self._u.SetCursorPos(int(x), int(y))

    def click(self, button: str) -> None:
        down, up = (_LEFTDOWN, _LEFTUP) if button == LEFT else (_RIGHTDOWN, _RIGHTUP)
        self._u.mouse_event(down, 0, 0, 0, 0)
        self._u.mouse_event(up, 0, 0, 0, 0)


class PrintMouse:
    """Stand-in for --dry-run: prints instead of touching the real cursor."""

    def __init__(self, size: tuple[int, int] = (1920, 1080)) -> None:
        self._size = size
        self._last: tuple[int, int] = (size[0] // 2, size[1] // 2)

    def screen_size(self) -> tuple[int, int]:
        return self._size

    def bounds(self) -> tuple[int, int, int, int]:
        return 0, 0, self._size[0] - 1, self._size[1] - 1

    def position(self) -> tuple[int, int]:
        return self._last

    def move(self, x: int, y: int) -> None:
        if (x, y) != self._last:
            self._last = (x, y)
            print(f"move  {x:5d} {y:5d}")

    def click(self, button: str) -> None:
        print(f"CLICK {button}")


class HotkeyWatcher:
    """Reports a key once per press (edge-triggered), polling GetAsyncKeyState."""

    def __init__(self, vk_codes: list[int]) -> None:
        self._u = _user32() if sys.platform == "win32" else None
        self._was_down = {vk: False for vk in vk_codes}

    def pressed(self) -> list[int]:
        if self._u is None:
            return []
        hits = []
        for vk, was_down in self._was_down.items():
            is_down = bool(self._u.GetAsyncKeyState(vk) & _KEY_DOWN_BIT)
            if is_down and not was_down:
                hits.append(vk)
            self._was_down[vk] = is_down
        return hits
