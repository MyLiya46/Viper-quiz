#!/usr/bin/env python3
"""Viper: capture the screen once and ask LLM about it."""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import tempfile
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from openai import OpenAI

try:
    from .screen_region_capture import (
        WindowSelectionCancelled,
        WindowTarget,
        capture_window,
        capture_region,
        enable_windows_dpi_awareness,
        get_windows_virtual_screen,
        select_window,
    )
    from .settings import (
        AnalysisConfig,
        ScreenRegion,
        SettingsError,
        load_settings,
    )
except ImportError:
    from screen_region_capture import (  # type: ignore[no-redef]
        WindowSelectionCancelled,
        WindowTarget,
        capture_window,
        capture_region,
        enable_windows_dpi_awareness,
        get_windows_virtual_screen,
        select_window,
    )
    from settings import (  # type: ignore[no-redef]
        AnalysisConfig,
        ScreenRegion,
        SettingsError,
        load_settings,
    )


MAX_INLINE_IMAGE_BYTES = 32 * 1024 * 1024
ANALYSIS_MAX_CHARS = 50
SUPPORTED_IMAGE_SUFFIXES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}


class AnalysisError(RuntimeError):
    """A user-facing error from the screenshot analysis flow."""


@dataclass(frozen=True, slots=True)
class AnalysisResult:
    screenshot_path: Path
    answer_path: Path
    metadata_path: Path
    qa_records_path: Path
    question_items: list[dict[str, Any]]
    answer: str


@dataclass(frozen=True, slots=True)
class CapturedScreen:
    screenshot_path: Path
    prompt: str
    config: AnalysisConfig
    run_directory: Path


def build_parser() -> argparse.ArgumentParser:
    return argparse.ArgumentParser(
        description=(
            "读取项目根目录 .env 中的配置，截取一次屏幕并发送给 LLM。"
        )
    )


def load_prompt(path: Path) -> tuple[Path, str]:
    prompt_path = path.expanduser().resolve()
    try:
        prompt = prompt_path.read_text(encoding="utf-8-sig").strip()
    except OSError as error:
        raise AnalysisError(f"无法读取提示词文件 {prompt_path}：{error}") from error
    if not prompt:
        raise AnalysisError(f"提示词文件为空：{prompt_path}")
    return prompt_path, prompt


def load_analysis_prompt(config: AnalysisConfig) -> str:
    _, prompt = load_prompt(config.prompt_file)
    if config.personality_prompt_file is None:
        return prompt
    _, personality_prompt = load_prompt(config.personality_prompt_file)
    return (
        f"{prompt}\n\n"
        "逐题判断题型。以下补充规则仅适用于职业性格测评题。\n\n"
        f"{personality_prompt}"
    )


def require_api_key(config: AnalysisConfig) -> None:
    if not config.api_key:
        raise AnalysisError(
            f"LLM_API_KEY 为空。请在 {Path('.env').resolve()} 中填写 API Key。"
        )


def resolve_region(config: AnalysisConfig) -> ScreenRegion:
    if config.region is not None:
        return config.region

    virtual_screen = get_windows_virtual_screen()
    if virtual_screen is None:
        raise AnalysisError(
            "SCREEN_REGION=all 目前仅支持 Windows；"
            "其他系统请在 .env 中设置 X,Y,WIDTH,HEIGHT"
        )

    left, top, width, height = virtual_screen
    return ScreenRegion(x=left, y=top, width=width, height=height)


def resolve_window_config(config: AnalysisConfig, *, keyboard: bool = False) -> AnalysisConfig:
    """Resolve the configured window selector to a stable window handle."""
    if config.capture_mode != "window":
        return config

    try:
        target = select_window(config.window_title, keyboard=keyboard)
    except RuntimeError as error:
        raise AnalysisError(str(error)) from error

    print(f"已选择窗口：{target.title}")
    return replace(
        config,
        window_handle=target.handle,
        window_title_actual=target.title,
    )


def create_run_directory(output_root: Path) -> Path:
    output_root = output_root.expanduser().resolve()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    candidate = output_root / timestamp
    suffix = 1
    while candidate.exists():
        candidate = output_root / f"{timestamp}_{suffix:02d}"
        suffix += 1
    candidate.mkdir(parents=True, exist_ok=False)
    return candidate


def create_screenshot_path(archive_root: Path) -> Path:
    archive_root = archive_root.expanduser().resolve()
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
    candidate = archive_root / f"{timestamp}.png"
    suffix = 1
    while candidate.exists():
        candidate = archive_root / f"{timestamp}_{suffix:02d}.png"
        suffix += 1
    return candidate


