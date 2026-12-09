#!/usr/bin/env python3
"""Capture a rectangular region of the screen for Viper.

Example:
    python screen_region_capture.py 100 200 800 600 -o capture.png
"""

from __future__ import annotations

import argparse
import ctypes
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

try:
    from PIL import Image, ImageGrab
except ImportError:
    raise SystemExit(
        "缺少 Pillow。请先运行：python -m pip install Pillow"
    ) from None


SUPPORTED_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}


class WindowSelectionCancelled(Exception):
    """The user cancelled the interactive window selection."""


@dataclass(frozen=True, slots=True)
class WindowTarget:
    handle: int
    title: str
    minimized: bool = False
    class_name: str = ""


def positive_int(value: str) -> int:
    """Parse an integer that must be greater than zero."""
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"必须是整数：{value!r}") from None

    if number <= 0:
        raise argparse.ArgumentTypeError("宽和高必须大于 0")
    return number


def non_negative_float(value: str) -> float:
    """Parse a floating-point number that cannot be negative."""
    try:
        number = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"必须是数字：{value!r}") from None

    if number < 0:
        raise argparse.ArgumentTypeError("延迟时间不能小于 0")
    return number


def parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="截取屏幕中指定矩形区域。区域格式：左上角 x、y、宽度、高度。",
        epilog=(
            "示例：python screen_region_capture.py 100 200 800 600 "
            "-o screenshot.png\n"
            "多显示器环境中，左侧/上侧屏幕的坐标可以是负数。"
        ),
    )
    parser.add_argument("x", type=int, help="截图区域左上角的横坐标")
    parser.add_argument("y", type=int, help="截图区域左上角的纵坐标")
    parser.add_argument("width", type=positive_int, help="截图区域宽度（像素）")
    parser.add_argument("height", type=positive_int, help="截图区域高度（像素）")
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        help="输出文件路径；默认保存为当前目录下的 screenshot_时间戳.png",
    )
    parser.add_argument(
        "--delay",
        type=non_negative_float,
        default=0.0,
        metavar="秒",
        help="截图前等待的秒数，默认 0",
    )
    return parser.parse_args()


def enable_windows_dpi_awareness() -> None:
    """Keep screen coordinates aligned with physical pixels on Windows."""
    if sys.platform != "win32":
        return

    user32 = ctypes.windll.user32
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except (AttributeError, OSError):
        try:
            user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def get_windows_virtual_screen() -> tuple[int, int, int, int] | None:
    """Return (left, top, width, height) for all Windows monitors."""
    if sys.platform != "win32":
        return None

    user32 = ctypes.windll.user32
    left = user32.GetSystemMetrics(76)   # SM_XVIRTUALSCREEN
    top = user32.GetSystemMetrics(77)    # SM_YVIRTUALSCREEN
    width = user32.GetSystemMetrics(78)  # SM_CXVIRTUALSCREEN
    height = user32.GetSystemMetrics(79) # SM_CYVIRTUALSCREEN
    return left, top, width, height


def validate_region(x: int, y: int, width: int, height: int) -> None:
    """Fail early when the region is outside the virtual desktop."""
    virtual_screen = get_windows_virtual_screen()
    if virtual_screen is None:
        return

    left, top, screen_width, screen_height = virtual_screen
    right = left + screen_width
    bottom = top + screen_height
    region_right = x + width
    region_bottom = y + height

    if x < left or y < top or region_right > right or region_bottom > bottom:
        raise ValueError(
            "截图区域超出屏幕范围。"
            f"当前可用区域：x={left}, y={top}, "
            f"width={screen_width}, height={screen_height}"
        )


def default_output_path() -> Path:
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    return Path.cwd() / f"screenshot_{timestamp}.png"


def capture_region(
    x: int,
    y: int,
    width: int,
    height: int,
    output: Path,
    delay: float = 0.0,
) -> Path:
    """Capture one screen region and save it to `output`."""
    validate_region(x, y, width, height)

    if delay:
        time.sleep(delay)

    right = x + width
    bottom = y + height
    image = ImageGrab.grab(
        bbox=(x, y, right, bottom),
        all_screens=sys.platform == "win32",
    )

    if image.size != (width, height):
        raise RuntimeError(
            "截图尺寸与请求不一致，可能是系统显示缩放导致。"
            f"请求 {width}x{height}，实际 {image.size[0]}x{image.size[1]}"
        )

    return save_image(image, output)


