#!/usr/bin/env python3
"""Run Viper's scheduled Q&A and deliver each answer through WXBridge."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from pathlib import Path
from typing import Callable

from .screen_analysis import (
    AnalysisError,
    AnalysisResult,
    CapturedScreen,
    analyze_capture,
    load_analysis_prompt,
    prepare_screen_analysis,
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
from .windows_hotkeys import listen_hotkeys


@dataclass(frozen=True, slots=True)
class ScreenshotRequest:
    label: str
    finished: asyncio.Future[bool] | None = None
    deadline: float | None = None

    def complete(self, *, started: bool = True) -> None:
        if self.finished is not None and not self.finished.done():
            self.finished.set_result(started)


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
    capture: Callable[[AnalysisConfig], CapturedScreen] = prepare_screen_analysis,
    analyzer: Callable[[CapturedScreen], AnalysisResult] = analyze_capture,
    listen: Callable[..., AbstractContextManager[None]] = listen_hotkeys,
) -> None:
    """Capture promptly and deliver answers in screenshot order."""
    config = settings.analysis
    interval = settings.interval_seconds
    max_runs = settings.max_runs
    log_path = config.output_dir.expanduser().resolve() / "wechat_scheduler.log"
    log = partial(append_log, log_path)
    log(
        f"微信调度器启动：interval={interval:g}s, "
        f"max_runs={max_runs or '无限'}, model={config.model}"
    )

    loop = asyncio.get_running_loop()
    requests: asyncio.Queue[ScreenshotRequest] = asyncio.Queue()
    screenshots: asyncio.Queue[tuple[ScreenshotRequest, CapturedScreen]] = asyncio.Queue()
    schedule_changed = asyncio.Event()
    next_run_at: float | None = loop.time()
    completed_runs = 0
    manual_runs = 0
    if not settings.run_on_start:
        next_run_at += interval
        log(f"首次运行将在 {interval:g} 秒后开始")

    def toggle_schedule() -> None:
        nonlocal next_run_at, completed_runs
        if next_run_at is None:
            if max_runs and completed_runs >= max_runs:
                completed_runs = 0
            next_run_at = loop.time() + interval
            log(f"已恢复定时截图，{interval:g} 秒后可开始下一轮")
        else:
            next_run_at = None
            log("已暂停定时截图")
        schedule_changed.set()

    def run_once() -> None:
        nonlocal manual_runs
        manual_runs += 1
        requests.put_nowait(ScreenshotRequest(f"手动第 {manual_runs} 次"))

    async def take_screenshots() -> None:
        while True:
            request = await requests.get()
            if request.deadline is not None and request.deadline != next_run_at:
                request.complete(started=False)
                continue
            log(f"{request.label}截图开始")
            try:
                screenshot = await asyncio.to_thread(capture, config)
            except Exception as error:
                log(f"{request.label}截图失败：{type(error).__name__}: {error}")
                request.complete()
            else:
                screenshots.put_nowait((request, screenshot))

    async def answer_screenshots() -> None:
        while True:
            request, screenshot = await screenshots.get()
            try:
                try:
                    result = await asyncio.to_thread(analyzer, screenshot)
                except Exception as error:
                    log(f"{request.label}分析失败：{type(error).__name__}: {error}")
                    continue
                log(f"{request.label}分析完成，共识别 {len(result.question_items)} 道题")
                try:
                    await runtime.send_questions(result.question_items)
                except WechatError as error:
                    log(f"{request.label}微信发送未完成，消息已保留待重试：{error}")
                else:
                    log(f"{request.label}微信发送完成：{result.answer_path}")
            finally:
                request.complete()

    async def run_periodically() -> None:
        nonlocal completed_runs, next_run_at
        while True:
            schedule_changed.clear()
            if next_run_at is None:
                await schedule_changed.wait()
                continue
            delay = next_run_at - loop.time()
            if delay > 0:
                try:
                    await asyncio.wait_for(schedule_changed.wait(), timeout=delay)
                except TimeoutError:
                    pass
                continue
            finished: asyncio.Future[bool] = loop.create_future()
            requests.put_nowait(ScreenshotRequest(
                f"定时第 {completed_runs + 1} 次", finished, next_run_at,
            ))
            if not await finished:
                continue
            completed_runs += 1
            if max_runs and completed_runs >= max_runs:
                next_run_at = None
                log(f"已达到定时次数上限（{max_runs}），定时截图已暂停")
            elif next_run_at is not None:
                next_run_at = loop.time() + interval

    bindings = (
        (settings.toggle_hotkey, toggle_schedule),
        (settings.run_once_hotkey, run_once),
    )
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(take_screenshots())
        tasks.create_task(answer_screenshots())
        with listen(bindings, log=log):
            await run_periodically()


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
        load_analysis_prompt(config)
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
