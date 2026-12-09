"""Single-choice keyboard menus for a Windows console."""

from __future__ import annotations

import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from shutil import get_terminal_size
from typing import TextIO
from unicodedata import combining, east_asian_width


class SelectionCancelled(Exception):
    """The user pressed Escape in a startup menu."""


@contextmanager
def _virtual_console() -> Iterator[TextIO | None]:
    output = sys.stdout
    if sys.platform != "win32" or not (sys.stdin.isatty() and output.isatty()):
        yield None
        return

    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32")
    get_mode = kernel.GetConsoleMode
    get_mode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    get_mode.restype = wintypes.BOOL
    set_mode = kernel.SetConsoleMode
    set_mode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    set_mode.restype = wintypes.BOOL

    handle = msvcrt.get_osfhandle(output.fileno())
    original_mode = wintypes.DWORD()
    processed_output = 0x0001
    virtual_terminal_processing = 0x0004
    if not get_mode(handle, ctypes.byref(original_mode)) or not set_mode(
        handle, original_mode.value | processed_output | virtual_terminal_processing
    ):
        yield None
        return

    try:
        yield output
    finally:
        set_mode(handle, original_mode.value)


def _fit_line(line: str, columns: int) -> str:
    visible: list[str] = []
    for character in line:
        if not character.isprintable():
            character = " "
        if not combining(character):
            columns -= 2 if east_asian_width(character) in {"W", "F"} else 1
        if columns < 0:
            break
        visible.append(character)
    return "".join(visible)


def choose_in_console(title: str, options: Sequence[str]) -> int | None:
    """Return the selected index, or None when the console cannot show a menu."""
    with _virtual_console() as output:
        if output is None:
            return None

        import msvcrt

        selected = 0
        clear = ""
        try:
            while True:
                columns, rows = get_terminal_size()
                page_size = max(1, min(10, rows - 3))
                start = selected // page_size * page_size
                stop = min(start + page_size, len(options))
                lines = [f"{title}  ({selected + 1}/{len(options)})"]
                lines.extend(
                    ("> " if index == selected else "  ") + options[index]
                    for index in range(start, stop)
                )
                lines.append("↑↓ 移动  ←→ 翻页  空格/Enter 确认  Esc 退出")
                page = "\n".join(_fit_line(line, columns - 1) for line in lines)
                output.write(clear + page + "\n")
                output.flush()
                clear = f"\x1b[{len(lines)}A\r\x1b[J"

                while not msvcrt.kbhit():
                    time.sleep(0.02)
                key = msvcrt.getwch()
                if key in {"\r", " "}:
                    return selected
                if key == "\x1b":
                    raise SelectionCancelled(f"已取消{title}")
                if key in {"\x00", "\xe0"}:
                    arrow = msvcrt.getwch()
                    if arrow == "H":
                        selected = (selected - 1) % len(options)
                    elif arrow == "P":
                        selected = (selected + 1) % len(options)
                    elif arrow == "K" and start > 0:
                        selected -= page_size
                    elif arrow == "M" and stop < len(options):
                        selected = min(selected + page_size, len(options) - 1)
        finally:
            output.write(clear)
            output.flush()
