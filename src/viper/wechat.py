"""WXBridge-backed WeChat delivery for Viper Q&A results."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import qrcode
from openai import AsyncOpenAI, OpenAIError
from wxbridge import (
    AIAdapter,
    ILinkHTTPError,
    Reply,
    WeixinBridge,
    WeixinAuth,
    WeixinMessage,
)
from wxbridge.ilink_client import ILinkClient

from .settings import AnalysisConfig, WechatConfig


WECHAT_TARGET_KEY = "viper:wechat:target_user_id"
WECHAT_CONTEXT_KEY = "viper:wechat:context_token"
WECHAT_OUTBOX_KEY = "viper:wechat:outbox"
WECHAT_NICKNAME_KEY = "viper:wechat:nickname"
WECHAT_LAST_USED_KEY = "viper:wechat:last_used_at"


class WechatError(RuntimeError):
    """A user-facing WeChat integration error."""


@dataclass(frozen=True, slots=True)
class AccountSession:
    path: Path
    label: str
    target_user_id: str = ""
    bot_id: str = ""
    nickname: str = ""
    last_used_at: float = 0.0


class AccountUiClient:
    """Parent-side controller for the account selection and QR UI process."""

    def __init__(self, accounts: list[AccountSession]) -> None:
        self._temporary_directory = tempfile.TemporaryDirectory(prefix="viper_ui_")
        self.flow_dir = Path(self._temporary_directory.name)
        latest_path = (
            accounts[0].path
            if accounts and accounts[0].last_used_at > 0
            else None
        )
        (self.flow_dir / "initial.json").write_text(
            json.dumps(
                {
                    "accounts": [
                        {
                            "label": account.label,
                            "path": str(account.path),
                            "target_user_id": account.target_user_id,
                            "bot_id": account.bot_id,
                            "nickname": account.nickname,
                            "last_used": account.path == latest_path,
                        }
                        for account in accounts
                    ]
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        self.process = subprocess.Popen(
            [sys.executable, "-m", "viper.account_ui", str(self.flow_dir)],
        )
        self._closed = False

    @staticmethod
    def _read_event(flow_dir: Path) -> dict[str, Any] | None:
        try:
            payload = json.loads(
                (flow_dir / "event.json").read_text(encoding="utf-8")
            )
        except (OSError, json.JSONDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    async def wait_for_selection(self) -> dict[str, Any]:
        while True:
            event = self._read_event(self.flow_dir)
            if event is not None:
                if event.get("event") == "error":
                    raise WechatError(
                        f"微信账号窗口打开失败：{event.get('message', '未知错误')}"
                    )
                if event.get("event") == "cancelled":
                    raise WechatError("已取消微信账号选择")
                if event.get("event") in {"existing", "new"}:
                    return event
            if self.process.poll() is not None:
                raise WechatError("微信账号窗口已关闭，未完成选择")
            await asyncio.sleep(0.1)

    async def show_qr(self, image_path: Path) -> None:
        self._write_command({"action": "show_qr", "path": str(image_path)})

    async def show_status(self, text: str) -> None:
        self._write_command({"action": "status", "text": text})

    def _write_command(self, payload: dict[str, Any]) -> None:
        temporary = self.flow_dir / "command.json.tmp"
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False),
            encoding="utf-8",
        )
        temporary.replace(self.flow_dir / "command.json")

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.process.poll() is not None:
            self._temporary_directory.cleanup()
            return
        self._write_command({"action": "close"})
        try:
            await asyncio.to_thread(self.process.wait, 3)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            await asyncio.to_thread(self.process.wait, 3)
        finally:
            self._temporary_directory.cleanup()


class QrPopup:
    """Display the WXBridge QR image and close it after authentication."""

    def __init__(self, image_path: Path) -> None:
        self.image_path = image_path.expanduser().resolve()
        self.error: Exception | None = None
        self._process: subprocess.Popen[bytes] | None = None
        try:
            self._process = subprocess.Popen(
                [sys.executable, "-m", "viper.qr_popup", str(self.image_path)],
            )
            time.sleep(0.2)
            return_code = self._process.poll()
            if return_code is not None:
                self.error = WechatError(
                    f"二维码弹窗进程提前退出，返回码：{return_code}"
                )
        except OSError as error:
            self.error = error

    def close(self) -> None:
        if self._process is None or self._process.poll() is not None:
            return
        self._process.terminate()
        try:
            self._process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(timeout=2)


class JsonFileStorage:
    """Small persistent WXBridge storage backend for a single local bot."""

    def __init__(self, path: Path) -> None:
        self.path = path.expanduser().resolve()
        self._values: dict[str, dict[str, Any]] = self._load()

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise WechatError(f"无法读取微信状态文件 {self.path}：{error}") from error
        if not isinstance(data, dict):
            raise WechatError(f"微信状态文件格式错误：{self.path}")
        return data

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary_file:
                json.dump(self._values, temporary_file, ensure_ascii=False, indent=2)
                temporary_file.write("\n")
                temporary_file.flush()
                os.fsync(temporary_file.fileno())
            temporary_path = Path(temporary_file.name)
            os.replace(temporary_path, self.path)
        except OSError as error:
            raise WechatError(f"无法写入微信状态文件 {self.path}：{error}") from error
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

    async def get(self, key: str) -> str | None:
        entry = self._values.get(key)
        if entry is None:
            return None
        expires_at = entry.get("expires_at")
        if expires_at is not None and time.time() > float(expires_at):
            self._values.pop(key, None)
            self._save()
            return None
        value = entry.get("value")
        return value if isinstance(value, str) else None

    async def set(self, key: str, value: str, ttl: int | None = None) -> None:
        self._values[key] = {
            "value": value,
            "expires_at": time.time() + ttl if ttl is not None else None,
        }
        self._save()

    async def delete(self, *keys: str) -> None:
        changed = False
        for key in keys:
            if key in self._values:
                self._values.pop(key)
                changed = True
        if changed:
            self._save()

    async def expire(self, key: str, ttl: int) -> None:
        entry = self._values.get(key)
        if entry is not None:
            entry["expires_at"] = time.time() + ttl
            self._save()

    async def close(self) -> None:
        pass

    async def __aenter__(self) -> JsonFileStorage:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()


def discover_saved_accounts(config: WechatConfig) -> list[Path]:
    """Return all persisted WXBridge account stores."""
    paths: list[Path] = []
    if config.state_file.is_file():
        paths.append(config.state_file.resolve())
    if config.accounts_dir.is_dir():
        paths.extend(
            path.resolve()
            for path in sorted(config.accounts_dir.glob("*.json"))
            if path.is_file()
        )
    return list(dict.fromkeys(paths))


async def validate_saved_account(
    path: Path,
    *,
    timeout: float = 3.0,
) -> AccountSession | None:
    """Keep an account only when its token still passes a short server probe."""
    storage = JsonFileStorage(path)
    try:
        token_info = await WeixinAuth(storage).load_token()
        if token_info is None:
            return None
        bot_token, bot_id, base_url = token_info
        target_user_id = await storage.get(WECHAT_TARGET_KEY) or ""
        nickname = await storage.get(WECHAT_NICKNAME_KEY) or ""
        raw_last_used_at = await storage.get(WECHAT_LAST_USED_KEY) or "0"
        try:
            last_used_at = float(raw_last_used_at)
        except ValueError:
            last_used_at = 0.0
        label = (
            f"{nickname or '未命名微信'}（微信用户：{target_user_id or '未绑定'}）"
        )
        ilink = ILinkClient(bot_token=bot_token, base_url=base_url)
        async with httpx.AsyncClient(timeout=timeout + 1) as client:
            try:
                _, _, error_code = await asyncio.wait_for(
                    ilink.getupdates(client),
                    timeout=timeout,
                )
            except TimeoutError:
                # A valid iLink token normally blocks in the 35-second long poll.
                return AccountSession(
                    path=path.resolve(),
                    label=label,
                    target_user_id=target_user_id,
                    bot_id=bot_id,
                    nickname=nickname,
                    last_used_at=last_used_at,
                )
            except ILinkHTTPError as error:
                if error.auth_failed:
                    return None
                return None
            except Exception:
                return None
        if error_code == -14:
            return None
        return AccountSession(
            path=path.resolve(),
            label=label,
            target_user_id=target_user_id,
            bot_id=bot_id,
            nickname=nickname,
            last_used_at=last_used_at,
        )
    finally:
        await storage.close()


async def select_account(
    config: WechatConfig,
    *,
    input_func: Callable[[str], str] = input,
    output_func: Callable[[str], None] = print,
    validator: Callable[[Path], Awaitable[AccountSession | None]] | None = None,
) -> JsonFileStorage:
    """Terminal fallback for selecting a saved account."""
    valid_accounts = await discover_valid_accounts(config, validator=validator)

    if valid_accounts:
        output_func("检测到以下可用的已登录微信：")
        for index, account in enumerate(valid_accounts, start=1):
            output_func(f"{index}. {account.label}")
        new_option = len(valid_accounts) + 1
        output_func(f"{new_option}. 重新扫码登录新的微信")
        while True:
            raw_choice = input_func(f"请选择微信账号 [1]: ").strip()
            choice_text = raw_choice or "1"
            try:
                choice = int(choice_text)
            except ValueError:
                output_func("请输入有效编号。")
                continue
            if 1 <= choice <= len(valid_accounts):
                selected = valid_accounts[choice - 1]
                output_func(f"使用微信账号：{selected.label}")
                return JsonFileStorage(selected.path)
            if choice == new_option:
                break
            output_func(f"编号必须在 1 到 {new_option} 之间。")
    else:
        output_func("没有检测到仍然有效的已登录微信，将扫码登录新的微信。")

    output_func("将重新扫码登录新的微信。")
    return JsonFileStorage(_new_account_path(config))


async def discover_valid_accounts(
    config: WechatConfig,
    validator: Callable[[Path], Awaitable[AccountSession | None]] | None = None,
) -> list[AccountSession]:
    async def default_validator(path: Path) -> AccountSession | None:
        return await validate_saved_account(
            path,
            timeout=config.account_probe_timeout_seconds,
        )

    active_validator = validator or default_validator
    saved_paths = discover_saved_accounts(config)
    checked = await asyncio.gather(
        *(active_validator(path) for path in saved_paths),
        return_exceptions=True,
    )
    valid_accounts = [
        account for account in checked if isinstance(account, AccountSession)
    ]
    return sorted(
        valid_accounts,
        key=lambda account: (account.last_used_at, account.label.casefold()),
        reverse=True,
    )


def _new_account_path(config: WechatConfig) -> Path:
    config.accounts_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    return config.accounts_dir / f"account_{timestamp}_{uuid4().hex[:8]}.json"


async def select_account_ui(
    config: WechatConfig,
    *,
    validator: Callable[[Path], Awaitable[AccountSession | None]] | None = None,
) -> tuple[JsonFileStorage, AccountUiClient | None]:
    """Select a WeChat account in the graphical picker and display the login QR as needed."""
    valid_accounts = await discover_valid_accounts(config, validator=validator)
    ui = AccountUiClient(valid_accounts)
    try:
        selection = await ui.wait_for_selection()
    except Exception:
        await ui.close()
        raise

    if selection.get("event") == "existing":
        selected_path = Path(str(selection.get("path") or "")).expanduser().resolve()
        allowed_paths = {account.path for account in valid_accounts}
        if selected_path not in allowed_paths:
            await ui.close()
            raise WechatError("微信账号选择结果无效")
        await ui.close()
        return JsonFileStorage(selected_path), None

    return JsonFileStorage(_new_account_path(config)), ui


async def mark_account_used(storage: JsonFileStorage) -> None:
    """Persist the current time so account selection can show recent-use order."""
    await storage.set(WECHAT_LAST_USED_KEY, str(time.time()))


class BindingAdapter(AIAdapter):
    """Keep the owner's session current and answer independent text prompts."""

    def __init__(
        self,
        storage: JsonFileStorage,
        target_user_id: str = "",
        *,
        analysis_config: AnalysisConfig | None = None,
    ) -> None:
        self.storage = storage
        self.target_user_id = target_user_id.strip()
        self.analysis_config = analysis_config

    async def reply(self, message: WeixinMessage) -> Reply:
        bound_user_id = await self.storage.get(WECHAT_TARGET_KEY)
        expected_user_id = self.target_user_id or bound_user_id
        if expected_user_id and message.from_user_id != expected_user_id:
            return Reply.text("未授权：此微信账号不是 Viper 的绑定用户。")
        if not message.context_token:
            return Reply.text("绑定失败：微信未提供会话凭证，请重新发送一条消息。")

        if bound_user_id != message.from_user_id:
            await self.storage.set(WECHAT_TARGET_KEY, message.from_user_id)
        await self.storage.set(WECHAT_CONTEXT_KEY, message.context_token)

        config = self.analysis_config
        if config is None:
            return Reply.text("Viper 微信绑定成功。后续题目答案会自动发送到这里。")

        prompt = "\n".join(
            item.text for item in message.items
            if item.type == 1 and item.text and item.text.strip()
        )
        if not prompt:
            if bound_user_id != message.from_user_id:
                return Reply.text("Viper 微信绑定成功。发送文字即可向模型提问。")
            return Reply.text("请发送文字向模型提问。")

        try:
            async with AsyncOpenAI(
                api_key=config.api_key,
                base_url=config.api_base_url,
                timeout=config.timeout,
                max_retries=0,
            ) as client:
                response = await client.chat.completions.create(
                    model=config.model,
                    messages=[{"role": "user", "content": prompt}],
                    max_tokens=config.max_tokens,
                )
        except OpenAIError as error:
            logging.getLogger(__name__).warning("微信文字问答失败 (%s)", type(error).__name__)
            return Reply.text("暂时无法取得模型回复，请稍后重试。")

        answer = response.choices[0].message.content if response.choices else None
        if not answer or not answer.strip():
            return Reply.text("模型没有返回文字，请换个问法或稍后重试。")
        return Reply.text(answer)


