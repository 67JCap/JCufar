"""Interactive Telegram bot controller for JCufar.

Open entry for all Telegram users with 2 access tiers:
  * user  - manage own rules (view, add, toggle, delete), toggle own
            notifications, switch language (EN / Belarusian Taraskievica) in Settings.
  * admin - hidden commands (/admin, /users, /ban, /unban, /userrules,
            /adduserrule, /deluserrule, /setrole, /setdedup, /logs, /retry, /stop).
"""
from __future__ import annotations

import html
import logging
import re
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

import yaml

from core.database import Database
from core.env import redact_secrets
from core.regions import resolve_region
from core.rules import load_rules
from output.telegram import TelegramError, TelegramNotifier

log = logging.getLogger("jcufar")

_WIZARD_REGIONS: tuple[tuple[str, str, str], ...] = (
    ("minsk", "Minsk", "Менск"),
    ("vitebsk", "Vitebsk", "Віцебск"),
    ("brest", "Brest", "Берасьце"),
    ("gomel", "Gomel", "Гомель"),
    ("grodno", "Grodno", "Горадня"),
    ("mogilev", "Mogilev", "Магілёў"),
    ("", "All Belarus", "Уся Беларусь"),
)

_BOT_COMMANDS_EN: list[dict[str, str]] = [
    {"command": "menu", "description": "Main menu"},
    {"command": "rules", "description": "Search rules & notifications"},
    {"command": "addrule", "description": "Add a search rule"},
    {"command": "status", "description": "Monitor status"},
    {"command": "settings", "description": "Settings & language"},
    {"command": "lang", "description": "Switch language"},
]

_BOT_COMMANDS_BE: list[dict[str, str]] = [
    {"command": "menu", "description": "Галоўнае мэню"},
    {"command": "rules", "description": "Правілы пошуку і абвесткі"},
    {"command": "addrule", "description": "Дадаць правіла пошуку"},
    {"command": "status", "description": "Статус манітору"},
    {"command": "settings", "description": "Налады і мова"},
    {"command": "lang", "description": "Зьмяніць мову"},
]

_STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "menu_title": "<b>JCufar</b>",
        "btn_rules": "📋  Rules",
        "btn_status": "📊  Status",
        "btn_settings": "⚙️  Settings",
        "settings_title": "⚙️ <b>Settings</b>",
        "btn_lang": "🌐  Беларуская",
        "btn_back": "⬅️  Back",
        "btn_add_rule": "➕  Add rule",
        "btn_notif_on": "🔔  Notifications: ON",
        "btn_notif_off": "🔕  Notifications: OFF",
        "rules_title": "<b>Rules</b>",
        "rules_empty": "No rules yet.",
        "all_belarus": "All Belarus",
        "status_title": "<b>Status</b>",
        "status_body": "Rules: <b>{enabled}/{total}</b>\nFound ads: <b>{ads}</b>\nUsers: <b>{users}</b>\nOutbox: {sent} sent / {pending} pending / {failed} failed",
        "wiz_query": "Search query:",
        "wiz_region": "Select region:",
        "wiz_price": "Max price in BYN (<code>0</code> = no limit):",
        "rule_added": "✅ Added <code>{rid}</code>",
        "rule_deleted": "🗑 Deleted <code>{rid}</code>",
        "rule_not_found": "Rule not found.",
        "bot_banned": "⛔ Access denied.",
        "unknown_cmd": "Unknown command. Open /menu.",
        "no_perm": "⛔ Not allowed.",
        "rule_settings_title": "⚙️ <b>Rule: {name}</b>",
        "rule_exc_label": "🚫 Exclude words: {words}",
        "rule_exc_none": "none",
        "btn_exc_add": "➕  Add exclude words",
        "btn_exc_clear": "🗑  Clear exclude words",
        "wiz_exc_prompt": "Send exclude words for <code>{rid}</code> separated by commas (e.g. <code>case, glass, broken</code>):",
        "rule_exc_saved": "✅ Updated exclude words for <code>{rid}</code>",
    },
    "be-tarask": {
        "menu_title": "<b>JCufar</b>",
        "btn_rules": "📋  Правілы",
        "btn_status": "📊  Статус",
        "btn_settings": "⚙️  Налады",
        "settings_title": "⚙️ <b>Налады</b>",
        "btn_lang": "🌐  English",
        "btn_back": "⬅️  Назад",
        "btn_add_rule": "➕  Дадаць правіла",
        "btn_notif_on": "🔔  Абвесткі: УКЛ",
        "btn_notif_off": "🔕  Абвесткі: ВЫКЛ",
        "rules_title": "<b>Правілы</b>",
        "rules_empty": "Правілаў пакуль няма.",
        "all_belarus": "Уся Беларусь",
        "status_title": "<b>Статус</b>",
        "status_body": "Правілы: <b>{enabled}/{total}</b>\nЗнойдзена абвестак: <b>{ads}</b>\nКарыстальнікі: <b>{users}</b>\nЧарга: {sent} даслана / {pending} чакае / {failed} памылак",
        "wiz_query": "Пошукавы запыт:",
        "wiz_region": "Выберыце рэгіён:",
        "wiz_price": "Максымальная цана ў BYN (<code>0</code> = бяз ліміту):",
        "rule_added": "✅ Дададзена <code>{rid}</code>",
        "rule_deleted": "🗑 Выдалена <code>{rid}</code>",
        "rule_not_found": "Правіла ня знойдзена.",
        "bot_banned": "⛔ Доступ забаронены.",
        "unknown_cmd": "Невядомая каманда. Адкрыйце /menu.",
        "no_perm": "⛔ Недастаткова правоў.",
        "rule_settings_title": "⚙️ <b>Правіла: {name}</b>",
        "rule_exc_label": "🚫 Словы-выключэньні: {words}",
        "rule_exc_none": "няма",
        "btn_exc_add": "➕  Дадаць выключэньні",
        "btn_exc_clear": "🗑  Ачысьціць выключэньні",
        "wiz_exc_prompt": "Дашліце словы-выключэньні для <code>{rid}</code> празь коску (напр. <code>чахол, шкло</code>):",
        "rule_exc_saved": "✅ Абноўленыя выключэньні для <code>{rid}</code>",
    },
}