def build_user_message(
    prompt: str,
    image_path: Path,
    detail: str,
) -> list[dict[str, Any]]:
    image_path = image_path.expanduser().resolve()
    mime_type = SUPPORTED_IMAGE_SUFFIXES.get(image_path.suffix.lower())
    if mime_type is None:
        supported = ", ".join(sorted(SUPPORTED_IMAGE_SUFFIXES))
        raise AnalysisError(f"模型不支持的图片格式 {image_path.suffix!r}；可用：{supported}")

    try:
        image_bytes = image_path.read_bytes()
    except OSError as error:
        raise AnalysisError(f"无法读取截图 {image_path}：{error}") from error
    if len(image_bytes) > MAX_INLINE_IMAGE_BYTES:
        raise AnalysisError(
            f"截图超过 LLM 内联图片上限 32 MiB：{len(image_bytes)} 字节"
        )

    encoded = base64.b64encode(image_bytes).decode("ascii")
    return [
        {"type": "text", "text": prompt},
        {
            "type": "image_url",
            "image_url": {
                "url": f"data:{mime_type};base64,{encoded}",
                "detail": detail,
            },
        },
    ]


def response_usage(response: Any) -> dict[str, Any] | None:
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    if hasattr(usage, "model_dump"):
        return usage.model_dump()
    if isinstance(usage, dict):
        return usage
    return None


def normalize_question_items(raw_content: str) -> list[dict[str, Any]]:
    """Validate the model's JSON and enforce the 50-character analysis limit."""
    try:
        payload = json.loads(raw_content)
    except json.JSONDecodeError as error:
        raise AnalysisError(f"LLM 返回的内容不是合法 JSON：{error}") from error

    raw_items = payload.get("questions") if isinstance(payload, dict) else None
    if not isinstance(raw_items, list) or not raw_items:
        raise AnalysisError("LLM 返回的 JSON 缺少非空 questions 数组")

    normalized_items: list[dict[str, Any]] = []
    for index, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            raise AnalysisError(f"LLM 返回的第 {index} 道题不是 JSON 对象")

        values: dict[str, str] = {}
        for field_name in ("question", "answer", "analysis"):
            value = item.get(field_name)
            if not isinstance(value, str) or not value.strip():
                raise AnalysisError(
                    f"LLM 返回的第 {index} 道题缺少有效字段：{field_name}"
                )
            values[field_name] = value.strip()

        analysis = values["analysis"]
        normalized_item: dict[str, Any] = {
            "question": values["question"],
            "answer": values["answer"],
            "analysis": analysis,
        }
        if len(analysis) > ANALYSIS_MAX_CHARS:
            normalized_item["analysis"] = (
                analysis[: ANALYSIS_MAX_CHARS - 1].rstrip() + "…"
            )
            normalized_item["analysis_truncated"] = True
        normalized_items.append(normalized_item)

    return normalized_items


def render_qa_markdown(
    question_items: list[dict[str, Any]],
    *,
    image_path: Path,
    prompt_path: Path,
    model: str,
) -> str:
    parts = [
        "# LLM 行业知识问答\n",
        f"- 截图：`{image_path.resolve()}`",
        f"- 模型：`{model}`",
        f"- 提示词文件：`{prompt_path.expanduser().resolve()}`",
    ]
    for index, item in enumerate(question_items, start=1):
        parts.extend(
            [
                f"\n## 问题 {index}\n",
                f"{item['question']}\n",
                "### 答案\n",
                f"{item['answer']}\n",
                "### 解析（50字以内）\n",
                f"{item['analysis']}\n",
            ]
        )
    return "\n".join(parts).strip() + "\n"


def append_qa_record(records_file: Path, record: dict[str, Any]) -> Path:
    """Atomically append one completed Q&A record to a single JSON file."""
    records_path = records_file.expanduser().resolve()
    records_path.parent.mkdir(parents=True, exist_ok=True)

    if records_path.exists():
        try:
            document = json.loads(records_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise AnalysisError(f"问答记录文件无法读取：{records_path}：{error}") from error
        if not isinstance(document, dict) or not isinstance(
            document.get("records"), list
        ):
            raise AnalysisError(
                f"问答记录文件格式错误，应包含 records 数组：{records_path}"
            )
    else:
        document = {"version": 1, "records": []}

    document["records"].append(record)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=records_path.parent,
            prefix=f".{records_path.name}.",
            suffix=".tmp",
            delete=False,
        ) as temporary_file:
            json.dump(document, temporary_file, ensure_ascii=False, indent=2)
            temporary_file.write("\n")
            temporary_file.flush()
            os.fsync(temporary_file.fileno())
        temporary_path = Path(temporary_file.name)
        os.replace(temporary_path, records_path)
    except OSError as error:
        raise AnalysisError(f"无法写入问答记录文件 {records_path}：{error}") from error
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)

    return records_path