def format_question_messages(questions: list[dict[str, Any]]) -> list[str]:
    """Render one standalone WeChat message for every answered question."""
    messages: list[str] = []
    multiple = len(questions) > 1
    for index, question in enumerate(questions, start=1):
        title = f"【第{index}题】\n" if multiple else ""
        messages.append(
            title
            + f"【问题】{question['question']}\n"
            + f"【答案】{question['answer']}\n"
            + f"【解析】{question['analysis']}"
        )
    return messages


async def send_question_messages(
    ilink: ILinkClient,
    *,
    client: httpx.AsyncClient,
    to_user_id: str,
    context_token: str,
    questions: list[dict[str, Any]],
    delay_seconds: float = 1.0,
) -> None:
    """Send each question as a separate text message."""
    if not to_user_id or not context_token:
        raise WechatError("微信会话尚未绑定，请先向 Bot 发送一条消息")

    messages = format_question_messages(questions)
    for index, text in enumerate(messages):
        ok = await ilink.sendmessage(
            client=client,
            to_user_id=to_user_id,
            context_token=context_token,
            text=text,
        )
        if not ok:
            raise WechatError(
                "微信消息发送失败，可能是会话过期或连续发送条数达到限制。"
                "请向 Bot 回复任意内容后重试。"
            )
        if delay_seconds and index + 1 < len(messages):
            await asyncio.sleep(delay_seconds)