def save_image(image, output: Path) -> Path:
    """Save a captured image and return its absolute path."""
    output = output.expanduser()
    if not output.suffix:
        output = output.with_suffix(".png")
    if output.suffix.lower() not in SUPPORTED_SUFFIXES:
        supported = ", ".join(sorted(SUPPORTED_SUFFIXES))
        raise ValueError(f"不支持的图片格式 {output.suffix!r}，可用格式：{supported}")

    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output)
    return output.resolve()


def list_visible_windows() -> list[WindowTarget]:
    """Return visible top-level windows, including minimized windows."""
    if sys.platform != "win32":
        raise RuntimeError("窗口选择目前仅支持 Windows")

    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    dwmapi = ctypes.WinDLL("dwmapi")
    windows: list[WindowTarget] = []
    callback_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HWND,
        wintypes.LPARAM,
    )

    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [
        wintypes.HWND,
        wintypes.LPWSTR,
        ctypes.c_int,
    ]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [
        wintypes.HWND,
        wintypes.LPWSTR,
        ctypes.c_int,
    ]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL

    def visit_window(handle: int, _: int) -> bool:
        if not user32.IsWindowVisible(handle):
            return True

        title_length = user32.GetWindowTextLengthW(handle)
        if title_length <= 0:
            return True

        title_buffer = ctypes.create_unicode_buffer(title_length + 1)
        user32.GetWindowTextW(handle, title_buffer, title_length + 1)
        title = title_buffer.value.strip()
        if not title:
            return True

        class_buffer = ctypes.create_unicode_buffer(256)
        class_length = user32.GetClassNameW(handle, class_buffer, len(class_buffer))
        class_name = class_buffer.value.strip() if class_length else ""

        extended_style = user32.GetWindowLongW(handle, -20)  # GWL_EXSTYLE
        if extended_style & 0x00000080:  # WS_EX_TOOLWINDOW
            return True

        cloaked = wintypes.DWORD(0)
        try:
            result = dwmapi.DwmGetWindowAttribute(
                wintypes.HWND(handle),
                14,  # DWMWA_CLOAKED
                ctypes.byref(cloaked),
                ctypes.sizeof(cloaked),
            )
            if result == 0 and cloaked.value:
                return True
        except (AttributeError, OSError):
            pass

        rect = wintypes.RECT()
        if not user32.GetWindowRect(handle, ctypes.byref(rect)):
            return True
        if rect.right <= rect.left or rect.bottom <= rect.top:
            return True

        windows.append(
            WindowTarget(
                handle=int(handle),
                title=title,
                minimized=bool(user32.IsIconic(handle)),
                class_name=class_name,
            )
        )
        return True

    callback = callback_type(visit_window)
    if not user32.EnumWindows(callback, 0):
        error_code = ctypes.get_last_error()
        if error_code:
            raise RuntimeError(f"无法枚举窗口，Windows 错误码：{error_code}")

    return sorted(windows, key=lambda item: (item.title.casefold(), item.handle))


