#!/usr/bin/env python3
"""Viper: run screenshot-and-LLM analysis on the configured interval."""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Callable

from .screen_analysis import (
    AnalysisError,
    AnalysisResult,
    analyze_screen,
    load_analysis_prompt,
    require_api_key,
    resolve_window_config,
)
from .screen_region_capture import WindowSelectionCancelled
from .settings import (
    AnalysisConfig,
    AppSettings,
    SettingsError,
    load_settings,
)


Analyzer = Callable[[AnalysisConfig], AnalysisResult]


def build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        description=(
            "读取项目根目录 .env 中的配置，定时截图并发送给 LLM。"
        )
    )


def append_log(log_path: Path, message: str) -> None:
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    line = f"[{timestamp}] {message}"
    print(line, flush=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log_file:
        log_file.write(f"{line}\n")


def run_schedule(
    settings: AppSettings,
    *,
    analyzer: Analyzer = analyze_screen,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Run analysis sequentially without overlapping API requests."""
    config = settings.analysis
    interval = settings.interval_seconds
    max_runs = settings.max_runs
    log_path = config.output_dir.expanduser().resolve() / "scheduler.log"
    append_log(
        log_path,
        (
            f"调度器启动：interval={interval:g}s, max_runs={max_runs or '无限'}, "
            f"run_on_start={settings.run_on_start}, model={config.model}, "
            f"prompt={config.prompt_file.expanduser().resolve()}"
        ),
    )

    completed_runs = 0
    if not settings.run_on_start:
        append_log(log_path, f"首次运行将在 {interval:g} 秒后开始")
        sleep(interval)

    while max_runs == 0 or completed_runs < max_runs:
        run_number = completed_runs + 1
        append_log(log_path, f"第 {run_number} 次运行开始")
        try:
            result = analyzer(config)
        except Exception as error:
            completed_runs += 1
            append_log(
                log_path,
                f"第 {run_number} 次运行失败：{type(error).__name__}: {error}",
            )
        else:
            completed_runs += 1
            append_log(
                log_path,
                f"第 {run_number} 次运行完成：{result.answer_path}",
            )

        if max_runs and completed_runs >= max_runs:
            break

        append_log(log_path, f"等待 {interval:g} 秒后开始下一次运行")
        sleep(interval)

    append_log(log_path, f"调度器结束：共运行 {completed_runs} 次")


def main() -> int:
    build_parser().parse_args()
    try:
        settings = load_settings()
        config = settings.analysis
        require_api_key(config)
        load_analysis_prompt(config)
        config = resolve_window_config(config)
        settings = replace(settings, analysis=config)
    except WindowSelectionCancelled as cancellation:
        print(cancellation)
        return 0
    except EOFError:
        print("配置错误：窗口选择被取消或终端没有可用输入", file=sys.stderr)
        return 1
    except (AnalysisError, SettingsError, ValueError) as error:
        print(f"配置错误：{error}", file=sys.stderr)
        return 1

    try:
        run_schedule(settings)
    except KeyboardInterrupt:
        print("\n已停止定时截图。")
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