async def queue_question_messages(
    storage: JsonFileStorage,
    questions: list[dict[str, Any]],
) -> list[dict[str, str]]:
    """Persist one outbox item for each question before sending."""
    raw_outbox = await storage.get(WECHAT_OUTBOX_KEY)
    try:
        outbox = json.loads(raw_outbox) if raw_outbox else []
    except json.JSONDecodeError as error:
        raise WechatError(f"微信待发送队列损坏：{error}") from error
    if not isinstance(outbox, list):
        raise WechatError("微信待发送队列格式错误")

    for text in format_question_messages(questions):
        outbox.append(
            {
                "id": uuid4().hex,
                "text": text,
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            }
        )
    await storage.set(
        WECHAT_OUTBOX_KEY,
        json.dumps(outbox, ensure_ascii=False),
    )
    return outbox


async def flush_outbox(
    storage: JsonFileStorage,
    ilink: ILinkClient,
    *,
    client: httpx.AsyncClient,
    to_user_id: str,
    context_token: str,
    delay_seconds: float = 1.0,
) -> int:
    """Send queued messages in order, retaining failed items for retry."""
    raw_outbox = await storage.get(WECHAT_OUTBOX_KEY)
    if not raw_outbox:
        return 0
    try:
        outbox = json.loads(raw_outbox)
    except json.JSONDecodeError as error:
        raise WechatError(f"微信待发送队列损坏：{error}") from error
    if not isinstance(outbox, list):
        raise WechatError("微信待发送队列格式错误")

    sent_count = 0
    while outbox:
        item = outbox[0]
        text = item.get("text") if isinstance(item, dict) else None
        if not isinstance(text, str) or not text:
            raise WechatError("微信待发送队列包含无效消息")
        ok = await ilink.sendmessage(
            client=client,
            to_user_id=to_user_id,
            context_token=context_token,
            text=text,
            client_id=item.get("id"),
        )
        if not ok:
            raise WechatError(
                "微信消息发送失败，可能是会话过期或连续发送条数达到限制。"
                "请向 Bot 回复任意内容后重试。"
            )
        outbox.pop(0)
        await storage.set(
            WECHAT_OUTBOX_KEY,
            json.dumps(outbox, ensure_ascii=False),
        )
        sent_count += 1
        if delay_seconds and outbox:
            await asyncio.sleep(delay_seconds)
    return sent_count