def select_window(
    title_hint: str = "",
    *,
    keyboard: bool = False,
    input_func: Callable[[str], str] = input,
    output_func: Callable[[str], None] = print,
) -> WindowTarget:
    """Select a window interactively, optionally filtering by a title hint."""
    windows = list_visible_windows()
    hint = title_hint.strip().casefold()
    if hint:
        exact_matches = [item for item in windows if item.title.casefold() == hint]
        candidates = exact_matches or [
            item for item in windows if hint in item.title.casefold()
        ]
        if not candidates:
            raise RuntimeError(f"找不到标题包含 {title_hint!r} 的可见窗口")
        if len(candidates) == 1:
            return candidates[0]
    else:
        candidates = windows

    if not candidates:
        raise RuntimeError("当前没有可截取的可见窗口")

    labels = [
        window.title + (" [已最小化]" if window.minimized else "")
        for window in candidates
    ]
    if keyboard:
        from .terminal_menu import choose_in_console

        choice = choose_in_console("窗口选择", labels)
        if choice is not None:
            return candidates[choice]

    output_func("请选择要截图的窗口：")
    for index, label in enumerate(labels, start=1):
        output_func(f"{index:>2}. {label}")

    while True:
        raw_choice = input_func("输入窗口编号（直接回车取消）：").strip()
        if not raw_choice:
            raise WindowSelectionCancelled("已取消窗口选择")
        try:
            choice = int(raw_choice)
        except ValueError:
            output_func("请输入有效编号。")
            continue
        if 1 <= choice <= len(candidates):
            return candidates[choice - 1]
        output_func(f"编号必须在 1 到 {len(candidates)} 之间。")


def ensure_window_exists(target: WindowTarget) -> None:
    """Raise if the selected window is closed or not visible."""
    if sys.platform != "win32":
        raise RuntimeError("窗口截图目前仅支持 Windows")

    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL

    if not user32.IsWindow(target.handle):
        raise RuntimeError(f"窗口已关闭：{target.title}")
    if not user32.IsWindowVisible(target.handle):
        raise RuntimeError(f"窗口当前不可见：{target.title}")


def validate_window(target: WindowTarget) -> None:
    """Raise unless the window is visible and available for visible-region capture."""
    ensure_window_exists(target)

    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    if user32.IsIconic(target.handle):
        raise RuntimeError(f"窗口已最小化：{target.title}")


def restore_window(target: WindowTarget) -> None:
    """Restore a minimized selected window before capture."""
    if sys.platform != "win32":
        raise RuntimeError("窗口截图目前仅支持 Windows")

    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL

    if not user32.IsWindow(target.handle):
        raise RuntimeError(f"窗口已关闭：{target.title}")
    if user32.IsIconic(target.handle):
        user32.ShowWindow(target.handle, 9)  # SW_RESTORE
        time.sleep(0.2)


def is_effectively_black(image: Image.Image) -> bool:
    """Return True when nearly every captured pixel is almost black."""
    grayscale = image.convert("L")
    histogram = grayscale.histogram()
    near_black_pixels = sum(histogram[:10])
    total_pixels = grayscale.width * grayscale.height
    return total_pixels > 0 and near_black_pixels / total_pixels >= 0.995


def capture_window_wgc(target: WindowTarget) -> Image.Image:
    """Capture a window through Windows Graphics Capture without changing z-order."""
    from ctypes import wintypes
    from wgc_python import WindowCapture

    ensure_window_exists(target)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [
        wintypes.HWND,
        wintypes.LPWSTR,
        ctypes.c_int,
    ]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [
        wintypes.HWND,
        wintypes.LPWSTR,
        ctypes.c_int,
    ]
    user32.GetClassNameW.restype = ctypes.c_int

    title_length = user32.GetWindowTextLengthW(target.handle)
    title_buffer = ctypes.create_unicode_buffer(title_length + 1)
    user32.GetWindowTextW(target.handle, title_buffer, title_length + 1)
    title = title_buffer.value.strip()

    class_buffer = ctypes.create_unicode_buffer(256)
    class_length = user32.GetClassNameW(target.handle, class_buffer, len(class_buffer))
    class_name = class_buffer.value.strip() if class_length else target.class_name
    if not title or not class_name:
        raise RuntimeError(f"无法获取窗口标题或类名：{target.title}")

    capture = WindowCapture(
        title,
        class_name,
        client_area_only=False,
        capture_cursor=False,
    )
    try:
        frame = capture.capture_one(timeout=3.0)
    finally:
        capture.close()
    if frame is None:
        raise RuntimeError("Windows Graphics Capture 未返回画面")
    if len(frame.shape) != 3 or frame.shape[2] < 3:
        raise RuntimeError(f"Windows Graphics Capture 返回格式异常：{frame.shape}")

    rgb = frame[:, :, [2, 1, 0]]
    return Image.fromarray(rgb, "RGB")


