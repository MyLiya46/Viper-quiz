"""Viper command-line entry point."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

from .wechat_scheduler import main as wechat_main


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="viper",
        description="Viper 默认启动微信问答推送流程。",
    )
    parser.add_argument(
        "command",
        nargs="?",
        choices=("start",),
        default="start",
        help="运行模式，默认 start",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    build_parser().parse_args(argv)
    return wechat_main([])


if __name__ == "__main__":
    raise SystemExit(main())
