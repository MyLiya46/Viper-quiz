#!/usr/bin/env python3
"""Run Viper's scheduled Q&A and deliver each answer through WXBridge."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Awaitable, Callable

from .screen_analysis import (
    AnalysisError,
    AnalysisResult,
    analyze_screen,
    load_prompt,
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
from .terminal_menu import SelectionCancelled
from .wechat import WechatError, WechatRuntime, mark_account_used, select_account_ui


Analyzer = Callable[[AnalysisConfig], AnalysisResult]
Sleeper = Callable[[float], Awaitable[None]]


def build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        description="在微信中与模型对话，并定时截图和推送答案。"
    )


def append_log(log_path: Path, message: str) -> None:
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    line = f"[{timestamp}] {message}"
    print(line, flush=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as log_file:
        log_file.write(f"{line}\n")


async def run_wechat_schedule(
    settings: AppSettings,
    runtime: WechatRuntime,
    *,
    analyzer: Analyzer = analyze_screen,
    sleep: Sleeper = asyncio.sleep,
) -> None:
    """Run screenshot analysis sequentially and push each question to WeChat."""
    config = settings.analysis
    interval = settings.interval_seconds
    max_runs = settings.max_runs
    log_path = config.output_dir.expanduser().resolve() / "wechat_scheduler.log"
    append_log(
        log_path,
        (
            f"微信调度器启动：interval={interval:g}s, "
            f"max_runs={max_runs or '无限'}, model={config.model}"
        ),
    )

    completed_runs = 0
    if not settings.run_on_start:
        append_log(log_path, f"首次运行将在 {interval:g} 秒后开始")
        await sleep(interval)

    while max_runs == 0 or completed_runs < max_runs:
        run_number = completed_runs + 1
        append_log(log_path, f"第 {run_number} 次运行开始")
        try:
            result = await asyncio.to_thread(analyzer, config)
            completed_runs += 1
            append_log(
                log_path,
                f"第 {run_number} 次分析完成，共识别 {len(result.question_items)} 道题",
            )
        except Exception as error:
            completed_runs += 1
            append_log(
                log_path,
                f"第 {run_number} 次分析失败：{type(error).__name__}: {error}",
            )
        else:
            try:
                await runtime.send_questions(result.question_items)
            except WechatError as error:
                append_log(
                    log_path,
                    f"第 {run_number} 次微信发送未完成，消息已保留待重试：{error}",
                )
            else:
                append_log(
                    log_path,
                    f"第 {run_number} 次微信发送完成：{result.answer_path}",
                )

        if max_runs and completed_runs >= max_runs:
            break

        append_log(log_path, f"等待 {interval:g} 秒后开始下一次运行")
        await sleep(interval)

    append_log(log_path, f"微信调度器结束：共运行 {completed_runs} 次")


async def run_application(settings: AppSettings) -> None:
    append_log(
        settings.analysis.output_dir / "wechat_scheduler.log",
        "Viper 微信模式启动，正在初始化窗口和微信会话",
    )
    storage, account_ui = await select_account_ui(settings.wechat)
    runtime: WechatRuntime | None = None
    try:
        config = settings.analysis
        runtime = WechatRuntime(settings.wechat, storage, analysis_config=config)
        if account_ui is None:
            config = resolve_window_config(config, keyboard=True)
        try:
            await runtime.start(account_ui)
        except WechatError:
            raise
        except Exception as error:
            raise WechatError(
                f"微信初始化失败：{type(error).__name__}: {error}"
            ) from error
        await mark_account_used(storage)
        if account_ui is not None:
            config = resolve_window_config(config, keyboard=True)
        await run_wechat_schedule(replace(settings, analysis=config), runtime)
    finally:
        if runtime is not None:
            await runtime.stop()
        if account_ui is not None:
            await account_ui.close()
        await storage.close()


def main(argv: Sequence[str] | None = None) -> int:
    build_parser().parse_args(argv)
    try:
        settings = load_settings()
        config = settings.analysis
        require_api_key(config)
        load_prompt(config.prompt_file)
    except EOFError:
        print("配置错误：窗口选择被取消或终端没有可用输入", file=sys.stderr)
        return 1
    except (AnalysisError, SettingsError, ValueError) as error:
        print(f"配置错误：{error}", file=sys.stderr)
        return 1

    try:
        asyncio.run(run_application(settings))
    except (SelectionCancelled, WindowSelectionCancelled) as cancellation:
        print(cancellation)
        return 0
    except KeyboardInterrupt:
        print("\n已停止微信定时问答。")
        return 130
    except WechatError as error:
        print(f"微信运行失败：{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
