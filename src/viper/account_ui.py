"""Two-stage Tk UI for choosing a WeChat account and showing its QR code."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False),
        encoding="utf-8",
    )
    temporary.replace(path)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return payload if isinstance(payload, dict) else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("flow_dir", type=Path)
    arguments = parser.parse_args(argv)
    flow_dir = arguments.flow_dir.expanduser().resolve()
    initial = _read_json(flow_dir / "initial.json")
    if initial is None:
        print("账户选择界面缺少初始化数据。", file=sys.stderr)
        return 1

    try:
        import tkinter as tk
        from tkinter import ttk

        from PIL import ImageTk

        from .qr_ui import build_qr_label

        root = tk.Tk()
        root.title("Viper - 微信账号")
        root.configure(bg="#f5f7fa")
        root.resizable(False, False)
        root.attributes("-topmost", True)

        content = tk.Frame(root, bg="#f5f7fa", padx=22, pady=20)
        content.pack(fill="both", expand=True)
        status_var = tk.StringVar(value="请选择用于接收答案的微信账号")

        title = tk.Label(
            content,
            text="选择微信账号",
            bg="#f5f7fa",
            fg="#172033",
            font=("Microsoft YaHei UI", 16, "bold"),
        )
        title.pack(anchor="w", pady=(0, 8))
        status_label = tk.Label(
            content,
            textvariable=status_var,
            bg="#f5f7fa",
            fg="#526070",
            wraplength=480,
            justify="left",
            font=("Microsoft YaHei UI", 10),
        )
        status_label.pack(anchor="w", pady=(0, 16))

        accounts_frame = tk.Frame(content, bg="#f5f7fa")
        accounts_frame.pack(fill="x")
        qr_frame = tk.Frame(content, bg="#f5f7fa")
        command_marker: list[int] = []
        account_buttons: list[ttk.Button] = []

        def emit(payload: dict[str, Any]) -> None:
            _write_json(flow_dir / "event.json", payload)

        def choose_existing(path: str) -> None:
            emit({"event": "existing", "path": path})
            root.destroy()

        def choose_new() -> None:
            for button in [*account_buttons, new_button]:
                button.configure(state="disabled")
            status_var.set("正在申请微信登录二维码…")
            emit({"event": "new"})

        accounts = initial.get("accounts")
        if not isinstance(accounts, list) or not accounts:
            tk.Label(
                accounts_frame,
                text="没有检测到仍然有效的已登录微信。",
                bg="#f5f7fa",
                fg="#526070",
                font=("Microsoft YaHei UI", 10),
            ).pack(anchor="w", pady=(0, 10))
        else:
            for account in accounts:
                if not isinstance(account, dict):
                    continue
                path = str(account.get("path") or "")
                target_user_id = str(account.get("target_user_id") or "未绑定")
                bot_id = str(account.get("bot_id") or "未知")
                card = tk.Frame(
                    accounts_frame,
                    bg="white",
                    highlightbackground="#d9e0e8",
                    highlightthickness=1,
                    padx=10,
                    pady=8,
                )
                card.pack(fill="x", pady=5)
                if bool(account.get("last_used")):
                    tk.Label(
                        card,
                        text="上次使用",
                        bg="#e7f2ff",
                        fg="#1565c0",
                        padx=7,
                        pady=2,
                        font=("Microsoft YaHei UI", 9, "bold"),
                    ).pack(anchor="e", pady=(0, 5))
                nickname = str(account.get("nickname") or "未提供昵称")
                tk.Label(
                    card,
                    text=f"微信昵称：{nickname}",
                    bg="white",
                    fg="#172033",
                    wraplength=500,
                    justify="left",
                    font=("Microsoft YaHei UI", 10, "bold"),
                ).pack(anchor="w")
                tk.Label(
                    card,
                    text=f"微信用户 ID：{target_user_id}",
                    bg="white",
                    fg="#172033",
                    wraplength=500,
                    justify="left",
                    font=("Microsoft YaHei UI", 10, "bold"),
                ).pack(anchor="w")
                tk.Label(
                    card,
                    text=f"Bot ID：{bot_id}",
                    bg="white",
                    fg="#687586",
                    wraplength=500,
                    justify="left",
                    font=("Microsoft YaHei UI", 9),
                ).pack(anchor="w", pady=(3, 7))
                account_button = ttk.Button(
                    card,
                    text="使用此微信账号",
                    command=lambda path=path: choose_existing(path),
                )
                account_button.pack(anchor="e")
                account_buttons.append(account_button)

        new_button = ttk.Button(
            accounts_frame,
            text="重新扫码登录新的微信",
            command=choose_new,
        )
        new_button.pack(fill="x", pady=(12, 4))

        def render_qr(image_path: Path) -> None:
            accounts_frame.pack_forget()
            for child in qr_frame.winfo_children():
                child.destroy()
            qr_label = build_qr_label(
                qr_frame,
                image_path,
                tk_module=tk,
                image_tk_module=ImageTk,
                background="#f5f7fa",
            )
            qr_label.pack(pady=(2, 10))
            tk.Label(
                qr_frame,
                text="请使用微信扫码\n认证成功后窗口会自动关闭",
                bg="#f5f7fa",
                fg="#172033",
                font=("Microsoft YaHei UI", 11),
                justify="center",
            ).pack()
            qr_frame.pack(fill="both", expand=True)
            root.update_idletasks()
            width = root.winfo_reqwidth()
            height = root.winfo_reqheight()
            x = max((root.winfo_screenwidth() - width) // 2, 0)
            y = max((root.winfo_screenheight() - height) // 2, 0)
            root.geometry(f"+{x}+{y}")
            root.lift()

        def poll_commands() -> None:
            command_path = flow_dir / "command.json"
            try:
                modified = command_path.stat().st_mtime_ns
            except OSError:
                modified = 0
            if modified and modified != (command_marker[0] if command_marker else 0):
                command = _read_json(command_path)
                if command is not None:
                    command_marker[:] = [modified]
                    action = command.get("action")
                    if action == "show_qr":
                        render_qr(Path(str(command.get("path") or "")))
                    elif action == "status":
                        status_var.set(str(command.get("text") or ""))
                    elif action == "close":
                        root.destroy()
                        return
            root.after(100, poll_commands)

        root.protocol(
            "WM_DELETE_WINDOW",
            lambda: (emit({"event": "cancelled"}), root.destroy()),
        )
        root.after(100, poll_commands)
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
        _write_json(
            flow_dir / "event.json",
            {"event": "error", "message": str(error)},
        )
        print(f"微信账号 UI 打开失败：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
