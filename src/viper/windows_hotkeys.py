"""Dispatch registered Windows hotkeys without taking keyboard focus."""

from __future__ import annotations

import asyncio
import ctypes
import sys
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from ctypes import wintypes


WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
MOD_NOREPEAT = 0x4000
MODIFIERS = {"ALT": 0x0001, "CTRL": 0x0002, "SHIFT": 0x0004}
VIRTUAL_KEYS = {
    **{key: ord(key) for key in "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"},
    **{f"F{number}": 0x6F + number for number in range(1, 25) if number != 12},
}


def parse_hotkey(chord: str) -> tuple[int, int]:
    *modifiers, key = (part.strip().upper() for part in chord.split("+"))
    if (
        not modifiers
        or len(set(modifiers)) != len(modifiers)
        or any(modifier not in MODIFIERS for modifier in modifiers)
        or key not in VIRTUAL_KEYS
    ):
        raise ValueError("请用 Ctrl、Alt 或 Shift 搭配一个字母、数字或功能键（F12 除外）")
    return MOD_NOREPEAT | sum(MODIFIERS[modifier] for modifier in modifiers), VIRTUAL_KEYS[key]


@contextmanager
def listen_hotkeys(
    bindings: Sequence[tuple[str, Callable[[], None]]],
    *,
    log: Callable[[str], None],
) -> Iterator[None]:
    if sys.platform != "win32":
        log("全局快捷键仅支持 Windows")
        yield
        return

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    loop = asyncio.get_running_loop()
    ready = threading.Event()
    stopping = threading.Event()

    def listen() -> None:
        callbacks: dict[int, Callable[[], None]] = {}
        message = wintypes.MSG()
        try:
            # Create the thread's message queue before the main thread can post WM_QUIT.
            user32.PeekMessageW(ctypes.byref(message), None, 0, 0, 0)
            ready.set()
            for key_id, (chord, callback) in enumerate(bindings, start=1):
                try:
                    modifiers, key = parse_hotkey(chord)
                except ValueError as error:
                    loop.call_soon_threadsafe(log, f"快捷键 {chord!r} 注册失败：{error}")
                    continue
                if not user32.RegisterHotKey(None, key_id, modifiers, key):
                    error = ctypes.WinError(ctypes.get_last_error())
                    loop.call_soon_threadsafe(log, f"快捷键 {chord!r} 注册失败：{error}")
                    continue
                callbacks[key_id] = callback
                loop.call_soon_threadsafe(log, f"已注册全局快捷键：{chord}")

            while callbacks and not stopping.is_set():
                status = user32.GetMessageW(ctypes.byref(message), None, 0, 0)
                if status < 0:
                    error = ctypes.WinError(ctypes.get_last_error())
                    loop.call_soon_threadsafe(log, f"全局快捷键监听失败：{error}")
                if status <= 0 or stopping.is_set():
                    break
                if message.message == WM_HOTKEY and message.wParam in callbacks:
                    loop.call_soon_threadsafe(callbacks[message.wParam])
        finally:
            for key_id in callbacks:
                user32.UnregisterHotKey(None, key_id)
            ready.set()

    thread = threading.Thread(target=listen, name="viper-hotkeys", daemon=True)
    thread.start()
    try:
        yield
    finally:
        stopping.set()
        if ready.wait(timeout=2) and thread.is_alive():
            user32.PostThreadMessageW(thread.native_id, WM_QUIT, 0, 0)
        thread.join(timeout=2)
        if thread.is_alive():
            log("全局快捷键监听未能及时退出")
