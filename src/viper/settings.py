"""Load all Viper runtime settings from the project .env file."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"
ALLOWED_DETAIL_LEVELS = {"low", "high", "original", "auto"}
ALLOWED_CAPTURE_MODES = {"screen", "window"}
DEFAULT_TOGGLE_HOTKEY = "Ctrl+Alt+Shift+P"
DEFAULT_RUN_ONCE_HOTKEY = "Ctrl+Alt+Shift+S"


class SettingsError(ValueError):
    """A problem with the .env configuration."""


@dataclass(frozen=True, slots=True)
class ScreenRegion:
    x: int
    y: int
    width: int
    height: int

    def __post_init__(self) -> None:
        if self.width <= 0 or self.height <= 0:
            raise SettingsError("SCREEN_REGION 的宽度和高度必须大于 0")


@dataclass(frozen=True, slots=True)
class AnalysisConfig:
    prompt_file: Path
    output_dir: Path
    screenshot_archive_dir: Path
    qa_records_file: Path
    model: str
    api_base_url: str
    api_key: str = field(repr=False)
    detail: str
    max_tokens: int
    timeout: float
    delay: float
    region: ScreenRegion | None = None
    capture_mode: str = "screen"
    window_title: str = ""
    window_handle: int | None = None
    window_title_actual: str = ""
    window_visible_fallback: bool = False
    personality_prompt_file: Path | None = None


@dataclass(frozen=True, slots=True)
class WechatConfig:
    state_file: Path
    qr_file: Path
    target_user_id: str
    pairing_timeout_seconds: float
    message_delay_seconds: float
    accounts_dir: Path = Path("state/wechat_accounts")
    account_probe_timeout_seconds: float = 3.0


@dataclass(frozen=True, slots=True)
class AppSettings:
    analysis: AnalysisConfig
    wechat: WechatConfig
    interval_seconds: float
    max_runs: int
    run_on_start: bool
    toggle_hotkey: str = DEFAULT_TOGGLE_HOTKEY
    run_once_hotkey: str = DEFAULT_RUN_ONCE_HOTKEY


def _required(values: dict[str, str | None], name: str, env_path: Path) -> str:
    value = values.get(name)
    if value is None or not value.strip():
        raise SettingsError(f"{env_path} 中缺少配置项或值为空：{name}")
    return value.strip()


def _parse_int(name: str, raw: str, *, minimum: int) -> int:
    try:
        value = int(raw)
    except ValueError:
        raise SettingsError(f"{name} 必须是整数，当前值：{raw!r}") from None
    if value < minimum:
        raise SettingsError(f"{name} 不能小于 {minimum}，当前值：{value}")
    return value


def _parse_float(name: str, raw: str, *, allow_zero: bool) -> float:
    try:
        value = float(raw)
    except ValueError:
        raise SettingsError(f"{name} 必须是数字，当前值：{raw!r}") from None
    if not math.isfinite(value):
        raise SettingsError(f"{name} 必须是有限数字，当前值：{raw!r}")
    if value < 0 or (value == 0 and not allow_zero):
        requirement = "不能小于 0" if allow_zero else "必须大于 0"
        raise SettingsError(f"{name} {requirement}，当前值：{value}")
    return value


def _parse_bool(name: str, raw: str) -> bool:
    normalized = raw.strip().lower()
    if normalized in {"true", "1", "yes", "on"}:
        return True
    if normalized in {"false", "0", "no", "off"}:
        return False
    raise SettingsError(f"{name} 必须是 true 或 false，当前值：{raw!r}")


def _resolve_path(root: Path, raw: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def _parse_region(raw: str) -> ScreenRegion | None:
    if raw.strip().lower() in {"all", "full", "screen"}:
        return None

    parts = [part.strip() for part in raw.split(",")]
    if len(parts) != 4:
        raise SettingsError(
            "SCREEN_REGION 必须写成 all，或 X,Y,WIDTH,HEIGHT，例如 100,200,800,600"
        )
    try:
        x, y, width, height = (int(part) for part in parts)
    except ValueError:
        raise SettingsError(
            "SCREEN_REGION 的坐标和尺寸必须是整数，例如 100,200,800,600"
        ) from None
    return ScreenRegion(x=x, y=y, width=width, height=height)


def load_settings(env_file: Path = DEFAULT_ENV_FILE) -> AppSettings:
    """Read and validate every runtime setting from one .env file."""
    env_path = env_file.expanduser().resolve()
    if not env_path.is_file():
        raise SettingsError(
            f"未找到配置文件 {env_path}。请复制 .env.example 为 .env 后填写。"
        )

    try:
        values = dotenv_values(env_path, encoding="utf-8-sig")
    except (OSError, ValueError) as error:
        raise SettingsError(f"无法读取 {env_path}：{error}") from error

    api_key = values.get("LLM_API_KEY", "")
    if api_key is None:
        api_key = ""

    detail = _required(values, "LLM_DETAIL", env_path).lower()
    if detail not in ALLOWED_DETAIL_LEVELS:
        allowed = ", ".join(sorted(ALLOWED_DETAIL_LEVELS))
        raise SettingsError(f"LLM_DETAIL 必须是以下值之一：{allowed}")

    api_base_url = _required(values, "LLM_API_BASE_URL", env_path)
    if not api_base_url.startswith(("https://", "http://")):
        raise SettingsError("LLM_API_BASE_URL 必须以 https:// 或 http:// 开头")

    capture_mode = _required(values, "SCREEN_CAPTURE_MODE", env_path).lower()
    if capture_mode not in ALLOWED_CAPTURE_MODES:
        allowed = ", ".join(sorted(ALLOWED_CAPTURE_MODES))
        raise SettingsError(f"SCREEN_CAPTURE_MODE 必须是以下值之一：{allowed}")
    window_title = (values.get("WINDOW_TITLE") or "").strip()

    analysis = AnalysisConfig(
        prompt_file=_resolve_path(
            env_path.parent,
            _required(values, "PROMPT_FILE", env_path),
        ),
        personality_prompt_file=PROJECT_ROOT / "prompts" / "personality_assessment.txt",
        output_dir=_resolve_path(
            env_path.parent,
            _required(values, "OUTPUT_DIR", env_path),
        ),
        screenshot_archive_dir=_resolve_path(
            env_path.parent,
            _required(values, "SCREENSHOT_ARCHIVE_DIR", env_path),
        ),
        qa_records_file=_resolve_path(
            env_path.parent,
            _required(values, "QA_RECORDS_FILE", env_path),
        ),
        model=_required(values, "LLM_MODEL", env_path),
        api_base_url=api_base_url.rstrip("/"),
        api_key=api_key.strip(),
        detail=detail,
        max_tokens=_parse_int(
            "LLM_MAX_TOKENS",
            _required(values, "LLM_MAX_TOKENS", env_path),
            minimum=1,
        ),
        timeout=_parse_float(
            "LLM_TIMEOUT_SECONDS",
            _required(values, "LLM_TIMEOUT_SECONDS", env_path),
            allow_zero=False,
        ),
        delay=_parse_float(
            "CAPTURE_DELAY_SECONDS",
            _required(values, "CAPTURE_DELAY_SECONDS", env_path),
            allow_zero=True,
        ),
        region=_parse_region(_required(values, "SCREEN_REGION", env_path)),
        capture_mode=capture_mode,
        window_title=window_title,
        window_visible_fallback=_parse_bool(
            "WINDOW_VISIBLE_FALLBACK",
            _required(values, "WINDOW_VISIBLE_FALLBACK", env_path),
        ),
    )
    wechat = WechatConfig(
        state_file=_resolve_path(
            env_path.parent,
            _required(values, "WXBRIDGE_STATE_FILE", env_path),
        ),
        qr_file=_resolve_path(
            env_path.parent,
            _required(values, "WXBRIDGE_QR_FILE", env_path),
        ),
        target_user_id=(values.get("WECHAT_TARGET_USER_ID") or "").strip(),
        pairing_timeout_seconds=_parse_float(
            "WECHAT_PAIRING_TIMEOUT_SECONDS",
            _required(values, "WECHAT_PAIRING_TIMEOUT_SECONDS", env_path),
            allow_zero=False,
        ),
        message_delay_seconds=_parse_float(
            "WECHAT_MESSAGE_DELAY_SECONDS",
            _required(values, "WECHAT_MESSAGE_DELAY_SECONDS", env_path),
            allow_zero=True,
        ),
        accounts_dir=_resolve_path(
            env_path.parent,
            _required(values, "WXBRIDGE_ACCOUNTS_DIR", env_path),
        ),
        account_probe_timeout_seconds=_parse_float(
            "WECHAT_ACCOUNT_PROBE_TIMEOUT_SECONDS",
            _required(values, "WECHAT_ACCOUNT_PROBE_TIMEOUT_SECONDS", env_path),
            allow_zero=False,
        ),
    )

    return AppSettings(
        analysis=analysis,
        wechat=wechat,
        interval_seconds=_parse_float(
            "SCHEDULE_INTERVAL_SECONDS",
            _required(values, "SCHEDULE_INTERVAL_SECONDS", env_path),
            allow_zero=False,
        ),
        max_runs=_parse_int(
            "SCHEDULE_MAX_RUNS",
            _required(values, "SCHEDULE_MAX_RUNS", env_path),
            minimum=0,
        ),
        run_on_start=_parse_bool(
            "SCHEDULE_RUN_ON_START",
            _required(values, "SCHEDULE_RUN_ON_START", env_path),
        ),
        toggle_hotkey=(values.get("HOTKEY_TOGGLE_SCHEDULE") or DEFAULT_TOGGLE_HOTKEY).strip(),
        run_once_hotkey=(values.get("HOTKEY_RUN_ONCE") or DEFAULT_RUN_ONCE_HOTKEY).strip(),
    )