def _load_yaml_entries(rules_path: Path) -> list[dict[str, Any]]:
    if not rules_path.is_file():
        return []
    try:
        data = yaml.safe_load(rules_path.read_text(encoding="utf-8-sig"))
    except (OSError, yaml.YAMLError):
        return []
    if isinstance(data, dict) and isinstance(data.get("rules"), list):
        return [dict(item) for item in data["rules"] if isinstance(item, dict)]
    if isinstance(data, list):
        return [dict(item) for item in data if isinstance(item, dict)]
    return []


def _save_yaml_entries(rules_path: Path, entries: list[dict[str, Any]]) -> None:
    text = "# JCufar rules\n" + yaml.safe_dump(
        {"rules": entries},
        allow_unicode=True,
        sort_keys=False,
        default_flow_style=False,
    )
    rules_path.write_text(text, encoding="utf-8-sig")


def _slugify_id(text: str, existing: set[str]) -> str:
    base = re.sub(r"[^a-z0-9_-]+", "-", text.lower().strip()).strip("-") or "rule"
    candidate = base
    n = 2
    while candidate in existing:
        candidate = f"{base}-{n}"
        n += 1
    return candidate


def _parse_csv_words(raw: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for part in re.split(r"[,\n]+", raw):
        word = part.strip()
        if not word:
            continue
        key = word.casefold()
        if key not in seen:
            seen.add(key)
            out.append(word)
    return out


def _entry_exclude_words(entry: dict[str, Any]) -> list[str]:
    raw = entry.get("exclude_words")
    if isinstance(raw, str):
        return _parse_csv_words(raw)
    if isinstance(raw, (list, tuple)):
        out: list[str] = []
        seen: set[str] = set()
        for item in raw:
            word = str(item).strip()
            if word and word.casefold() not in seen:
                seen.add(word.casefold())
                out.append(word)
        return out
    return []


class TelegramBotHandler:
    """Processes Telegram bot commands and inline menus for JCufar."""

    def __init__(
        self,
        notifier: TelegramNotifier,
        db: Database,
        rules_path: Path,
        *,
        on_rules_changed: Callable[[], None] | None = None,
        on_stop: Callable[[], None] | None = None,
        on_flush: Callable[[], None] | None = None,
    ):
        self.notifier = notifier
        self.db = db
        self.rules_path = Path(rules_path)
        self._on_rules_changed = on_rules_changed
        self._on_stop = on_stop
        self._on_flush = on_flush
        self._wizards: dict[str, dict[str, Any]] = {}
        self._last_poll_error: str | None = None
        self._webhook_cleared = False

    @staticmethod
    def _tr(user: dict, key: str, **kwargs: Any) -> str:
        lang = user.get("lang") if user.get("lang") in _STRINGS else "en"
        tmpl = _STRINGS[lang].get(key) or _STRINGS["en"][key]
        return tmpl.format(**kwargs) if kwargs else tmpl

    @staticmethod
    def _is_admin(user: dict) -> bool:
        return user.get("role") == "admin" or int(user.get("level", 2)) >= 3

    def poll_once(self) -> int:
        if not self._webhook_cleared:
            self._webhook_cleared = True
            self.notifier.delete_webhook(drop_pending_updates=False)
            self.notifier.set_my_commands(_BOT_COMMANDS_EN)
            self.notifier.set_my_commands(_BOT_COMMANDS_BE, language_code="be")

        raw_offset = self.db.get_bot_state("tg_update_offset")
        offset = int(raw_offset) if raw_offset and raw_offset.isdigit() else None
        try:
            updates = self.notifier.get_updates(offset=offset, timeout=0)
            self._last_poll_error = None
        except TelegramError as exc:
            msg = str(exc)
            if "webhook" in msg.lower():
                self.notifier.delete_webhook(drop_pending_updates=False)
            if msg != self._last_poll_error:
                self._last_poll_error = msg
                log.warning("Telegram getUpdates error: %s", msg)
            return 0

        processed = 0
        for upd in updates:
            upd_id = upd.get("update_id")
            try:
                if "message" in upd and isinstance(upd["message"], dict):
                    self._handle_message(upd["message"])
                elif "callback_query" in upd and isinstance(upd["callback_query"], dict):
                    self._handle_callback(upd["callback_query"])
                processed += 1
            except Exception as exc:
                log.warning("Telegram handler error: %s", exc)
            finally:
                if isinstance(upd_id, int):
                    self.db.set_bot_state("tg_update_offset", str(upd_id + 1))
        return processed

    # ------------------------------------------------------------------
    # Open entry & ban check
    # ------------------------------------------------------------------
    def _get_or_register(self, chat_id: str, sender: dict[str, Any] | None = None) -> dict | None:
        label = None
        if isinstance(sender, dict):
            label = sender.get("username") or sender.get("first_name")
        user = self.db.ensure_telegram_user(chat_id, label=str(label) if label else None)
        if user.get("banned"):
            self._safe_send(chat_id, self._tr(user, "bot_banned"))
            return None
        return user

    # ------------------------------------------------------------------
    # Messages
    # ------------------------------------------------------------------
    def _handle_message(self, msg: dict[str, Any]) -> None:
        chat = msg.get("chat") or {}
        chat_id = str(chat.get("id") or "").strip()
        if not chat_id:
            return
        text = str(msg.get("text") or "").strip()
        if not text:
            return

        user = self._get_or_register(chat_id, msg.get("from"))
        if user is None:
            return

        log.info("Telegram %s: %s", chat_id, text[:60])

        if text.startswith("/"):
            self._wizards.pop(chat_id, None)
            self._dispatch_command(chat_id, user, text)
            return

        if chat_id in self._wizards:
            self._handle_wizard_text(chat_id, user, text=text)
            return

        self._send_main_menu(chat_id, user)

    def _dispatch_command(self, chat_id: str, user: dict, text: str) -> None:
        parts = text.split(maxsplit=1)
        cmd = parts[0].split("@")[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("/start", "/menu", "/help"):
            self._send_main_menu(chat_id, user)
            return
        if cmd == "/rules":
            self._send_rules(chat_id, user)
            return
        if cmd == "/status":
            self._send_status(chat_id, user)
            return
        if cmd == "/settings":
            self._send_settings(chat_id, user)
            return
        if cmd == "/lang":
            new_lang = "be-tarask" if user.get("lang") != "be-tarask" else "en"
            self.db.set_user_lang(chat_id, new_lang)
            fresh = self.db.get_telegram_user(chat_id) or user
            self._send_settings(chat_id, fresh)
            return
        if cmd == "/mute":
            self.db.set_telegram_user_enabled(chat_id, False)
            self._send_rules(chat_id, self.db.get_telegram_user(chat_id) or user)
            return
        if cmd == "/unmute":
            self.db.set_telegram_user_enabled(chat_id, True)
            self._send_rules(chat_id, self.db.get_telegram_user(chat_id) or user)
            return
        if cmd == "/addrule":
            if arg:
                self._quick_add_rule(chat_id, user, arg, owner_chat_id=chat_id)
            else:
                self._start_wizard(chat_id, user, owner_chat_id=chat_id)
            return
        if cmd == "/toggle":
            self._toggle_rule(chat_id, user, arg)
            return
        if cmd == "/delrule":
            self._delete_rule(chat_id, user, arg)
            return
        if cmd == "/setprice":
            self._cmd_set_price(chat_id, user, arg)
            return
        if cmd == "/setinterval":
            self._cmd_set_interval(chat_id, user, arg)
            return
        if cmd == "/setpages":
            self._cmd_set_pages(chat_id, user, arg)
            return
        if cmd == "/setexclude":
            self._cmd_set_exclude(chat_id, user, arg)
            return

        # --- Hidden Admin Commands ---
        if self._is_admin(user):
            if cmd == "/admin":
                self._send_admin_menu(chat_id)
                return
            if cmd == "/users":
                self._send_users(chat_id)
                return
            if cmd == "/ban":
                self._cmd_ban(chat_id, arg, True)
                return
            if cmd == "/unban":
                self._cmd_ban(chat_id, arg, False)
                return
            if cmd == "/setrole":
                self._cmd_set_role(chat_id, arg)
                return
            if cmd == "/userrules":
                self._send_user_rules(chat_id, arg)
                return
            if cmd == "/adduserrule":
                self._cmd_add_user_rule(chat_id, user, arg)
                return
            if cmd == "/deluserrule":
                self._cmd_del_user_rule(chat_id, arg)
                return
            if cmd == "/setdedup":
                self._cmd_set_dedup(chat_id, arg)
                return
            if cmd == "/logs":
                self._cmd_logs(chat_id, arg)
                return
            if cmd == "/retry":
                count = self.db.retry_failed_notifications("telegram")
                self._safe_send(chat_id, f"🔄 Retried: <b>{count}</b>")
                if self._on_flush:
                    self._on_flush()
                return
            if cmd == "/stop":
                self._safe_send(chat_id, "🛑 Stopping JCufar...")
                if self._on_stop:
                    self._on_stop()
                return

        self._safe_send(chat_id, self._tr(user, "unknown_cmd"))

    # ------------------------------------------------------------------
    # Callbacks
    # ------------------------------------------------------------------
    def _handle_callback(self, cb: dict[str, Any]) -> None:
        cb_id = str(cb.get("id") or "")
        msg = cb.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id") or "").strip()
        msg_id = msg.get("message_id")
        data = str(cb.get("data") or "")
        if not chat_id:
            return

        user = self._get_or_register(chat_id, cb.get("from"))
        if user is None:
            self.notifier.answer_callback_query(cb_id)
            return

        self.notifier.answer_callback_query(cb_id)
        if not data.startswith("wiz_reg:"):
            self._wizards.pop(chat_id, None)

        if data == "menu":
            self._send_main_menu(chat_id, user, edit_message_id=msg_id)
        elif data == "rules":
            self._send_rules(chat_id, user, edit_message_id=msg_id)
        elif data == "status":
            self._send_status(chat_id, user, edit_message_id=msg_id)
        elif data == "settings":
            self._send_settings(chat_id, user, edit_message_id=msg_id)
        elif data == "lang":
            new_lang = "be-tarask" if user.get("lang") != "be-tarask" else "en"
            self.db.set_user_lang(chat_id, new_lang)
            fresh = self.db.get_telegram_user(chat_id) or user
            self._send_settings(chat_id, fresh, edit_message_id=msg_id)
        elif data == "toggle_me":
            new_state = not bool(user.get("enabled"))
            self.db.set_telegram_user_enabled(chat_id, new_state)
            fresh = self.db.get_telegram_user(chat_id) or user
            self._send_rules(chat_id, fresh, edit_message_id=msg_id)
        elif data == "wizard_start":
            self._start_wizard(chat_id, user, owner_chat_id=chat_id)
        elif data.startswith("wiz_reg:"):
            self._handle_wizard_region(chat_id, user, data.split(":", 1)[1])
        elif data.startswith("toggle_rule:"):
            self._toggle_rule(chat_id, user, data.split(":", 1)[1], edit_message_id=msg_id)
        elif data.startswith("del_rule:"):
            self._delete_rule(chat_id, user, data.split(":", 1)[1], edit_message_id=msg_id)
        elif data.startswith("rule_cfg:"):
            self._send_rule_settings(chat_id, user, data.split(":", 1)[1], edit_message_id=msg_id)
        elif data.startswith("rule_exc_add:"):
            self._start_exclude_wizard(chat_id, user, data.split(":", 1)[1], edit_message_id=msg_id)
        elif data.startswith("rule_exc_clear:"):
            self._clear_rule_exclude(chat_id, user, data.split(":", 1)[1], edit_message_id=msg_id)
        # Hidden Admin Callbacks
        elif self._is_admin(user):
            if data == "admin":
                self._send_admin_menu(chat_id, edit_message_id=msg_id)
            elif data == "users":
                self._send_users(chat_id, edit_message_id=msg_id)
            elif data.startswith("user_view:"):
                self._send_user_rules(chat_id, data.split(":", 1)[1], edit_message_id=msg_id)
            elif data.startswith("ban_bot:"):
                _, t_cid, flag = data.split(":", 2)
                self.db.set_user_banned(t_cid, flag == "1")
                self._send_user_rules(chat_id, t_cid, edit_message_id=msg_id)
            elif data.startswith("user_wiz:"):
                self._start_wizard(chat_id, user, owner_chat_id=data.split(":", 1)[1])
            elif data.startswith("user_delrule:"):
                _, t_cid, rid = data.split(":", 2)
                self._remove_user_rule(t_cid, rid)
                self._send_user_rules(chat_id, t_cid, edit_message_id=msg_id)
            elif data == "toggle_dedup":
                new_dedup = not self.notifier.config.dedup_global
                self.notifier.config = replace(self.notifier.config, dedup_global=new_dedup)
                self._send_admin_menu(chat_id, edit_message_id=msg_id)
            elif data == "logs":
                self._cmd_logs(chat_id, "15")
            elif data == "stop":
                self._safe_send(chat_id, "🛑 Stopping JCufar...")
                if self._on_stop:
                    self._on_stop()

    # ------------------------------------------------------------------
    # Menus & Views
    # ------------------------------------------------------------------
    def _send_main_menu(self, chat_id: str, user: dict, edit_message_id: int | None = None) -> None:
        fresh = self.db.get_telegram_user(chat_id) or user
        keyboard = [
            [
                {"text": self._tr(fresh, "btn_rules"), "callback_data": "rules"},
                {"text": self._tr(fresh, "btn_status"), "callback_data": "status"},
            ],
            [
                {"text": self._tr(fresh, "btn_settings"), "callback_data": "settings"},
            ],
        ]
        self._safe_send(
            chat_id,
            self._tr(fresh, "menu_title"),
            reply_markup={"inline_keyboard": keyboard},
            edit_message_id=edit_message_id,
        )

    def _send_settings(self, chat_id: str, user: dict, edit_message_id: int | None = None) -> None:
        fresh = self.db.get_telegram_user(chat_id) or user
        buttons = [
            [{"text": self._tr(fresh, "btn_lang"), "callback_data": "lang"}],
            [{"text": self._tr(fresh, "btn_back"), "callback_data": "menu"}],
        ]
        self._safe_send(
            chat_id,
            self._tr(fresh, "settings_title"),
            reply_markup={"inline_keyboard": buttons},
            edit_message_id=edit_message_id,
        )

    def _send_status(self, chat_id: str, user: dict, edit_message_id: int | None = None) -> None:
        rules, _ = load_rules(self.rules_path)
        enabled_cnt = sum(1 for r in rules if r.enabled)
        outbox = self.db.outbox_counts("telegram")
        users = self.db.list_telegram_users()
        body = self._tr(
            user,
            "status_body",
            enabled=enabled_cnt,
            total=len(rules),
            ads=self.db.count_new_ads(),
            users=len(users),
            sent=outbox["sent"],
            pending=outbox["pending"],
            failed=outbox["failed"],
        )
        text = f"{self._tr(user, 'status_title')}\n\n{body}"
        buttons = [[{"text": self._tr(user, "btn_back"), "callback_data": "menu"}]]
        self._safe_send(chat_id, text, reply_markup={"inline_keyboard": buttons}, edit_message_id=edit_message_id)

    def _visible_entries(self, chat_id: str, user: dict) -> list[dict[str, Any]]:
        entries = _load_yaml_entries(self.rules_path)
        if self._is_admin(user):
            return entries
        assigned = set(self.db.list_user_rules(chat_id))
        visible: list[dict[str, Any]] = []
        for entry in entries:
            rid = str(entry.get("id") or "")
            owner = str(entry.get("owner_chat_id") or "").strip()
            if not owner or owner == chat_id or rid in assigned:
                visible.append(entry)
        return visible

    def _can_edit_rule(self, chat_id: str, user: dict, entry: dict[str, Any]) -> bool:
        if self._is_admin(user):
            return True
        owner = str(entry.get("owner_chat_id") or "").strip()
        return owner == chat_id

    def _send_rules(self, chat_id: str, user: dict, edit_message_id: int | None = None) -> None:
        fresh = self.db.get_telegram_user(chat_id) or user
        entries = self._visible_entries(chat_id, fresh)
        notif_btn = {
            "text": self._tr(fresh, "btn_notif_on") if fresh.get("enabled") else self._tr(fresh, "btn_notif_off"),
            "callback_data": "toggle_me",
        }
        buttons: list[list[dict[str, str]]] = []
        blocks = [self._tr(fresh, "rules_title")]

        if not entries:
            blocks.append(self._tr(fresh, "rules_empty"))
        else:
            for entry in entries:
                rid = str(entry.get("id") or "?")
                name = html.escape(str(entry.get("name") or rid))
                enabled = bool(entry.get("enabled", True))
                icon = "✅" if enabled else "⏸"
                reg = entry.get("regions") or entry.get("region") or self._tr(fresh, "all_belarus")
                price = f"  •  ≤ {entry['max_price_byn']} BYN" if entry.get("max_price_byn") else ""
                exc = _entry_exclude_words(entry)
                exc_line = f"\n     🚫 {html.escape(', '.join(exc))}" if exc else ""
                blocks.append(f"{icon}  <b>{name}</b>\n     {html.escape(str(reg))}{price}{exc_line}")
                if self._can_edit_rule(chat_id, fresh, entry):
                    buttons.append([
                        {"text": f"{'⏸' if enabled else '▶️'}  {name[:16]}", "callback_data": f"toggle_rule:{rid}"},
                        {"text": "⚙️", "callback_data": f"rule_cfg:{rid}"},
                        {"text": "🗑", "callback_data": f"del_rule:{rid}"},
                    ])

        buttons.append([{"text": self._tr(fresh, "btn_add_rule"), "callback_data": "wizard_start"}])
        buttons.append([notif_btn])
        buttons.append([{"text": self._tr(fresh, "btn_back"), "callback_data": "menu"}])
        self._safe_send(
            chat_id,
            "\n\n".join(blocks),
            reply_markup={"inline_keyboard": buttons},
            edit_message_id=edit_message_id,
        )

    # ------------------------------------------------------------------
    # Rule CRUD
    # ------------------------------------------------------------------
    def _toggle_rule(self, chat_id: str, user: dict, rule_id: str, edit_message_id: int | None = None) -> None:
        entries = _load_yaml_entries(self.rules_path)
        for entry in entries:
            if str(entry.get("id") or "") == rule_id:
                if not self._can_edit_rule(chat_id, user, entry):
                    self._safe_send(chat_id, self._tr(user, "no_perm"))
                    return
                entry["enabled"] = not bool(entry.get("enabled", True))
                _save_yaml_entries(self.rules_path, entries)
                if self._on_rules_changed:
                    self._on_rules_changed()
                if edit_message_id is not None:
                    self._send_rules(chat_id, user, edit_message_id=edit_message_id)
                else:
                    self._safe_send(chat_id, f"{'✅' if entry['enabled'] else '⏸'} <code>{html.escape(rule_id)}</code>")
                return
        self._safe_send(chat_id, self._tr(user, "rule_not_found"))

    def _delete_rule(self, chat_id: str, user: dict, rule_id: str, edit_message_id: int | None = None) -> None:
        entries = _load_yaml_entries(self.rules_path)
        target = next((e for e in entries if str(e.get("id") or "") == rule_id), None)
        if target is None:
            self._safe_send(chat_id, self._tr(user, "rule_not_found"))
            return
        if not self._can_edit_rule(chat_id, user, target):
            self._safe_send(chat_id, self._tr(user, "no_perm"))
            return
        kept = [e for e in entries if str(e.get("id") or "") != rule_id]
        _save_yaml_entries(self.rules_path, kept)
        self.db.unassign_user_rule(chat_id, rule_id)
        if self._on_rules_changed:
            self._on_rules_changed()
        if edit_message_id is not None:
            self._send_rules(chat_id, user, edit_message_id=edit_message_id)
        else:
            self._safe_send(chat_id, self._tr(user, "rule_deleted", rid=html.escape(rule_id)))

    def _send_rule_settings(
        self,
        chat_id: str,
        user: dict,
        rule_id: str,
        edit_message_id: int | None = None,
    ) -> None:
        fresh = self.db.get_telegram_user(chat_id) or user
        entries = _load_yaml_entries(self.rules_path)
        entry = next((e for e in entries if str(e.get("id") or "") == rule_id), None)
        if entry is None:
            self._safe_send(chat_id, self._tr(fresh, "rule_not_found"))
            return
        if not self._can_edit_rule(chat_id, fresh, entry):
            self._safe_send(chat_id, self._tr(fresh, "no_perm"))
            return
        name = html.escape(str(entry.get("name") or rule_id))
        reg = entry.get("regions") or entry.get("region") or self._tr(fresh, "all_belarus")
        price = f"  •  ≤ {entry['max_price_byn']} BYN" if entry.get("max_price_byn") else ""
        exc = _entry_exclude_words(entry)
        exc_text = html.escape(", ".join(exc)) if exc else f"<i>{self._tr(fresh, 'rule_exc_none')}</i>"
        text = (
            f"{self._tr(fresh, 'rule_settings_title', name=name)}\n"
            f"{html.escape(str(reg))}{price}\n\n"
            f"{self._tr(fresh, 'rule_exc_label', words=exc_text)}"
        )
        buttons: list[list[dict[str, str]]] = [
            [{"text": self._tr(fresh, "btn_exc_add"), "callback_data": f"rule_exc_add:{rule_id}"}],
        ]
        if exc:
            buttons.append([{"text": self._tr(fresh, "btn_exc_clear"), "callback_data": f"rule_exc_clear:{rule_id}"}])
        buttons.append([{"text": self._tr(fresh, "btn_back"), "callback_data": "rules"}])
        self._safe_send(chat_id, text, reply_markup={"inline_keyboard": buttons}, edit_message_id=edit_message_id)

    def _start_exclude_wizard(
        self,
        chat_id: str,
        user: dict,
        rule_id: str,
        edit_message_id: int | None = None,
    ) -> None:
        fresh = self.db.get_telegram_user(chat_id) or user
        entries = _load_yaml_entries(self.rules_path)
        entry = next((e for e in entries if str(e.get("id") or "") == rule_id), None)
        if entry is None:
            self._safe_send(chat_id, self._tr(fresh, "rule_not_found"))
            return
        if not self._can_edit_rule(chat_id, fresh, entry):
            self._safe_send(chat_id, self._tr(fresh, "no_perm"))
            return
        self._wizards[chat_id] = {"step": "rule_exc_add", "rule_id": rule_id}
        buttons = [[{"text": self._tr(fresh, "btn_back"), "callback_data": f"rule_cfg:{rule_id}"}]]
        self._safe_send(
            chat_id,
            self._tr(fresh, "wiz_exc_prompt", rid=html.escape(rule_id)),
            reply_markup={"inline_keyboard": buttons},
            edit_message_id=edit_message_id,
        )

    def _add_rule_exclude_words(self, chat_id: str, user: dict, rule_id: str, raw_words: str) -> None:
        new_words = _parse_csv_words(raw_words)
        entries = _load_yaml_entries(self.rules_path)
        entry = next((e for e in entries if str(e.get("id") or "") == rule_id), None)
        if entry is None:
            self._safe_send(chat_id, self._tr(user, "rule_not_found"))
            return
        if not self._can_edit_rule(chat_id, user, entry):
            self._safe_send(chat_id, self._tr(user, "no_perm"))
            return
        merged = _entry_exclude_words(entry)
        seen = {w.casefold() for w in merged}
        for w in new_words:
            if w.casefold() not in seen:
                seen.add(w.casefold())
                merged.append(w)
        if merged:
            entry["exclude_words"] = merged
        else:
            entry.pop("exclude_words", None)
        _save_yaml_entries(self.rules_path, entries)
        if self._on_rules_changed:
            self._on_rules_changed()
        self._send_rule_settings(chat_id, user, rule_id)

    def _clear_rule_exclude(
        self,
        chat_id: str,
        user: dict,
        rule_id: str,
        edit_message_id: int | None = None,
    ) -> None:
        entries = _load_yaml_entries(self.rules_path)
        entry = next((e for e in entries if str(e.get("id") or "") == rule_id), None)
        if entry is None:
            self._safe_send(chat_id, self._tr(user, "rule_not_found"))
            return
        if not self._can_edit_rule(chat_id, user, entry):
            self._safe_send(chat_id, self._tr(user, "no_perm"))
            return
        entry.pop("exclude_words", None)
        _save_yaml_entries(self.rules_path, entries)
        if self._on_rules_changed:
            self._on_rules_changed()
        self._send_rule_settings(chat_id, user, rule_id, edit_message_id=edit_message_id)

    def _cmd_set_exclude(self, chat_id: str, user: dict, arg: str) -> None:
        parts = arg.split(maxsplit=1)
        if len(parts) < 2:
            return
        rule_id, words_raw = parts[0].strip(), parts[1].strip()
        entries = _load_yaml_entries(self.rules_path)
        entry = next((e for e in entries if str(e.get("id") or "") == rule_id), None)
        if entry is None:
            self._safe_send(chat_id, self._tr(user, "rule_not_found"))
            return
        if not self._can_edit_rule(chat_id, user, entry):
            self._safe_send(chat_id, self._tr(user, "no_perm"))
            return
        if words_raw in ("-", "0", "none", "clear"):
            entry.pop("exclude_words", None)
        else:
            words = _parse_csv_words(words_raw)
            if words:
                entry["exclude_words"] = words
            else:
                entry.pop("exclude_words", None)
        _save_yaml_entries(self.rules_path, entries)
        if self._on_rules_changed:
            self._on_rules_changed()
        self._safe_send(chat_id, self._tr(user, "rule_exc_saved", rid=html.escape(rule_id)))

    def _cmd_set_price(self, chat_id: str, user: dict, arg: str) -> None:
        parts = arg.split()
        if len(parts) < 2:
            return
        rule_id = parts[0]
        try:
            max_p = float(parts[1].replace(",", "."))
        except ValueError:
            return
        entries = _load_yaml_entries(self.rules_path)
        for entry in entries:
            if str(entry.get("id") or "") == rule_id:
                if not self._can_edit_rule(chat_id, user, entry):
                    self._safe_send(chat_id, self._tr(user, "no_perm"))
                    return
                if max_p <= 0:
                    entry.pop("max_price_byn", None)
                else:
                    entry["max_price_byn"] = int(max_p) if max_p.is_integer() else max_p
                _save_yaml_entries(self.rules_path, entries)
                if self._on_rules_changed:
                    self._on_rules_changed()
                self._safe_send(chat_id, f"✅ <code>{html.escape(rule_id)}</code>")
                return

    def _cmd_set_interval(self, chat_id: str, user: dict, arg: str) -> None:
        parts = arg.split()
        if len(parts) < 2 or not parts[1].isdigit():
            return
        rule_id, minutes = parts[0], max(5, int(parts[1]))
        entries = _load_yaml_entries(self.rules_path)
        for entry in entries:
            if str(entry.get("id") or "") == rule_id:
                if not self._can_edit_rule(chat_id, user, entry):
                    self._safe_send(chat_id, self._tr(user, "no_perm"))
                    return
                entry["interval_minutes"] = minutes
                _save_yaml_entries(self.rules_path, entries)
                if self._on_rules_changed:
                    self._on_rules_changed()
                self._safe_send(chat_id, f"✅ <code>{html.escape(rule_id)}</code>: {minutes}m")
                return

    def _cmd_set_pages(self, chat_id: str, user: dict, arg: str) -> None:
        parts = arg.split()
        if len(parts) < 2 or not parts[1].isdigit():
            return
        rule_id, pages = parts[0], max(1, min(5, int(parts[1])))
        entries = _load_yaml_entries(self.rules_path)
        for entry in entries:
            if str(entry.get("id") or "") == rule_id:
                if not self._can_edit_rule(chat_id, user, entry):
                    self._safe_send(chat_id, self._tr(user, "no_perm"))
                    return
                entry["max_pages"] = pages
                _save_yaml_entries(self.rules_path, entries)
                if self._on_rules_changed:
                    self._on_rules_changed()
                self._safe_send(chat_id, f"✅ <code>{html.escape(rule_id)}</code>: {pages}")
                return

    # ------------------------------------------------------------------
    # Hidden Admin Panel & Commands
    # ------------------------------------------------------------------
    def _send_admin_menu(self, chat_id: str, edit_message_id: int | None = None) -> None:
        dedup_state = "ON" if self.notifier.config.dedup_global else "OFF"
        text = (
            "<b>Admin</b>\n\n"
            f"Dedup: <b>{dedup_state}</b>\n\n"
            "<code>/users</code>  •  <code>/ban ID</code>  •  <code>/unban ID</code>\n"
            "<code>/userrules ID</code>  •  <code>/adduserrule ID q | r | p</code>\n"
            "<code>/deluserrule ID RID</code>  •  <code>/setrole ID admin|user</code>\n"
            "<code>/logs</code>  •  <code>/retry</code>  •  <code>/stop</code>"
        )
        buttons = [
            [
                {"text": "👥  Users", "callback_data": "users"},
                {"text": f"🧩  Dedup: {dedup_state}", "callback_data": "toggle_dedup"},
            ],
            [
                {"text": "📄  Logs", "callback_data": "logs"},
                {"text": "🛑  Stop", "callback_data": "stop"},
            ],
            [{"text": "⬅️  Menu", "callback_data": "menu"}],
        ]
        self._safe_send(chat_id, text, reply_markup={"inline_keyboard": buttons}, edit_message_id=edit_message_id)

    def _send_users(self, chat_id: str, edit_message_id: int | None = None) -> None:
        users = self.db.list_telegram_users()
        lines = ["<b>Users</b>"]
        buttons: list[list[dict[str, str]]] = []
        for u in users:
            cid = u["chat_id"]
            flags = []
            if u["role"] == "admin":
                flags.append("admin")
            if u["banned"]:
                flags.append("BANNED")
            tag = f" ({', '.join(flags)})" if flags else ""
            lines.append(f"• <code>{html.escape(cid)}</code>{tag}")
            buttons.append([{"text": f"👤  {cid}{tag}", "callback_data": f"user_view:{cid}"}])
        buttons.append([{"text": "⬅️  Admin", "callback_data": "admin"}])
        self._safe_send(chat_id, "\n\n".join(lines), reply_markup={"inline_keyboard": buttons}, edit_message_id=edit_message_id)

    def _send_user_rules(self, chat_id: str, target_cid: str, edit_message_id: int | None = None) -> None:
        target = self.db.get_telegram_user(target_cid)
        if target is None:
            self._safe_send(chat_id, "User not found.")
            return
        entries = _load_yaml_entries(self.rules_path)
        by_id = {str(e.get("id") or ""): e for e in entries}
        assigned = self.db.list_user_rules(target_cid)
        owned = [str(e.get("id") or "") for e in entries if str(e.get("owner_chat_id") or "") == target_cid]
        effective_ids = list(dict.fromkeys([*assigned, *owned]))

        lines = [
            f"<b>User</b> <code>{html.escape(target_cid)}</code>",
            f"Role: <b>{target['role']}</b>  |  Bot: {'⛔' if target['banned'] else '✅'}",
        ]
        buttons: list[list[dict[str, str]]] = []
        if effective_ids:
            for rid in effective_ids:
                e = by_id.get(rid)
                label = e.get("name", rid) if e else rid
                lines.append(f"• <code>{html.escape(rid)}</code> — {html.escape(str(label))}")
                buttons.append([{"text": f"🗑  {rid}", "callback_data": f"user_delrule:{target_cid}:{rid}"}])
        else:
            lines.append("<i>No personal rules.</i>")

        buttons.append([{"text": "➕  Add rule for user", "callback_data": f"user_wiz:{target_cid}"}])
        buttons.append([
            {"text": "✅ Unban Bot" if target["banned"] else "⛔ Ban Bot", "callback_data": f"ban_bot:{target_cid}:{0 if target['banned'] else 1}"},
        ])
        buttons.append([{"text": "⬅️  Users", "callback_data": "users"}])
        self._safe_send(chat_id, "\n\n".join(lines), reply_markup={"inline_keyboard": buttons}, edit_message_id=edit_message_id)

    def _cmd_ban(self, chat_id: str, arg: str, banned: bool) -> None:
        target = arg.strip()
        if not target or target == chat_id:
            return
        if self.db.set_user_banned(target, banned):
            self._safe_send(chat_id, f"{'⛔ Banned' if banned else '✅ Unbanned'} <code>{html.escape(target)}</code>.")

    def _cmd_set_role(self, chat_id: str, arg: str) -> None:
        parts = arg.split()
        if len(parts) >= 2 and self.db.set_telegram_user_role(parts[0], parts[1]):
            self._safe_send(chat_id, f"✅ Role updated for <code>{html.escape(parts[0])}</code>.")

    def _cmd_add_user_rule(self, chat_id: str, user: dict, arg: str) -> None:
        parts = arg.split(maxsplit=1)
        if len(parts) < 2:
            return
        target_cid, spec = parts[0].strip(), parts[1].strip()
        if self.db.get_telegram_user(target_cid) is None:
            self._safe_send(chat_id, "User not found.")
            return
        self._quick_add_rule(chat_id, user, spec, owner_chat_id=target_cid)

    def _remove_user_rule(self, target_cid: str, rule_id: str) -> bool:
        removed_link = self.db.unassign_user_rule(target_cid, rule_id)
        entries = _load_yaml_entries(self.rules_path)
        kept = []
        removed_yaml = False
        for e in entries:
            if str(e.get("id") or "") == rule_id and str(e.get("owner_chat_id") or "") == target_cid:
                if not self.db.list_rule_users(rule_id):
                    removed_yaml = True
                    continue
            kept.append(e)
        if removed_yaml:
            _save_yaml_entries(self.rules_path, kept)
            if self._on_rules_changed:
                self._on_rules_changed()
        return removed_link or removed_yaml

    def _cmd_del_user_rule(self, chat_id: str, arg: str) -> None:
        parts = arg.split()
        if len(parts) >= 2 and self._remove_user_rule(parts[0], parts[1]):
            self._safe_send(chat_id, f"🗑 Removed <code>{html.escape(parts[1])}</code>.")

    def _cmd_set_dedup(self, chat_id: str, arg: str) -> None:
        low = arg.strip().lower()
        if low in ("on", "true", "1"):
            self.notifier.config = replace(self.notifier.config, dedup_global=True)
            self._safe_send(chat_id, "✅ Dedup: ON")
        elif low in ("off", "false", "0"):
            self.notifier.config = replace(self.notifier.config, dedup_global=False)
            self._safe_send(chat_id, "✅ Dedup: OFF")

    def _cmd_logs(self, chat_id: str, arg: str) -> None:
        count = max(5, min(50, int(arg))) if arg.strip().isdigit() else 20
        log_path = self.rules_path.parent / "logs" / "jcufar.log"
        if not log_path.is_file():
            self._safe_send(chat_id, "No logs yet.")
            return
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-count:]
        safe = redact_secrets("\n".join(lines), (self.notifier.config.bot_token,))
        self._safe_send(chat_id, f"<pre>{html.escape(safe[-3500:])}</pre>")

    # ------------------------------------------------------------------
    # Wizards
    # ------------------------------------------------------------------
    def _quick_add_rule(self, chat_id: str, user: dict, arg: str, owner_chat_id: str | None = None) -> None:
        parts = [p.strip() for p in arg.split("|")]
        query = parts[0]
        if not query:
            return
        region_in = parts[1] if len(parts) > 1 and parts[1] else None
        max_price = parts[2] if len(parts) > 2 and parts[2] else None
        region_display = None
        if region_in and region_in.lower() not in ("all", "все", "усе", "-"):
            try:
                _s, region_display = resolve_region(region_in)
            except ValueError as exc:
                self._safe_send(chat_id, html.escape(str(exc)))
                return
        self._commit_new_rule(chat_id, user, query, region_display, max_price, owner_chat_id=owner_chat_id)

    def _start_wizard(self, chat_id: str, user: dict, owner_chat_id: str | None = None) -> None:
        self._wizards[chat_id] = {"step": "query", "owner_chat_id": owner_chat_id}
        self._safe_send(chat_id, self._tr(user, "wiz_query"))

    def _handle_wizard_text(self, chat_id: str, user: dict, text: str = "") -> None:
        state = self._wizards.get(chat_id)
        if not state:
            return
        step = state["step"]
        if step == "query":
            state["query"] = text
            state["step"] = "region"
            is_be = user.get("lang") == "be-tarask"
            buttons = [
                [{"text": be_lbl if is_be else en_lbl, "callback_data": f"wiz_reg:{slug}"}]
                for slug, en_lbl, be_lbl in _WIZARD_REGIONS
            ]
            self._safe_send(
                chat_id,
                self._tr(user, "wiz_region"),
                reply_markup={"inline_keyboard": buttons},
            )
            return
        if step == "price":
            self._wizards.pop(chat_id, None)
            price = None if text in ("0", "-") else text
            self._commit_new_rule(
                chat_id,
                user,
                state["query"],
                state.get("region"),
                price,
                owner_chat_id=state.get("owner_chat_id"),
            )
            return
        if step == "rule_exc_add":
            self._wizards.pop(chat_id, None)
            self._add_rule_exclude_words(chat_id, user, str(state["rule_id"]), text)

    def _handle_wizard_region(self, chat_id: str, user: dict, slug: str) -> None:
        state = self._wizards.get(chat_id)
        if not state or "query" not in state:
            return
        if slug:
            try:
                _s, display = resolve_region(slug)
                state["region"] = display
            except ValueError:
                state["region"] = None
        else:
            state["region"] = None
        state["step"] = "price"
        self._safe_send(chat_id, self._tr(user, "wiz_price"))

    def _commit_new_rule(
        self,
        chat_id: str,
        user: dict,
        query: str,
        region_display: str | None,
        max_price_raw: str | None,
        owner_chat_id: str | None = None,
    ) -> None:
        entries = _load_yaml_entries(self.rules_path)
        existing_ids = {str(e.get("id") or "").strip() for e in entries}
        rule_id = _slugify_id(query, existing_ids)
        entry: dict[str, Any] = {
            "id": rule_id,
            "name": query,
            "query": query,
            "interval_minutes": 5,
            "enabled": True,
        }
        if owner_chat_id:
            entry["owner_chat_id"] = str(owner_chat_id)
        if region_display:
            entry["region"] = region_display
        if max_price_raw:
            try:
                val = float(max_price_raw.replace(",", "."))
                if val > 0:
                    entry["max_price_byn"] = int(val) if val.is_integer() else val
            except ValueError:
                pass
        entries.append(entry)
        _save_yaml_entries(self.rules_path, entries)
        if self._on_rules_changed:
            self._on_rules_changed()
        self._safe_send(chat_id, self._tr(user, "rule_added", rid=html.escape(rule_id)))

    def _safe_send(
        self,
        chat_id: str,
        text: str,
        reply_markup: dict[str, Any] | None = None,
        edit_message_id: int | None = None,
    ) -> None:
        try:
            if edit_message_id is not None:
                try:
                    self.notifier.edit_message_text(chat_id, int(edit_message_id), text, reply_markup=reply_markup)
                    return
                except TelegramError:
                    pass
            self.notifier.send_text(text, chat_id=chat_id, reply_markup=reply_markup)
        except TelegramError as exc:
            log.warning("Telegram send error (%s): %s", chat_id, exc)