def capture_window_visible_region(target: WindowTarget) -> Image.Image:
    """Bring a GPU-backed window to the front and capture its visible region."""
    from ctypes import wintypes

    validate_window(target)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL

    rect = wintypes.RECT()
    if not user32.GetWindowRect(target.handle, ctypes.byref(rect)):
        raise RuntimeError(f"无法获取窗口位置：{target.title}")

    virtual_screen = get_windows_virtual_screen()
    if virtual_screen is None:
        raise RuntimeError("窗口截图目前仅支持 Windows")
    screen_left, screen_top, screen_width, screen_height = virtual_screen
    screen_right = screen_left + screen_width
    screen_bottom = screen_top + screen_height

    left = max(rect.left, screen_left)
    top = max(rect.top, screen_top)
    right = min(rect.right, screen_right)
    bottom = min(rect.bottom, screen_bottom)
    if right <= left or bottom <= top:
        raise RuntimeError(f"窗口不在任何可见屏幕内：{target.title}")

    ex_style = user32.GetWindowLongW(target.handle, -20)  # GWL_EXSTYLE
    was_topmost = bool(ex_style & 0x00000008)  # WS_EX_TOPMOST
    flags = 0x0002 | 0x0001 | 0x0010 | 0x0040
    user32.SetWindowPos(
        wintypes.HWND(target.handle),
        wintypes.HWND(-1),  # HWND_TOPMOST
        0,
        0,
        0,
        0,
        flags,
    )
    try:
        time.sleep(0.2)
        validate_window(target)
        return ImageGrab.grab(
            bbox=(left, top, right, bottom),
            all_screens=True,
        )
    finally:
        if not was_topmost:
            user32.SetWindowPos(
                wintypes.HWND(target.handle),
                wintypes.HWND(-2),  # HWND_NOTOPMOST
                0,
                0,
                0,
                0,
                flags,
            )


def capture_window(
    target: WindowTarget,
    output: Path,
    delay: float = 0.0,
    *,
    allow_visible_fallback: bool = False,
) -> Path:
    """Capture a window silently, with optional opt-in visible-region fallback."""
    ensure_window_exists(target)
    if delay:
        time.sleep(delay)
    ensure_window_exists(target)

    image: Image.Image | None = None
    wgc_error: Exception | None = None
    try:
        image = capture_window_wgc(target)
    except Exception as error:
        wgc_error = error

    if image is None or is_effectively_black(image):
        try:
            direct_image = ImageGrab.grab(window=target.handle)
        except OSError:
            direct_image = None
        if direct_image is not None and not is_effectively_black(direct_image):
            image = direct_image

    if image is None or is_effectively_black(image):
        if not allow_visible_fallback:
            details = f"；WGC：{wgc_error}" if wgc_error else ""
            raise RuntimeError(
                f"窗口 {target.title!r} 无法在后台捕获，已阻止会移动窗口的回退。"
                "如需允许临时置顶后截图，请在 .env 设置 "
                f"WINDOW_VISIBLE_FALLBACK=true{details}"
            )
        try:
            image = capture_window_visible_region(target)
        except (OSError, RuntimeError) as error:
            raise RuntimeError(f"无法截取窗口 {target.title!r}：{error}") from error

    if image.width <= 0 or image.height <= 0:
        raise RuntimeError(f"窗口截图尺寸无效：{target.title}")
    if is_effectively_black(image):
        raise RuntimeError(
            f"窗口 {target.title!r} 截图仍为全黑。"
            "请确认窗口未处于独占全屏或 DRM 保护模式。"
        )
    return save_image(image, output)


def main() -> int:
    args = parse_arguments()
    enable_windows_dpi_awareness()
    output = args.output if args.output is not None else default_output_path()

    try:
        saved_path = capture_region(
            args.x,
            args.y,
            args.width,
            args.height,
            output,
            args.delay,
        )
    except (ValueError, OSError, RuntimeError) as error:
        print(f"截图失败：{error}", file=sys.stderr)
        return 1

    print(f"已保存：{saved_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
