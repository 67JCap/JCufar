"""Private Telegram bot delivery and Bot API client for JCufar.

Supports multiple authorized chat_ids (users/admins), HTML escaping,
inline keyboards, getUpdates polling, and token redaction in all logs/errors.
"""
from __future__ import annotations

import html
import os
import ssl
from dataclasses import dataclass
from typing import Any

import httpx

from core.env import redact_secrets
from output.text_file import format_local, format_price

TELEGRAM_API_BASE = "https://api.telegram.org"
MAX_MESSAGE_LENGTH = 4096
TIMEOUT_SECONDS = 20.0
CONNECT_TIMEOUT_SECONDS = 10.0


class TelegramError(RuntimeError):
    """Base Telegram delivery error (token-redacted)."""


class TelegramRetryableError(TelegramError):
    """Temporary outage / network timeout / 5xx; safe to retry later."""


class TelegramRateLimitError(TelegramRetryableError):
    """HTTP 429 Too Many Requests with Telegram retry_after."""

    def __init__(self, message: str, retry_after: int = 30):
        super().__init__(message)
        self.retry_after = max(1, int(retry_after))


class TelegramPermanentError(TelegramError):
    """Invalid token, invalid chat_id, or chat not initiated by the user."""


def _parse_id_list(raw: str) -> tuple[str, ...]:
    items: list[str] = []
    seen: set[str] = set()
    for part in str(raw or "").replace(";", ",").split(","):
        cleaned = part.strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            items.append(cleaned)
    return tuple(items)


@dataclass(frozen=True)
class TelegramConfig:
    bot_token: str
    chat_id: str = ""
    chat_ids: tuple[str, ...] = ()
    admin_ids: tuple[str, ...] = ()
    enabled: bool = True
    dedup_global: bool = True
    bot_control_enabled: bool = True

    def __post_init__(self) -> None:
        ids = list(self.chat_ids)
        if self.chat_id and self.chat_id not in ids:
            ids.insert(0, self.chat_id)
        object.__setattr__(self, "chat_ids", tuple(ids))
        if not self.chat_id and ids:
            object.__setattr__(self, "chat_id", ids[0])
        if not self.admin_ids and ids:
            object.__setattr__(self, "admin_ids", (ids[0],))

    @property
    def is_configured(self) -> bool:
        return bool(self.enabled and self.bot_token and self.chat_ids)

    @classmethod
    def from_env(cls) -> TelegramConfig:
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        ids_single = _parse_id_list(os.environ.get("TELEGRAM_CHAT_ID", ""))
        ids_multi = _parse_id_list(os.environ.get("TELEGRAM_CHAT_IDS", ""))
        merged_ids: list[str] = []
        for cid in (*ids_single, *ids_multi):
            if cid not in merged_ids:
                merged_ids.append(cid)

        admins = _parse_id_list(os.environ.get("TELEGRAM_ADMIN_IDS", ""))
        if not admins and merged_ids:
            admins = (merged_ids[0],)

        raw_enabled = os.environ.get("TELEGRAM_ENABLED", "").strip().lower()
        if raw_enabled in ("0", "false", "no", "off"):
            enabled = False
        elif raw_enabled in ("1", "true", "yes", "on"):
            enabled = True
        else:
            enabled = bool(token and merged_ids)

        raw_dedup = os.environ.get("TELEGRAM_DEDUP_GLOBAL", "true").strip().lower()
        dedup_global = raw_dedup not in ("0", "false", "no", "off")

        raw_ctrl = os.environ.get("TELEGRAM_BOT_CONTROL", "true").strip().lower()
        bot_control = raw_ctrl not in ("0", "false", "no", "off")

        return cls(
            bot_token=token,
            chat_id=merged_ids[0] if merged_ids else "",
            chat_ids=tuple(merged_ids),
            admin_ids=admins,
            enabled=enabled,
            dedup_global=dedup_global,
            bot_control_enabled=bot_control,
        )

    def validate(self) -> list[str]:
        """Return a list of configuration problems (Russian, never includes secrets)."""
        problems: list[str] = []
        if not self.enabled:
            return problems
        if not self.bot_token:
            problems.append("TELEGRAM_BOT_TOKEN не задан")
        elif ":" not in self.bot_token:
            problems.append("TELEGRAM_BOT_TOKEN имеет неверный формат (ожидается <id>:<secret>)")
        if not self.chat_ids:
            problems.append("TELEGRAM_CHAT_ID / TELEGRAM_CHAT_IDS не задан")
        else:
            for cid in self.chat_ids:
                if not cid.lstrip("-").isdigit():
                    problems.append(f"TELEGRAM_CHAT_ID ({cid}) должен быть числовым идентификатором чата")
        return problems


