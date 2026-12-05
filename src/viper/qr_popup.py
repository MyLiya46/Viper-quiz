"""Standalone Tk window for displaying the Viper WeChat login QR code."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("image", type=Path)
    arguments = parser.parse_args(argv)

    try:
        import tkinter as tk

        from PIL import ImageTk

        from .qr_ui import build_qr_label

        root = tk.Tk()
        root.title("Viper - 微信扫码登录")
        root.configure(bg="white")
        root.resizable(False, False)
        root.attributes("-topmost", True)

        qr_label = build_qr_label(
            root,
            arguments.image,
            tk_module=tk,
            image_tk_module=ImageTk,
            background="white",
        )
        qr_label.pack(padx=18, pady=(18, 8))
        tk.Label(
            root,
            text="请使用微信扫码登录\n认证成功后此窗口会自动关闭",
            bg="white",
            fg="#222222",
            justify="center",
            font=("Microsoft YaHei UI", 11),
        ).pack(padx=18, pady=(0, 18))

        root.update_idletasks()
        width = root.winfo_reqwidth()
        height = root.winfo_reqheight()
        x = max((root.winfo_screenwidth() - width) // 2, 0)
        y = max((root.winfo_screenheight() - height) // 2, 0)
        root.geometry(f"+{x}+{y}")
        root.lift()
        root.mainloop()
        return 0
    except Exception as error:
        print(f"二维码弹窗打开失败：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
