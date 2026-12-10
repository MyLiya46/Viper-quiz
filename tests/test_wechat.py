from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import unittest
from contextlib import contextmanager, nullcontext, redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import httpx
from openai import AsyncOpenAI
from wxbridge import WeixinMessage

from viper.wechat import (
    AccountSession,
    WECHAT_CONTEXT_KEY,
    WECHAT_LAST_USED_KEY,
    WECHAT_OUTBOX_KEY,
    WECHAT_TARGET_KEY,
    AccountUiClient,
    BindingAdapter,
    JsonFileStorage,
    WechatRuntime,
    flush_outbox,
    format_question_messages,
    mark_account_used,
    queue_question_messages,
    send_question_messages,
    select_account,
    select_account_ui,
    discover_valid_accounts,
    validate_saved_account,
)
from viper.cli import build_parser as build_cli_parser
from viper.cli import main as cli_main
from viper.screen_analysis import AnalysisResult
from viper.screen_region_capture import WindowTarget
from viper.settings import AnalysisConfig, AppSettings, WechatConfig
from viper.wechat_scheduler import run_application, run_wechat_schedule


class WechatIntegrationTests(unittest.TestCase):
    def test_startup_account_opens_graphical_picker_even_in_a_terminal(self) -> None:
        async def select(root: Path) -> None:
            path = root / "wechat.json"
            path.write_text("{}", encoding="utf-8")
            config = WechatConfig(path, root / "qr.png", "", 10, 0)

            async def validate(candidate: Path) -> AccountSession:
                return AccountSession(candidate, "已登录微信")

            picker = SimpleNamespace(
                wait_for_selection=AsyncMock(return_value={
                    "event": "existing", "path": str(path),
                }),
                close=AsyncMock(),
            )
            with patch("viper.wechat.AccountUiClient", return_value=picker):
                storage, ui = await select_account_ui(config, validator=validate)

            picker.wait_for_selection.assert_awaited_once()
            picker.close.assert_awaited_once()
            async with storage:
                self.assertEqual(storage.path, path.resolve())
                self.assertIsNone(ui)

        with (
            tempfile.TemporaryDirectory() as temporary_directory,
            patch("viper.terminal_menu._virtual_console", return_value=nullcontext(StringIO())),
            patch.dict("sys.modules", {"msvcrt": SimpleNamespace(
                getwch=lambda: "\r", kbhit=lambda: True,
            )}),
        ):
            asyncio.run(select(Path(temporary_directory)))

    def test_start_exits_cleanly_when_window_selection_is_cancelled(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            prompt_file = root / "prompt.txt"
            prompt_file.write_text("测试提示词", encoding="utf-8")
            settings = AppSettings(
                analysis=AnalysisConfig(
                    prompt_file=prompt_file,
                    output_dir=root,
                    screenshot_archive_dir=root / "captures",
                    qa_records_file=root / "qa_records.json",
                    model="test-model",
                    api_base_url="https://example.com",
                    api_key="test-key",
                    detail="original",
                    max_tokens=128,
                    timeout=10,
                    delay=0,
                    capture_mode="window",
                ),
                wechat=WechatConfig(
                    state_file=root / "wechat.json",
                    qr_file=root / "qr.png",
                    target_user_id="",
                    pairing_timeout_seconds=10,
                    message_delay_seconds=0,
                ),
                interval_seconds=60,
                max_runs=1,
                run_on_start=True,
            )
            storage = SimpleNamespace(close=AsyncMock())
            runtime = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
            stdout, stderr = StringIO(), StringIO()
            with (
                patch("viper.wechat_scheduler.load_settings", return_value=settings),
                patch(
                    "viper.wechat_scheduler.select_account_ui",
                    AsyncMock(return_value=(storage, None)),
                ),
                patch("viper.wechat_scheduler.WechatRuntime", return_value=runtime),
                patch("viper.wechat_scheduler.mark_account_used", AsyncMock()),
                patch(
                    "viper.screen_region_capture.list_visible_windows",
                    return_value=[WindowTarget(handle=1, title="测试窗口")],
                ),
                patch("viper.terminal_menu._virtual_console", return_value=nullcontext(stdout)),
                patch.dict("sys.modules", {"msvcrt": SimpleNamespace(
                    getwch=lambda: "\x1b", kbhit=lambda: True,
                )}),
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                exit_code = cli_main(["start"])

            self.assertEqual(exit_code, 0)
            self.assertIn("已取消窗口选择", stdout.getvalue())
            self.assertEqual(stderr.getvalue(), "")
            self.assertNotIn("微信调度器启动", stdout.getvalue())
            runtime.start.assert_not_awaited()
            runtime.stop.assert_awaited_once()
            storage.close.assert_awaited_once()

    def test_run_application_resolves_window_after_graphical_login(self) -> None:
        received_settings: list[AppSettings] = []
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            analysis = AnalysisConfig(
                prompt_file=root / "prompt.txt",
                output_dir=root / "output",
                screenshot_archive_dir=root / "captures",
                qa_records_file=root / "output" / "qa_records.json",
                model="LLM-flash",
                api_base_url="https://api.LLM.com",
                api_key="test-key",
                detail="original",
                max_tokens=128,
                timeout=10,
                delay=0,
            )
            resolved = replace(
                analysis,
                window_handle=123,
                window_title_actual="测试窗口",
            )
            settings = AppSettings(
                analysis=analysis,
                wechat=WechatConfig(
                    state_file=root / "state" / "wechat.json",
                    qr_file=root / "state" / "qr.png",
                    target_user_id="",
                    pairing_timeout_seconds=10,
                    message_delay_seconds=0,
                ),
                interval_seconds=60,
                max_runs=0,
                run_on_start=True,
            )
            storage = SimpleNamespace(
                close=AsyncMock(),
            )
            account_ui = SimpleNamespace(close=AsyncMock())
            runtime = SimpleNamespace(
                start=AsyncMock(),
                stop=AsyncMock(),
            )

            def resolve_window(config: AnalysisConfig, *, keyboard: bool) -> AnalysisConfig:
                runtime.start.assert_awaited_once_with(account_ui)
                return resolved

            async def fake_schedule(
                active_settings: AppSettings,
                active_runtime: Any,
            ) -> None:
                received_settings.append(active_settings)

            with (
                patch(
                    "viper.wechat_scheduler.select_account_ui",
                    AsyncMock(return_value=(storage, account_ui)),
                ),
                patch("viper.wechat_scheduler.WechatRuntime", return_value=runtime),
                patch("viper.wechat_scheduler.mark_account_used", AsyncMock()),
                patch(
                    "viper.wechat_scheduler.resolve_window_config",
                    side_effect=resolve_window,
                ),
                patch(
                    "viper.wechat_scheduler.run_wechat_schedule",
                    side_effect=fake_schedule,
                ),
            ):
                asyncio.run(run_application(settings))
            account_ui.close.assert_awaited_once()

        self.assertEqual(len(received_settings), 1)
        self.assertEqual(received_settings[0].analysis.window_handle, 123)

    def test_account_ui_exchanges_choice_and_qr_commands(self) -> None:
        class FakeProcess:
            def __init__(self) -> None:
                self.return_code: int | None = None

            def poll(self) -> int | None:
                return self.return_code

            def wait(self, timeout: float | None = None) -> int:
                self.return_code = 0
                return 0

            def terminate(self) -> None:
                self.return_code = 1

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            account_path = root / "account.json"
            with patch("viper.wechat.subprocess.Popen", return_value=FakeProcess()):
                ui = AccountUiClient(
                    [
                        AccountSession(
                            path=account_path,
                            label="测试微信账号",
                            target_user_id="wx-user-full-id@im.wechat",
                            bot_id="bot-full-id@im.bot",
                            nickname="测试昵称",
                            last_used_at=123.0,
                        )
                    ]
                )
            initial = json.loads(
                (ui.flow_dir / "initial.json").read_text(encoding="utf-8")
            )
            self.assertEqual(initial["accounts"][0]["label"], "测试微信账号")
            self.assertEqual(
                initial["accounts"][0]["target_user_id"],
                "wx-user-full-id@im.wechat",
            )
            self.assertEqual(
                initial["accounts"][0]["bot_id"],
                "bot-full-id@im.bot",
            )
            self.assertEqual(initial["accounts"][0]["nickname"], "测试昵称")
            self.assertTrue(initial["accounts"][0]["last_used"])

            (ui.flow_dir / "event.json").write_text(
                json.dumps(
                    {"event": "existing", "path": str(account_path)},
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            event = asyncio.run(ui.wait_for_selection())
            self.assertEqual(event["event"], "existing")

            qr_path = root / "qr.png"
            asyncio.run(ui.show_qr(qr_path))
            command = json.loads(
                (ui.flow_dir / "command.json").read_text(encoding="utf-8")
            )
            self.assertEqual(command, {"action": "show_qr", "path": str(qr_path)})
            asyncio.run(ui.close())

    def test_account_use_time_is_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            storage = JsonFileStorage(Path(temporary_directory) / "account.json")

            async def update() -> str | None:
                await mark_account_used(storage)
                value = await storage.get(WECHAT_LAST_USED_KEY)
                await storage.close()
                return value

            saved_value = asyncio.run(update())

        self.assertIsNotNone(saved_value)
        self.assertGreater(float(saved_value or 0), 0)

    def test_account_without_token_is_not_offered(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "empty.json"
            result = asyncio.run(validate_saved_account(path, timeout=0.1))

        self.assertIsNone(result)

    def test_account_selection_offers_login_and_new_qr(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            saved_path = root / "accounts" / "saved.json"
            saved_path.parent.mkdir(parents=True)
            saved_path.write_text("{}", encoding="utf-8")
            config = WechatConfig(
                state_file=root / "legacy.json",
                qr_file=root / "qr.png",
                target_user_id="",
                pairing_timeout_seconds=10,
                message_delay_seconds=0,
                accounts_dir=root / "accounts",
                account_probe_timeout_seconds=0.1,
            )
            validator = AsyncMock(
                return_value=AccountSession(
                    path=saved_path,
                    label="已登录微信 1",
                )
            )

            async def choose() -> str:
                storage = await select_account(
                    config,
                    input_func=lambda prompt: "1",
                    output_func=lambda message: output.append(message),
                    validator=validator,
                )
                await storage.close()
                return str(storage.path)

            output: list[str] = []
            selected_path = asyncio.run(choose())

        self.assertEqual(selected_path, str(saved_path.resolve()))
        self.assertIn("1. 已登录微信 1", output)
        self.assertTrue(any("重新扫码登录新的微信" in line for line in output))

    def test_account_selection_can_create_new_login_storage(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            saved_path = root / "accounts" / "saved.json"
            saved_path.parent.mkdir(parents=True)
            saved_path.write_text("{}", encoding="utf-8")
            config = WechatConfig(
                state_file=root / "legacy.json",
                qr_file=root / "qr.png",
                target_user_id="",
                pairing_timeout_seconds=10,
                message_delay_seconds=0,
                accounts_dir=root / "accounts",
                account_probe_timeout_seconds=0.1,
            )
            validator = AsyncMock(
                return_value=AccountSession(
                    path=saved_path,
                    label="已登录微信 1",
                )
            )

            async def choose() -> Path:
                storage = await select_account(
                    config,
                    input_func=lambda prompt: "2",
                    output_func=lambda message: None,
                    validator=validator,
                )
                await storage.close()
                return storage.path

            selected_path = asyncio.run(choose())

        self.assertEqual(selected_path.parent, (root / "accounts").resolve())
        self.assertNotEqual(selected_path, saved_path.resolve())

    def test_valid_accounts_are_sorted_by_recent_use(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            older = root / "older.json"
            newer = root / "newer.json"
            older.write_text("{}", encoding="utf-8")
            newer.write_text("{}", encoding="utf-8")
            config = WechatConfig(
                state_file=root / "legacy.json",
                qr_file=root / "qr.png",
                target_user_id="",
                pairing_timeout_seconds=10,
                message_delay_seconds=0,
                accounts_dir=root,
                account_probe_timeout_seconds=0.1,
            )

            async def validator(path: Path) -> AccountSession:
                timestamp = 2.0 if path == newer.resolve() else 1.0
                return AccountSession(
                    path=path.resolve(),
                    label=path.name,
                    last_used_at=timestamp,
                )

            accounts = asyncio.run(
                discover_valid_accounts(config, validator=validator)
            )

        self.assertEqual([account.path.name for account in accounts], [
            "newer.json",
            "older.json",
        ])

    def test_viper_start_is_the_default_command(self) -> None:
        parser = build_cli_parser()

        self.assertEqual(parser.parse_args([]).command, "start")
        self.assertEqual(parser.parse_args(["start"]).command, "start")

    def test_qr_popup_closes_after_successful_authentication(self) -> None:
        popup_instances: list[Any] = []

        class FakePopup:
            def __init__(self, path: Path) -> None:
                self.path = path
                self.error = None
                self.closed = False
                popup_instances.append(self)

            def close(self) -> None:
                self.closed = True

        class FakeBridge:
            async def start(self) -> None:
                pass

            async def stop(self) -> None:
                pass

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            storage = JsonFileStorage(root / "wxbridge.json")
            runtime = WechatRuntime(
                WechatConfig(
                    state_file=root / "wxbridge.json",
                    qr_file=root / "qr.png",
                    target_user_id="",
                    pairing_timeout_seconds=10,
                    message_delay_seconds=0,
                ),
                storage,
            )
            with (
                patch.object(runtime.auth, "load_token", AsyncMock(return_value=None)),
                patch.object(
                    runtime.auth,
                    "start_login",
                    AsyncMock(return_value=("qr-token", "https://example.com/qr")),
                ),
                patch.object(
                    runtime.auth,
                    "poll_login",
                    AsyncMock(return_value="confirmed"),
                ),
                patch.object(runtime, "_wait_for_binding", AsyncMock()),
                patch(
                    "viper.wechat.write_qr_image",
                    return_value=root / "qr.png",
                ),
                patch("viper.wechat.QrPopup", FakePopup),
                patch("viper.wechat.WeixinBridge", return_value=FakeBridge()),
            ):
                asyncio.run(runtime.start())
            asyncio.run(storage.close())

        self.assertEqual(len(popup_instances), 1)
        self.assertTrue(popup_instances[0].closed)

    def test_format_question_messages_creates_one_message_per_question(self) -> None:
        messages = format_question_messages(
            [
                {
                    "question": "第一题",
                    "answer": "答案一",
                    "analysis": "解析一",
                },
                {
                    "question": "第二题",
                    "answer": "答案二",
                    "analysis": "解析二",
                },
            ]
        )

        self.assertEqual(len(messages), 2)
        self.assertIn("【问题】第一题", messages[0])
        self.assertIn("【答案】答案一", messages[0])
        self.assertIn("【解析】解析一", messages[0])
        self.assertIn("【问题】第二题", messages[1])

    def test_json_file_storage_persists_values(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "wxbridge.json"

            async def write_then_read() -> str | None:
                writer = JsonFileStorage(path)
                await writer.set(WECHAT_TARGET_KEY, "user-1")
                await writer.close()
                reader = JsonFileStorage(path)
                try:
                    return await reader.get(WECHAT_TARGET_KEY)
                finally:
                    await reader.close()

            self.assertEqual(asyncio.run(write_then_read()), "user-1")

    def test_binding_adapter_records_user_and_context(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            storage = JsonFileStorage(Path(temporary_directory) / "wxbridge.json")
            adapter = BindingAdapter(storage)

            async def bind() -> None:
                await adapter.reply(
                    WeixinMessage(
                        from_user_id="user-1",
                        context_token="context-1",
                        items=[],
                    )
                )
                self.assertEqual(await storage.get(WECHAT_TARGET_KEY), "user-1")
                self.assertEqual(await storage.get(WECHAT_CONTEXT_KEY), "context-1")
                await storage.close()

            asyncio.run(bind())

    def test_wechat_text_requests_are_independent_chat_completions(self) -> None:
        requests: list[dict[str, Any]] = []

        def answer(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/v1/chat/completions")
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [
                {"index": 0, "message": {"role": "assistant", "content": "模型回复"}},
            ]})

        async def chat(root: Path) -> None:
            config = AnalysisConfig(
                prompt_file=root / "prompt.txt",
                output_dir=root,
                screenshot_archive_dir=root / "captures",
                qa_records_file=root / "qa_records.json",
                model="test-model",
                api_base_url="https://example.com/v1",
                api_key="test-key",
                detail="original",
                max_tokens=128,
                timeout=10,
                delay=0,
            )

            def open_client(**options: Any) -> AsyncOpenAI:
                return AsyncOpenAI(
                    **options,
                    http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)),
                )

            async with JsonFileStorage(root / "wechat.json") as storage:
                runtime = WechatRuntime(
                    WechatConfig(root / "wechat.json", root / "qr.png", "", 10, 0),
                    storage,
                    analysis_config=config,
                )
                with patch("viper.wechat.AsyncOpenAI", side_effect=open_client):
                    for index, prompt in enumerate(("解释这个概念", "写两个例子\n  保留缩进")):
                        reply = await runtime.adapter.reply(WeixinMessage(
                            from_user_id="owner", context_token=f"context-{index}",
                            items=[{"type": 1, "text": prompt}],
                        ))
                        self.assertEqual(reply.items[0].text, "模型回复")

                    denied = await runtime.adapter.reply(WeixinMessage(
                        from_user_id="other", context_token="other-context",
                        items=[{"type": 1, "text": "不该发送"}],
                    ))
                    self.assertIn("未授权", denied.items[0].text)
                    self.assertEqual(await storage.get(WECHAT_CONTEXT_KEY), "context-1")

        with tempfile.TemporaryDirectory() as temporary_directory:
            asyncio.run(chat(Path(temporary_directory)))

        self.assertEqual(requests, [
            {"model": "test-model", "max_tokens": 128,
             "messages": [{"role": "user", "content": "解释这个概念"}]},
            {"model": "test-model", "max_tokens": 128,
             "messages": [{"role": "user", "content": "写两个例子\n  保留缩进"}]},
        ])

    def test_binding_adapter_rejects_other_user_when_target_is_configured(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            storage = JsonFileStorage(Path(temporary_directory) / "wxbridge.json")
            adapter = BindingAdapter(storage, target_user_id="owner")

            async def attempt() -> tuple[str, str | None]:
                reply = await adapter.reply(
                    WeixinMessage(
                        from_user_id="other",
                        context_token="context-other",
                        items=[],
                    )
                )
                context = await storage.get(WECHAT_CONTEXT_KEY)
                await storage.close()
                return reply.items[0].text, context

            reply_text, context = asyncio.run(attempt())
            self.assertIn("未授权", reply_text)
            self.assertIsNone(context)

    def test_start_waits_for_newly_configured_target_to_bind(self) -> None:
        async def start(root: Path) -> None:
            state_file = root / "wechat.json"
            async with JsonFileStorage(state_file) as storage:
                await storage.set(WECHAT_TARGET_KEY, "previous-owner")
                await storage.set(WECHAT_CONTEXT_KEY, "previous-context")
                runtime = WechatRuntime(
                    WechatConfig(state_file, root / "qr.png", "current-owner", 10, 0),
                    storage,
                )

                async def receive_current_owner(_: float) -> None:
                    await runtime.adapter.reply(WeixinMessage(
                        from_user_id="current-owner", context_token="current-context",
                        items=[{"type": 1, "text": "绑定"}],
                    ))

                bridge = SimpleNamespace(start=AsyncMock(), stop=AsyncMock())
                with (
                    patch.object(runtime.auth, "load_token", AsyncMock(return_value=(
                        "test-token", "test-bot", "https://example.com",
                    ))),
                    patch("viper.wechat.WeixinBridge", return_value=bridge),
                    patch("viper.wechat.asyncio.sleep", side_effect=receive_current_owner),
                ):
                    await runtime.start()
                    await runtime.stop()

                self.assertEqual(await storage.get(WECHAT_TARGET_KEY), "current-owner")
                self.assertEqual(await storage.get(WECHAT_CONTEXT_KEY), "current-context")

        with tempfile.TemporaryDirectory() as temporary_directory:
            asyncio.run(start(Path(temporary_directory)))

    def test_send_question_messages_sends_one_message_per_question(self) -> None:
        calls: list[dict[str, Any]] = []

        class FakeClient:
            async def sendmessage(self, **kwargs: Any) -> bool:
                calls.append(kwargs)
                return True

        questions = [
            {"question": "问题一", "answer": "答案一", "analysis": "解析一"},
            {"question": "问题二", "answer": "答案二", "analysis": "解析二"},
        ]

        async def send() -> None:
            await send_question_messages(
                FakeClient(),
                client=SimpleNamespace(),
                to_user_id="user-1",
                context_token="context-1",
                questions=questions,
                delay_seconds=0,
            )

        asyncio.run(send())
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(call["to_user_id"] == "user-1" for call in calls))
        self.assertTrue(all(call["context_token"] == "context-1" for call in calls))

    def test_failed_outbox_message_is_kept_for_retry(self) -> None:
        calls: list[str] = []

        class FakeClient:
            async def sendmessage(self, **kwargs: Any) -> bool:
                calls.append(kwargs["text"])
                return len(calls) == 1

        with tempfile.TemporaryDirectory() as temporary_directory:
            storage = JsonFileStorage(Path(temporary_directory) / "wxbridge.json")

            async def exercise() -> str:
                await queue_question_messages(
                    storage,
                    [
                        {"question": "问题一", "answer": "答案一", "analysis": "解析一"},
                        {"question": "问题二", "answer": "答案二", "analysis": "解析二"},
                    ],
                )
                with self.assertRaisesRegex(RuntimeError, "发送失败"):
                    await flush_outbox(
                        storage,
                        FakeClient(),
                        client=SimpleNamespace(),
                        to_user_id="user-1",
                        context_token="context-1",
                        delay_seconds=0,
                    )
                outbox = await storage.get(WECHAT_OUTBOX_KEY)
                await storage.close()
                return outbox or "[]"

            remaining = asyncio.run(exercise())
            self.assertEqual(len(json.loads(remaining)), 1)
            self.assertEqual(len(calls), 2)

    def test_manual_captures_queue_while_the_model_is_busy(self) -> None:
        question_items = [
            {"question": "问题一", "answer": "答案一", "analysis": "解析一"},
            {"question": "问题二", "answer": "答案二", "analysis": "解析二"},
        ]
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            analysis = AnalysisConfig(
                prompt_file=root / "prompt.txt",
                output_dir=root / "output",
                screenshot_archive_dir=root / "captures",
                qa_records_file=root / "output" / "qa_records.json",
                model="LLM-flash",
                api_base_url="https://api.LLM.com",
                api_key="test-key",
                detail="original",
                max_tokens=128,
                timeout=10,
                delay=0,
            )
            settings = AppSettings(
                analysis=analysis,
                wechat=WechatConfig(
                    state_file=root / "state" / "wechat.json",
                    qr_file=root / "state" / "qr.png",
                    target_user_id="",
                    pairing_timeout_seconds=10,
                    message_delay_seconds=0,
                ),
                interval_seconds=0.05,
                max_runs=1,
                run_on_start=True,
            )

            async def exercise() -> None:
                loop = asyncio.get_running_loop()
                release = threading.Event()
                release_last_capture = threading.Event()
                captures = asyncio.Queue()
                replies = asyncio.Queue()
                limits = asyncio.Queue()
                callbacks = []
                captured_count = 0

                @contextmanager
                def listen(bindings, *, log):
                    callbacks.extend(callback for _, callback in bindings)
                    yield

                def capture(_):
                    nonlocal captured_count
                    captured_count += 1
                    loop.call_soon_threadsafe(captures.put_nowait, captured_count)
                    if captured_count == 5 and not release_last_capture.wait(3):
                        raise AssertionError("手动截图一直未被释放")
                    return captured_count

                def analyzer(number: int) -> AnalysisResult:
                    if number == 1 and not release.wait(3):
                        raise AssertionError("单次截图未在模型完成前执行")
                    return AnalysisResult(
                        screenshot_path=root / f"capture-{number}.png",
                        answer_path=root / "response.md",
                        metadata_path=root / "metadata.json",
                        qa_records_path=root / "qa_records.json",
                        question_items=[*question_items, {
                            "question": str(number), "answer": "答案", "analysis": "解析",
                        }],
                        answer="rendered answer",
                    )

                async def send(questions):
                    replies.put_nowait(questions)

                def log(_, message):
                    if "达到定时次数上限" in message:
                        limits.put_nowait(message)

                with patch("viper.wechat_scheduler.append_log", side_effect=log):
                    task = asyncio.create_task(run_wechat_schedule(
                        settings, SimpleNamespace(send_questions=send),
                        capture=capture, analyzer=analyzer, listen=listen,
                    ))
                    try:
                        self.assertEqual(await asyncio.wait_for(captures.get(), 1), 1)
                        toggle, run_once = callbacks
                        toggle()  # Pause with the automatic run in flight.
                        run_once()
                        run_once()
                        self.assertEqual(await asyncio.wait_for(captures.get(), 1), 2)
                        self.assertEqual(await asyncio.wait_for(captures.get(), 1), 3)
                        self.assertTrue(replies.empty())
                        release.set()
                        for number in (1, 2, 3):
                            reply = await asyncio.wait_for(replies.get(), 1)
                            self.assertEqual(reply[:-1], question_items)
                            self.assertEqual(reply[-1]["question"], str(number))
                        await asyncio.wait_for(limits.get(), 1)
                        self.assertFalse(task.done())
                        started = loop.time()
                        toggle()
                        self.assertEqual(await asyncio.wait_for(captures.get(), 1), 4)
                        self.assertGreaterEqual(loop.time() - started, settings.interval_seconds)
                        await asyncio.wait_for(limits.get(), 1)
                        run_once()
                        self.assertEqual(await asyncio.wait_for(captures.get(), 1), 5)
                        toggle()
                        # Let the timer expire while the capture worker is occupied.
                        await asyncio.sleep(settings.interval_seconds * 3)
                        toggle()
                        release_last_capture.set()
                        with self.assertRaises(TimeoutError):
                            await asyncio.wait_for(captures.get(), settings.interval_seconds * 3)
                    finally:
                        release.set()
                        release_last_capture.set()
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)

            asyncio.run(exercise())


if __name__ == "__main__":
    unittest.main()