def format_telegram_message(payload: dict[str, Any]) -> str:
    """Format a listing notification as Telegram HTML (<= 4096 chars)."""
    title = html.escape(str(payload.get("title") or "Без названия"))
    price = html.escape(format_price(payload.get("price_minor")))
    location = html.escape(str(payload.get("location") or payload.get("region") or "Не указано"))
    monitored_region = payload.get("monitored_region")
    category = payload.get("subcategory") or payload.get("category")
    rule_name = html.escape(str(payload.get("rule_name") or payload.get("rule_id") or "—"))
    published = html.escape(format_local(payload.get("published_at")))
    detected = html.escape(format_local(payload.get("found_at")))
    url = str(payload.get("url") or "").strip()
    description_raw = str(payload.get("description") or "").strip()

    header_lines = [
        "<b>NEW KUFAR LISTING</b>",
        f"<b>Product:</b> {title}",
        f"<b>Price:</b> {price}",
        f"<b>Location:</b> {location}",
    ]
    if monitored_region:
        header_lines.append(f"<b>Region:</b> {html.escape(str(monitored_region))}")
    if category:
        header_lines.append(f"<b>Category:</b> {html.escape(str(category))}")
    header_lines.append(f"<b>Search rule:</b> {rule_name}")

    footer_lines = [
        f"<b>Published:</b> {published}",
        f"<b>Detected:</b> {detected}",
    ]
    if url:
        safe_url = html.escape(url, quote=True)
        footer_lines.append(f'<b>Open listing:</b>\n<a href="{safe_url}">{safe_url}</a>')

    header = header_lines[0] + "\n\n" + "\n".join(header_lines[1:])
    footer = "\n".join(footer_lines[:-1]) + "\n\n" + footer_lines[-1] if len(footer_lines) > 1 else "\n".join(footer_lines)

    if not description_raw:
        text = f"{header}\n\n{footer}"
        return text[:MAX_MESSAGE_LENGTH]

    desc_prefix = "<b>Description:</b>\n"
    overhead = len(header) + len(footer) + len(desc_prefix) + 8
    budget = MAX_MESSAGE_LENGTH - overhead
    if budget <= 40:
        return f"{header}\n{footer}"[:MAX_MESSAGE_LENGTH]

    escaped_desc = html.escape(description_raw)
    if len(escaped_desc) > budget:
        cut = max(20, budget - 10)
        while cut > 20:
            candidate = html.escape(description_raw[:cut].rstrip() + "...")
            if len(candidate) <= budget:
                escaped_desc = candidate
                break
            cut -= 20
        else:
            escaped_desc = escaped_desc[:budget]

    return f"{header}\n\n{desc_prefix}{escaped_desc}\n\n{footer}"


def _tls_context() -> ssl.SSLContext | bool:
    try:
        return ssl.create_default_context()
    except (ssl.SSLError, OSError):
        return True


