from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from PIL import Image

from viper.screen_analysis import (
    analyze_screen,
    ask_LLM,
    build_user_message,
    create_screenshot_path,
    load_prompt,
    normalize_question_items,
    resolve_window_config,
)
from viper.screen_region_capture import (
    WindowTarget,
    capture_window,
    select_window,
)
from viper.scheduled_screen_analysis import run_schedule
from viper.settings import (
    AnalysisConfig,
    AppSettings,
    ScreenRegion,
    SettingsError,
    WechatConfig,
    load_settings,
)


class ViperTests(unittest.TestCase):
    def test_schedule_interval_must_be_finite(self) -> None:
        template = (Path(__file__).resolve().parents[1] / ".env.example").read_text(
            encoding="utf-8"
        )
        with tempfile.TemporaryDirectory() as temporary_directory:
            env_file = Path(temporary_directory) / ".env"
            for interval in ("nan", "inf"):
                with self.subTest(interval=interval):
                    env_file.write_text(
                        template.replace(
                            "SCHEDULE_INTERVAL_SECONDS=60",
                            f"SCHEDULE_INTERVAL_SECONDS={interval}",
                        ),
                        encoding="utf-8",
                    )
                    with self.assertRaisesRegex(SettingsError, "SCHEDULE_INTERVAL_SECONDS"):
                        load_settings(env_file)

    def test_screen_analysis_reloads_both_prompts_for_each_capture(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            config = AnalysisConfig(
                prompt_file=root / "general.txt",
                personality_prompt_file=root / "personality.txt",
                output_dir=root / "output",
                screenshot_archive_dir=root / "captures",
                qa_records_file=root / "records.json",
                model="test",
                api_base_url="https://example.com",
                api_key="test",
                detail="original",
                max_tokens=128,
                timeout=10,
                delay=0,
                region=ScreenRegion(0, 0, 10, 10),
            )
            with (
                patch("viper.screen_analysis.capture_region"),
                patch("viper.screen_analysis.ask_LLM") as ask,
            ):
                for version in (1, 2):
                    config.prompt_file.write_text(f"通用规则 {version}", encoding="utf-8")
                    config.personality_prompt_file.write_text(f"测评规则 {version}", encoding="utf-8")
                    analyze_screen(config)
                    prompt = ask.call_args.args[1]
                    self.assertTrue(prompt.startswith(f"通用规则 {version}"))
                    self.assertTrue(prompt.endswith(f"测评规则 {version}"))

    def test_load_settings_reads_all_parameters_from_env(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            env_file = root / ".env"
            env_file.write_text(
                "\n".join(
                    [
                        "LLM_API_KEY=test-key",
                        "LLM_MODEL=LLM-flash",
                        "LLM_API_BASE_URL=https://api.LLM.com/",
                        "LLM_DETAIL=low",
                        "LLM_MAX_TOKENS=1024",
                        "LLM_TIMEOUT_SECONDS=45",
                        "PROMPT_FILE=prompts/question.txt",
                        "OUTPUT_DIR=results",
                        "SCREENSHOT_ARCHIVE_DIR=archive/screenshots",
                        "QA_RECORDS_FILE=results/qa_records.json",
                        "SCREEN_CAPTURE_MODE=window",
                        "SCREEN_REGION=100,200,800,600",
                        "WINDOW_TITLE=课程平台",
                        "WINDOW_VISIBLE_FALLBACK=false",
                        "CAPTURE_DELAY_SECONDS=1.5",
                        "WXBRIDGE_STATE_FILE=state/wxbridge.json",
                        "WXBRIDGE_QR_FILE=state/login.png",
                        "WXBRIDGE_ACCOUNTS_DIR=state/accounts",
                        "WECHAT_TARGET_USER_ID=owner",
                        "WECHAT_PAIRING_TIMEOUT_SECONDS=120",
                        "WECHAT_ACCOUNT_PROBE_TIMEOUT_SECONDS=2",
                        "WECHAT_MESSAGE_DELAY_SECONDS=0.5",
                        "SCHEDULE_INTERVAL_SECONDS=30",
                        "SCHEDULE_MAX_RUNS=3",
                        "SCHEDULE_RUN_ON_START=false",
                    ]
                ),
                encoding="utf-8",
            )

            settings = load_settings(env_file)

            self.assertEqual(settings.analysis.api_key, "test-key")
            self.assertEqual(settings.analysis.model, "LLM-flash")
            self.assertEqual(
                settings.analysis.api_base_url,
                "https://api.LLM.com",
            )
            self.assertEqual(
                settings.analysis.prompt_file,
                (root / "prompts" / "question.txt").resolve(),
            )
            self.assertEqual(
                settings.analysis.personality_prompt_file.name,
                "personality_assessment.txt",
            )
            self.assertEqual(
                settings.analysis.output_dir,
                (root / "results").resolve(),
            )
            self.assertEqual(
                settings.analysis.screenshot_archive_dir,
                (root / "archive" / "screenshots").resolve(),
            )
            self.assertEqual(
                settings.analysis.qa_records_file,
                (root / "results" / "qa_records.json").resolve(),
            )
            self.assertEqual(settings.analysis.region, ScreenRegion(100, 200, 800, 600))
            self.assertEqual(settings.analysis.capture_mode, "window")
            self.assertEqual(settings.analysis.window_title, "课程平台")
            self.assertFalse(settings.analysis.window_visible_fallback)
            self.assertEqual(
                settings.wechat.state_file,
                (root / "state" / "wxbridge.json").resolve(),
            )
            self.assertEqual(
                settings.wechat.qr_file,
                (root / "state" / "login.png").resolve(),
            )
            self.assertEqual(
                settings.wechat.accounts_dir,
                (root / "state" / "accounts").resolve(),
            )
            self.assertEqual(settings.wechat.target_user_id, "owner")
            self.assertEqual(settings.wechat.pairing_timeout_seconds, 120)
            self.assertEqual(settings.wechat.account_probe_timeout_seconds, 2)
            self.assertEqual(settings.wechat.message_delay_seconds, 0.5)
            self.assertEqual(settings.interval_seconds, 30)
            self.assertEqual(settings.max_runs, 3)
            self.assertFalse(settings.run_on_start)

    def test_build_user_message_includes_prompt_and_png(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            image_path = root / "screen.png"
            Image.new("RGB", (2, 2), "white").save(image_path)

            content = build_user_message("请分析屏幕", image_path, "original")

            self.assertEqual(content[0], {"type": "text", "text": "请分析屏幕"})
            self.assertEqual(content[1]["type"], "image_url")
            image_url = content[1]["image_url"]["url"]
            self.assertTrue(image_url.startswith("data:image/png;base64,"))
            encoded = image_url.split(",", 1)[1]
            self.assertGreater(len(base64.b64decode(encoded)), 0)

    def test_screenshot_archive_uses_one_shared_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            archive = Path(temporary_directory) / "captures" / "screenshots"

            screenshot_path = create_screenshot_path(archive)

            self.assertEqual(screenshot_path.parent, archive.resolve())
            self.assertEqual(screenshot_path.suffix, ".png")

    def test_select_window_supports_unique_title_hint(self) -> None:
        windows = [
            WindowTarget(handle=1, title="课程平台 - 岗位知识"),
            WindowTarget(handle=2, title="终端"),
        ]
        with patch(
            "viper.screen_region_capture.list_visible_windows",
            return_value=windows,
        ):
            selected = select_window("课程平台")

        self.assertEqual(selected, windows[0])

    def test_select_window_supports_numbered_interactive_choice(self) -> None:
        windows = [
            WindowTarget(handle=1, title="课程平台"),
            WindowTarget(handle=2, title="终端"),
        ]
        prompts: list[str] = []
        with patch(
            "viper.screen_region_capture.list_visible_windows",
            return_value=windows,
        ):
            selected = select_window(
                "",
                input_func=lambda prompt: "2",
                output_func=prompts.append,
            )

        self.assertEqual(selected, windows[1])
        self.assertIn("2. 终端", [prompt.strip() for prompt in prompts])

    def test_capture_window_uses_direct_handle_when_wgc_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            output = Path(temporary_directory) / "window.png"
            image = Image.new("RGB", (4, 3), "white")
            with (
                patch("viper.screen_region_capture.ensure_window_exists"),
                patch(
                    "viper.screen_region_capture.capture_window_wgc",
                    side_effect=RuntimeError("WGC unavailable"),
                ),
                patch("viper.screen_region_capture.restore_window") as restore,
                patch(
                    "viper.screen_region_capture.ImageGrab.grab",
                    return_value=image,
                ) as grab,
            ):
                capture_window(WindowTarget(123, "课程平台"), output)

            restore.assert_not_called()
            grab.assert_called_once_with(window=123)
            with Image.open(output) as saved_image:
                self.assertEqual(saved_image.size, (4, 3))

    def test_capture_window_prefers_wgc_without_moving_window(self) -> None:
        visible = Image.new("RGB", (5, 4), "white")
        with tempfile.TemporaryDirectory() as temporary_directory:
            output = Path(temporary_directory) / "window.png"
            with (
                patch("viper.screen_region_capture.ensure_window_exists"),
                patch(
                    "viper.screen_region_capture.capture_window_wgc",
                    return_value=visible,
                ) as wgc,
                patch(
                    "viper.screen_region_capture.capture_window_visible_region"
                ) as visible_fallback,
                patch(
                    "viper.screen_region_capture.restore_window"
                ) as restore,
            ):
                capture_window(
                    WindowTarget(123, "后台窗口"),
                    output,
                    allow_visible_fallback=False,
                )

            wgc.assert_called_once()
            visible_fallback.assert_not_called()
            restore.assert_not_called()
            with Image.open(output) as saved_image:
                self.assertEqual(saved_image.size, (5, 4))

    def test_capture_window_rejects_black_without_visible_fallback(self) -> None:
        black = Image.new("RGB", (4, 3), "black")
        with tempfile.TemporaryDirectory() as temporary_directory:
            output = Path(temporary_directory) / "window.png"
            with (
                patch("viper.screen_region_capture.ensure_window_exists"),
                patch(
                    "viper.screen_region_capture.capture_window_wgc",
                    side_effect=RuntimeError("WGC unavailable"),
                ),
                patch(
                    "viper.screen_region_capture.ImageGrab.grab",
                    return_value=black,
                ),
                patch(
                    "viper.screen_region_capture.capture_window_visible_region"
                ) as visible_fallback,
                patch(
                    "viper.screen_region_capture.restore_window"
                ) as restore,
            ):
                with self.assertRaisesRegex(RuntimeError, "无法在后台捕获"):
                    capture_window(
                        WindowTarget(123, "后台窗口"),
                        output,
                        allow_visible_fallback=False,
                    )

            visible_fallback.assert_not_called()
            restore.assert_not_called()

    def test_capture_window_allows_opt_in_visible_fallback(self) -> None:
        black = Image.new("RGB", (4, 3), "black")
        visible = Image.new("RGB", (5, 4), "white")
        with tempfile.TemporaryDirectory() as temporary_directory:
            output = Path(temporary_directory) / "window.png"
            with (
                patch("viper.screen_region_capture.ensure_window_exists"),
                patch(
                    "viper.screen_region_capture.capture_window_wgc",
                    side_effect=RuntimeError("WGC unavailable"),
                ),
                patch(
                    "viper.screen_region_capture.ImageGrab.grab",
                    return_value=black,
                ),
                patch(
                    "viper.screen_region_capture.capture_window_visible_region",
                    return_value=visible,
                ) as visible_fallback,
            ):
                capture_window(
                    WindowTarget(123, "后台窗口"),
                    output,
                    allow_visible_fallback=True,
                )

            visible_fallback.assert_called_once()
            with Image.open(output) as saved_image:
                self.assertEqual(saved_image.size, (5, 4))

    def test_select_window_marks_minimized_browser(self) -> None:
        windows = [
            WindowTarget(
                handle=1,
                title="两数之和 - Google Chrome",
                minimized=True,
            ),
            WindowTarget(handle=2, title="终端"),
        ]
        prompts: list[str] = []
        with patch(
            "viper.screen_region_capture.list_visible_windows",
            return_value=windows,
        ):
            selected = select_window(
                "",
                input_func=lambda prompt: "1",
                output_func=prompts.append,
            )

        self.assertEqual(selected, windows[0])
        self.assertTrue(selected.minimized)
        self.assertIn(
            "1. 两数之和 - Google Chrome [已最小化]",
            [prompt.strip() for prompt in prompts],
        )

    def test_window_config_keeps_selected_handle(self) -> None:
        config = AnalysisConfig(
            prompt_file=Path("prompt.txt"),
            output_dir=Path("output"),
            screenshot_archive_dir=Path("archive"),
            qa_records_file=Path("output/qa_records.json"),
            model="LLM-flash",
            api_base_url="https://api.LLM.com",
            api_key="test-key",
            detail="original",
            max_tokens=128,
            timeout=10,
            delay=0,
            capture_mode="window",
            window_title="课程",
        )
        target = WindowTarget(456, "课程平台")
        with patch(
            "viper.screen_analysis.select_window",
            return_value=target,
        ):
            resolved = resolve_window_config(config)

        self.assertEqual(resolved.window_handle, 456)
        self.assertEqual(resolved.window_title_actual, "课程平台")

    def test_analysis_is_strictly_limited_to_50_characters(self) -> None:
        questions = normalize_question_items(
            json.dumps(
                {
                    "questions": [
                        {
                            "question": "测试问题",
                            "answer": "测试答案",
                            "analysis": "解" * 80,
                        }
                    ]
                },
                ensure_ascii=False,
            )
        )

        self.assertLessEqual(len(questions[0]["analysis"]), 50)
        self.assertTrue(questions[0]["analysis"].endswith("…"))
        self.assertTrue(questions[0]["analysis_truncated"])

    def test_load_prompt_rejects_empty_file(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            prompt_path = Path(temporary_directory) / "prompt.txt"
            prompt_path.write_text("   \n", encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "为空"):
                load_prompt(prompt_path)

    def test_ask_LLM_sends_image_and_saves_response(self) -> None:
        class FakeCompletions:
            def __init__(self) -> None:
                self.arguments: dict[str, Any] = {}

            def create(self, **arguments: Any) -> SimpleNamespace:
                self.arguments = arguments
                return SimpleNamespace(
                    id="response-test",
                    model="LLM-flash",
                    usage=SimpleNamespace(
                        model_dump=lambda: {
                            "prompt_tokens": 10,
                            "completion_tokens": 5,
                            "total_tokens": 15,
                        }
                    ),
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(
                                content=json.dumps(
                                    {
                                        "questions": [
                                            {
                                                "question": "压力容器定期检验周期？",
                                                "answer": "按安全技术规范确定。",
                                                "analysis": "依据设备类别、风险等级和规范要求确定。",
                                            }
                                        ]
                                    },
                                    ensure_ascii=False,
                                )
                            )
                        )
                    ],
                )

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            image_path = root / "screen.png"
            Image.new("RGB", (2, 2), "white").save(image_path)
            config = AnalysisConfig(
                prompt_file=root / "prompt.txt",
                output_dir=root / "output",
                screenshot_archive_dir=root / "archive" / "screenshots",
                qa_records_file=root / "output" / "qa_records.json",
                model="LLM-flash",
                api_base_url="https://api.LLM.com",
                api_key="test-key",
                detail="original",
                max_tokens=128,
                timeout=10,
                delay=0,
                region=ScreenRegion(0, 0, 2, 2),
            )
            completions = FakeCompletions()
            client = SimpleNamespace(
                chat=SimpleNamespace(completions=completions)
            )

            result = ask_LLM(
                image_path,
                "请分析截图",
                config,
                root,
                client=client,
            )

            request = completions.arguments
            self.assertEqual(request["model"], "LLM-flash")
            self.assertEqual(request["response_format"], {"type": "json_object"})
            self.assertEqual(request["messages"][0]["content"][0]["text"], "请分析截图")
            self.assertTrue(
                request["messages"][0]["content"][1]["image_url"]["url"].startswith(
                    "data:image/png;base64,"
                )
            )
            self.assertEqual(request["extra_body"]["thinking"]["type"], "disabled")
            self.assertIn("压力容器定期检验周期", result.answer)
            self.assertIn("### 解析（50字以内）", result.answer)
            self.assertIn("压力容器定期检验周期", result.answer_path.read_text(encoding="utf-8"))
            metadata = json.loads(result.metadata_path.read_text(encoding="utf-8"))
            self.assertEqual(metadata["status"], "success")
            self.assertEqual(metadata["usage"]["total_tokens"], 15)
            self.assertEqual(
                metadata["questions"][0]["question"],
                "压力容器定期检验周期？",
            )

            ask_LLM(
                image_path,
                "请分析截图",
                config,
                root,
                client=client,
            )
            records = json.loads(result.qa_records_path.read_text(encoding="utf-8"))
            self.assertEqual(len(records["records"]), 2)
            self.assertEqual(
                records["records"][0]["questions"][0]["question"],
                "压力容器定期检验周期？",
            )
            self.assertEqual(
                records["records"][0]["screenshot"],
                str(image_path.resolve()),
            )

    def test_scheduler_counts_failed_runs_and_does_not_wait_after_last(self) -> None:
        sleeps: list[float] = []

        def failing_analyzer(_: AnalysisConfig) -> None:
            raise RuntimeError("expected failure")

        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory)
            config = AnalysisConfig(
                prompt_file=root / "prompt.txt",
                output_dir=root / "output",
                screenshot_archive_dir=root / "archive" / "screenshots",
                qa_records_file=root / "output" / "qa_records.json",
                model="LLM-flash",
                api_base_url="https://api.LLM.com",
                api_key="test-key",
                detail="original",
                max_tokens=128,
                timeout=10,
                delay=0,
                region=ScreenRegion(0, 0, 2, 2),
            )

            run_schedule(
                AppSettings(
                    analysis=config,
                    wechat=WechatConfig(
                        state_file=root / "state" / "wxbridge.json",
                        qr_file=root / "state" / "login.png",
                        target_user_id="",
                        pairing_timeout_seconds=10,
                        message_delay_seconds=0,
                    ),
                    interval_seconds=0.001,
                    max_runs=2,
                    run_on_start=True,
                ),
                analyzer=failing_analyzer,  # type: ignore[arg-type]
                sleep=sleeps.append,
            )

            log = (root / "output" / "scheduler.log").read_text(encoding="utf-8")
            self.assertEqual(sleeps, [0.001])
            self.assertIn("共运行 2 次", log)
            self.assertEqual(log.count("expected failure"), 2)


if __name__ == "__main__":
    unittest.main()