def ask_LLM(
    image_path: Path,
    prompt: str,
    config: AnalysisConfig,
    run_directory: Path,
    *,
    client: Any | None = None,
) -> AnalysisResult:
    """Ask LLM about one image and persist the prompt, answer, and metadata."""
    content = build_user_message(prompt, image_path, config.detail)
    metadata: dict[str, Any] = {
        "status": "started",
        "created_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "model": config.model,
        "api_base_url": config.api_base_url,
        "prompt_file": str(config.prompt_file.expanduser().resolve()),
        "prompt": prompt,
        "screenshot": str(image_path.resolve()),
        "detail": config.detail,
        "capture_mode": config.capture_mode,
        "window_title": config.window_title_actual or None,
    }
    metadata_path = run_directory / "metadata.json"
    answer_path = run_directory / "response.md"
    if config.personality_prompt_file is not None:
        metadata["personality_prompt_file"] = str(
            config.personality_prompt_file.expanduser().resolve()
        )

    try:
        if client is None:
            require_api_key(config)
            client = OpenAI(
                api_key=config.api_key,
                base_url=config.api_base_url,
                timeout=config.timeout,
            )

        response = client.chat.completions.create(
            model=config.model,
            messages=[{"role": "user", "content": content}],
            max_tokens=config.max_tokens,
            response_format={"type": "json_object"},
            # Periodic screenshot analysis should return quickly by default.
            extra_body={"thinking": {"type": "disabled"}},
        )
        raw_answer = response.choices[0].message.content
        if not isinstance(raw_answer, str) or not raw_answer.strip():
            raise AnalysisError("LLM 返回了空回答")
        question_items = normalize_question_items(raw_answer)
        answer = render_qa_markdown(
            question_items,
            image_path=image_path,
            prompt_path=config.prompt_file,
            model=config.model,
        )
        usage = response_usage(response)

        metadata.update(
            {
                "status": "success",
                "response_id": getattr(response, "id", None),
                "response_model": getattr(response, "model", None),
                "usage": usage,
                "questions": question_items,
                "raw_response": raw_answer,
            }
        )
        answer_path.write_text(
            answer,
            encoding="utf-8",
        )
        metadata_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        created_at = datetime.now().astimezone().isoformat(timespec="seconds")
        record = {
            "record_id": datetime.now().strftime("%Y%m%d_%H%M%S_%f"),
            "created_at": created_at,
            "screenshot": str(image_path.resolve()),
            "response_file": str(answer_path.resolve()),
            "prompt_file": str(config.prompt_file.expanduser().resolve()),
            "model": config.model,
            "capture_mode": config.capture_mode,
            "window_title": config.window_title_actual or None,
            "response_id": getattr(response, "id", None),
            "questions": question_items,
            "usage": usage,
        }
        qa_records_path = append_qa_record(config.qa_records_file, record)
    except Exception as error:
        metadata["status"] = "error"
        metadata["error"] = f"{type(error).__name__}: {error}"
        metadata_path.write_text(
            json.dumps(metadata, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        if isinstance(error, AnalysisError):
            raise
        raise AnalysisError(f"LLM 请求失败：{error}") from error

    return AnalysisResult(
        screenshot_path=image_path.resolve(),
        answer_path=answer_path.resolve(),
        metadata_path=metadata_path.resolve(),
        qa_records_path=qa_records_path,
        question_items=question_items,
        answer=answer.strip(),
    )


def prepare_screen_analysis(config: AnalysisConfig) -> CapturedScreen:
    """Read the current prompts and archive the screenshot for analysis."""
    enable_windows_dpi_awareness()
    prompt = load_analysis_prompt(config)
    require_api_key(config)
    run_directory = create_run_directory(config.output_dir)
    screenshot_path = create_screenshot_path(config.screenshot_archive_dir)

    try:
        region: ScreenRegion | None = None
        if config.capture_mode == "window":
            if config.window_handle is None:
                raise AnalysisError("窗口截图尚未选择目标窗口")
            capture_window(
                WindowTarget(
                    handle=config.window_handle,
                    title=config.window_title_actual,
                ),
                screenshot_path,
                config.delay,
                allow_visible_fallback=config.window_visible_fallback,
            )
        else:
            region = resolve_region(config)
            capture_region(
                region.x,
                region.y,
                region.width,
                region.height,
                screenshot_path,
                config.delay,
            )
    except (ValueError, OSError, RuntimeError) as error:
        raise AnalysisError(f"截图失败：{error}") from error

    return CapturedScreen(
        screenshot_path,
        prompt,
        replace(config, region=region),
        run_directory,
    )


def analyze_capture(capture: CapturedScreen) -> AnalysisResult:
    return ask_LLM(
        capture.screenshot_path,
        capture.prompt,
        capture.config,
        capture.run_directory,
    )


def analyze_screen(config: AnalysisConfig) -> AnalysisResult:
    """Run one screenshot-and-analysis cycle."""
    return analyze_capture(prepare_screen_analysis(config))


def main() -> int:
    build_parser().parse_args()
    try:
        settings = load_settings()
        config = settings.analysis
        require_api_key(config)
        load_analysis_prompt(config)
        config = resolve_window_config(config)
        result = analyze_screen(config)
    except WindowSelectionCancelled as cancellation:
        print(cancellation)
        return 0
    except EOFError:
        print("分析失败：窗口选择被取消或终端没有可用输入", file=sys.stderr)
        return 1
    except (AnalysisError, SettingsError, ValueError, OSError) as error:
        print(f"分析失败：{error}", file=sys.stderr)
        return 1

    print(f"截图已保存：{result.screenshot_path}")
    print(f"模型回答已保存：{result.answer_path}")
    print(f"运行元数据：{result.metadata_path}")
    print(f"问答记录：{result.qa_records_path}")
    print("\nLLM 回答：\n")
    print(result.answer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