class TelegramNotifier:
    """Sends HTML notifications and handles Bot API calls for JCufar."""

    def __init__(
        self,
        config: TelegramConfig,
        timeout: float = TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
    ):
        self.config = config
        self.timeout = timeout
        self._transport = transport
        self._bot_username: str | None = None

    def send_listing(self, payload: dict[str, Any], chat_id: str | None = None) -> None:
        target_chat = str(chat_id or self.config.chat_id).strip()
        if not self.config.bot_token or not target_chat:
            raise TelegramPermanentError("Telegram не настроен (проверьте TELEGRAM_BOT_TOKEN и TELEGRAM_CHAT_ID)")
        if not target_chat.lstrip("-").isdigit():
            raise TelegramPermanentError(f"Некорректный chat_id: {target_chat}")
        text = format_telegram_message(payload)
        self.send_text(text, chat_id=target_chat)

    def send_text(
        self,
        text: str,
        chat_id: str | None = None,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        target_chat = str(chat_id or self.config.chat_id).strip()
        body: dict[str, Any] = {
            "chat_id": target_chat,
            "text": text[:MAX_MESSAGE_LENGTH],
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
        }
        if reply_markup is not None:
            body["reply_markup"] = reply_markup
        return self._api_post("sendMessage", body)

    def send_media(
        self,
        method: str,
        field: str,
        file_id: str,
        chat_id: str | None = None,
        caption: str | None = None,
    ) -> dict[str, Any]:
        target_chat = str(chat_id or self.config.chat_id).strip()
        body: dict[str, Any] = {
            "chat_id": target_chat,
            field: file_id,
        }
        if caption and method not in ("sendSticker", "sendVideoNote"):
            body["caption"] = caption[:1024]
            body["parse_mode"] = "HTML"
        return self._api_post(method, body)

    def edit_message_text(
        self,
        chat_id: str,
        message_id: int,
        text: str,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "chat_id": str(chat_id),
            "message_id": int(message_id),
            "text": text[:MAX_MESSAGE_LENGTH],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if reply_markup is not None:
            body["reply_markup"] = reply_markup
        return self._api_post("editMessageText", body)

    def answer_callback_query(self, callback_query_id: str, text: str | None = None) -> None:
        body: dict[str, Any] = {"callback_query_id": callback_query_id}
        if text:
            body["text"] = text[:200]
        try:
            self._api_post("answerCallbackQuery", body)
        except TelegramError:
            pass

    def get_bot_username(self) -> str | None:
        if self._bot_username:
            return self._bot_username
        try:
            res = self._api_post("getMe", {})
            if isinstance(res, dict) and res.get("username"):
                self._bot_username = str(res["username"]).lstrip("@")
                return self._bot_username
        except TelegramError:
            pass
        return None

    def set_my_commands(self, commands: list[dict[str, str]], language_code: str = "") -> None:
        body: dict[str, Any] = {"commands": commands}
        if language_code:
            body["language_code"] = language_code
        try:
            self._api_post("setMyCommands", body)
        except TelegramError:
            pass

    def delete_webhook(self, drop_pending_updates: bool = False) -> None:
        try:
            self._api_post("deleteWebhook", {"drop_pending_updates": bool(drop_pending_updates)})
        except TelegramError:
            pass

    def get_updates(self, offset: int | None = None, timeout: int = 0) -> list[dict[str, Any]]:
        body: dict[str, Any] = {
            "timeout": max(0, int(timeout)),
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            body["offset"] = int(offset)
        result = self._api_post("getUpdates", body, request_timeout=max(self.timeout, float(timeout) + 10.0))
        if isinstance(result, list):
            return [u for u in result if isinstance(u, dict)]
        return []

    def _api_post(
        self,
        method: str,
        body: dict[str, Any],
        request_timeout: float | None = None,
    ) -> Any:
        url = f"{TELEGRAM_API_BASE}/bot{self.config.bot_token}/{method}"
        t_out = request_timeout if request_timeout is not None else self.timeout
        try:
            with httpx.Client(
                timeout=httpx.Timeout(t_out, connect=CONNECT_TIMEOUT_SECONDS),
                verify=_tls_context(),
                transport=self._transport,
            ) as client:
                response = client.post(url, json=body)
        except httpx.TimeoutException:
            raise TelegramRetryableError("Telegram API не ответил вовремя (таймаут)") from None
        except httpx.HTTPError as exc:
            safe_msg = redact_secrets(f"{exc.__class__.__name__}: {exc}", (self.config.bot_token,))
            raise TelegramRetryableError(f"Ошибка сети при отправке в Telegram: {safe_msg}") from None

        status = response.status_code
        data: dict[str, Any] = {}
        try:
            parsed = response.json()
            if isinstance(parsed, dict):
                data = parsed
        except ValueError:
            pass

        if status == 200 and data.get("ok") is True:
            return data.get("result")

        desc = redact_secrets(str(data.get("description") or f"HTTP {status}"), (self.config.bot_token,))
        if status == 429:
            retry_after = 30
            params = data.get("parameters")
            if isinstance(params, dict) and isinstance(params.get("retry_after"), (int, float)):
                retry_after = int(params["retry_after"])
            raise TelegramRateLimitError(f"Telegram rate limit (429): {desc}", retry_after=retry_after)
        if status in (400, 401, 403, 404):
            low_desc = desc.lower()
            if "chat not found" in low_desc or "bot was blocked" in low_desc or "can't initiate" in low_desc:
                raise TelegramPermanentError(
                    f"Telegram отклонил запрос (HTTP {status}: {desc}). "
                    "Откройте вашего бота в Telegram, нажмите /start (Старт) и убедитесь, что TELEGRAM_CHAT_ID указан верно."
                )
            raise TelegramPermanentError(f"Telegram отклонил запрос (HTTP {status}): {desc}")
        if status >= 500:
            raise TelegramRetryableError(f"Временная ошибка сервера Telegram (HTTP {status}): {desc}")
        raise TelegramRetryableError(f"Неожиданный ответ Telegram (HTTP {status}): {desc}")