def write_qr_image(content: str, output_path: Path) -> Path:
    """Render WXBridge's QR URL to a PNG that can be opened locally."""
    output_path = output_path.expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if content.startswith("data:image/") and "," in content:
        _, encoded = content.split(",", 1)
        output_path.write_bytes(base64.b64decode(encoded))
        return output_path

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=4,
    )
    qr.add_data(content)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")
    image.save(output_path)
    return output_path


class WechatRuntime:
    """Manage WXBridge login, binding, and outgoing question messages."""

    def __init__(
        self,
        config: WechatConfig,
        storage: JsonFileStorage,
        *,
        analysis_config: AnalysisConfig | None = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self.auth = WeixinAuth(storage)
        self.adapter = BindingAdapter(
            storage, config.target_user_id, analysis_config=analysis_config,
        )
        self.bridge: WeixinBridge | None = None

    async def start(self, ui: AccountUiClient | None = None) -> None:
        print("正在检查微信登录状态...", flush=True)
        token = await self.auth.load_token()
        if token is None:
            print("尚未登录微信，正在申请登录二维码...", flush=True)
            _, qr_content = await self.auth.start_login()
            qr_path = write_qr_image(qr_content, self.config.qr_file)
            popup: QrPopup | None = None
            if ui is not None:
                await ui.show_qr(qr_path)
                print("二维码已显示在账号选择窗口中。", flush=True)
            else:
                popup = QrPopup(qr_path)
                if popup.error is not None:
                    print(f"二维码窗口打开失败，请手动打开：{qr_path}", flush=True)
                else:
                    print("二维码弹窗已打开，请使用微信扫码。", flush=True)
            try:
                status = await self.auth.poll_login()
            finally:
                if popup is not None:
                    popup.close()
            if status != "confirmed":
                if ui is not None:
                    await ui.show_status("微信认证未完成")
                    await ui.close()
                raise WechatError(f"微信登录未完成，状态：{status}")
            self.config.qr_file.unlink(missing_ok=True)
            if ui is not None:
                await ui.show_status("微信认证成功，窗口即将关闭")
                await asyncio.sleep(0.4)
                await ui.close()
            print("微信认证成功，二维码窗口已关闭。", flush=True)
        elif ui is not None:
            await ui.close()

        self.bridge = WeixinBridge(
            adapter=self.adapter,
            storage=self.storage,
            auto_download_media=False,
        )
        await self.bridge.start()
        print("微信桥接已启动，等待绑定会话。", flush=True)
        await self._wait_for_binding()

    async def _bound_session(self) -> tuple[str, str] | None:
        target = await self.storage.get(WECHAT_TARGET_KEY)
        configured_target = self.config.target_user_id.strip()
        if not target or (configured_target and target != configured_target):
            return None
        context = await self.storage.get(WECHAT_CONTEXT_KEY)
        return (target, context) if context else None

    async def _wait_for_binding(self) -> None:
        deadline = time.monotonic() + self.config.pairing_timeout_seconds
        while time.monotonic() < deadline:
            session = await self._bound_session()
            if session is not None:
                target, _ = session
                print(f"微信绑定完成：{target}", flush=True)
                return
            await asyncio.sleep(1)
        raise WechatError(
            "等待微信绑定超时。请先给 Bot 发送任意一条消息，再重新启动。"
        )

    async def send_questions(self, questions: list[dict[str, Any]]) -> None:
        if not questions:
            return
        await queue_question_messages(self.storage, questions)
        token_info = await self.auth.load_token()
        if token_info is None:
            raise WechatError("微信登录已失效，请重新启动并扫码登录")
        token, _, base_url = token_info
        session = await self._bound_session()
        if session is None:
            raise WechatError("尚未绑定微信用户，请先向 Bot 发送一条消息")
        target, context = session

        ilink = ILinkClient(bot_token=token, base_url=base_url)
        async with httpx.AsyncClient() as client:
            await flush_outbox(
                self.storage,
                ilink,
                client=client,
                to_user_id=target,
                context_token=context,
                delay_seconds=self.config.message_delay_seconds,
            )

    async def stop(self) -> None:
        if self.bridge is not None:
            await self.bridge.stop()
