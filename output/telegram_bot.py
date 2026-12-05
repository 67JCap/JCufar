"""Interactive Telegram bot controller for JCufar with 3 access levels.

Access levels:
  1 - Notifications only (/status, /rules view-only, /mute, /unmute)
  2 - Default: notifications + rule & search settings (/addrule, /toggle, /delrule,
      /setprice, /setinterval, /setpages, /retry)
  3 - Hidden admin level: user management (/adduser, /deluser, /setrole, /users)
      and system controls (/admin, /setdedup, /broadcast, /logs, /stop).
      Level 3 commands are hidden from /menu and /help.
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
from core.regions import build_search_url, resolve_region
from core.rules import load_rules
from output.telegram import TelegramError, TelegramNotifier

log = logging.getLogger("jcufar")

_WIZARD_REGIONS: tuple[tuple[str, str], ...] = (
    ("minsk", "Минск"),
    ("vitebsk", "Витебск"),
    ("brest", "Брест"),
    ("gomel", "Гомель"),
    ("grodno", "Гродно"),
    ("mogilev", "Могилёв"),
    ("", "Вся Беларусь"),
)

_LEVEL_LABELS: dict[int, str] = {
    1: "1 — только уведомления",
    2: "2 — уведомления и настройка правил",
    3: "3 — полный доступ",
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
    text = "# Правила JCufar\n" + yaml.safe_dump(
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


class TelegramBotHandler:
    """Processes Telegram bot commands and inline buttons for JCufar."""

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

    def poll_once(self) -> int:
        """Fetch and handle pending Telegram updates. Returns number of processed updates."""
        if not self._webhook_cleared:
            self._webhook_cleared = True
            self.notifier.delete_webhook(drop_pending_updates=False)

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
                log.warning("Ошибка опроса команд Telegram (getUpdates): %s", msg)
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
                log.warning("Ошибка обработки команды Telegram: %s", exc)
            finally:
                if isinstance(upd_id, int):
                    self.db.set_bot_state("tg_update_offset", str(upd_id + 1))
        return processed

    # ------------------------------------------------------------------
    # Authorization
    # ------------------------------------------------------------------
    def _authorize(self, chat_id: str) -> dict | None:
        user = self.db.get_telegram_user(chat_id)
        if user is None:
            try:
                self.notifier.send_text(
                    "Доступ ограничен.\n\n"
                    f"Ваш <code>chat_id</code>: <code>{html.escape(chat_id)}</code>\n"
                    "Передайте его администратору для добавления.",
                    chat_id=chat_id,
                )
            except TelegramError:
                pass
            return None
        return user

    @staticmethod
    def _level(user: dict) -> int:
        if "level" in user:
            return int(user["level"])
        return Database.normalize_access_level(user.get("role"))

    # ------------------------------------------------------------------
    # Messages & Commands
    # ------------------------------------------------------------------
    def _handle_message(self, msg: dict[str, Any]) -> None:
        chat = msg.get("chat") or {}
        chat_id = str(chat.get("id") or "").strip()
        if not chat_id:
            return
        text = str(msg.get("text") or "").strip()
        if not text:
            return

        user = self._authorize(chat_id)
        if user is None:
            return

        log.info("Telegram сообщение от %s (lvl %d): %s", chat_id, self._level(user), text[:60])
        if text.startswith("/"):
            self._wizards.pop(chat_id, None)
            self._dispatch_command(chat_id, user, text)
            return

        if chat_id in self._wizards:
            self._handle_wizard_text(chat_id, user, text)
            return

        self._send_main_menu(chat_id, user)

    def _dispatch_command(self, chat_id: str, user: dict, text: str) -> None:
        parts = text.split(maxsplit=1)
        cmd = parts[0].split("@")[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        lvl = self._level(user)

        # --- Level 1 (everyone authorized) ---
        if cmd in ("/start", "/menu", "/help"):
            self._send_main_menu(chat_id, user)
            return
        if cmd == "/status":
            self._send_status(chat_id)
            return
        if cmd == "/rules":
            self._send_rules(chat_id, user)
            return
        if cmd == "/mute":
            self.db.set_telegram_user_enabled(chat_id, False)
            self._safe_send(chat_id, "🔕 Ваши уведомления приостановлены.\n\nВключить снова: /unmute")
            return
        if cmd == "/unmute":
            self.db.set_telegram_user_enabled(chat_id, True)
            self._safe_send(chat_id, "🔔 Ваши уведомления включены!")
            return

        # --- Level 2 (notifications + rule settings) ---
        if cmd == "/addrule":
            if lvl < 2:
                self._safe_send(chat_id, "⛔ У вас доступ уровня 1 (только уведомления).")
                return
            if arg:
                self._quick_add_rule(chat_id, arg)
            else:
                self._start_wizard(chat_id)
            return
        if cmd == "/toggle":
            if lvl < 2:
                self._safe_send(chat_id, "⛔ У вас доступ уровня 1 (только уведомления).")
                return
            self._toggle_rule(chat_id, arg)
            return
        if cmd == "/delrule":
            if lvl < 2:
                self._safe_send(chat_id, "⛔ У вас доступ уровня 1 (только уведомления).")
                return
            self._delete_rule(chat_id, arg)
            return
        if cmd == "/setprice":
            if lvl < 2:
                self._safe_send(chat_id, "⛔ У вас доступ уровня 1 (только уведомления).")
                return
            self._cmd_set_price(chat_id, arg)
            return
        if cmd == "/setinterval":
            if lvl < 2:
                self._safe_send(chat_id, "⛔ У вас доступ уровня 1 (только уведомления).")
                return
            self._cmd_set_interval(chat_id, arg)
            return
        if cmd == "/setpages":
            if lvl < 2:
                self._safe_send(chat_id, "⛔ У вас доступ уровня 1 (только уведомления).")
                return
            self._cmd_set_pages(chat_id, arg)
            return
        if cmd == "/retry":
            if lvl < 2:
                self._safe_send(chat_id, "⛔ У вас доступ уровня 1 (только уведомления).")
                return
            self._cmd_retry(chat_id)
            return

        # --- Level 3 (HIDDEN commands — never revealed to lower levels) ---
        if lvl >= 3:
            if cmd == "/admin":
                self._send_admin_menu(chat_id)
                return
            if cmd == "/users":
                self._send_users(chat_id)
                return
            if cmd == "/adduser":
                self._cmd_add_user(chat_id, arg)
                return
            if cmd == "/setrole":
                self._cmd_set_role(chat_id, arg)
                return
            if cmd == "/deluser":
                self._cmd_del_user(chat_id, arg)
                return
            if cmd == "/setdedup":
                self._cmd_set_dedup(chat_id, arg)
                return
            if cmd == "/broadcast":
                self._cmd_broadcast(chat_id, arg)
                return
            if cmd == "/userrules":
                self._send_user_rules(chat_id, arg.strip())
                return
            if cmd == "/adduserrule":
                self._cmd_add_user_rule(chat_id, arg)
                return
            if cmd == "/assignrule":
                self._cmd_assign_rule(chat_id, arg)
                return
            if cmd == "/deluserrule":
                self._cmd_del_user_rule(chat_id, arg)
                return
            if cmd == "/logs":
                self._cmd_logs(chat_id, arg)
                return
            if cmd == "/stop":
                self._safe_send(chat_id, "🛑 Запрос на остановку JCufar отправлен.")
                if self._on_stop:
                    self._on_stop()
                return

        self._safe_send(chat_id, "Неизвестная команда. Откройте /menu для списка действий.")

    # ------------------------------------------------------------------
    # Inline Callbacks
    # ------------------------------------------------------------------
    def _handle_callback(self, cb: dict[str, Any]) -> None:
        cb_id = str(cb.get("id") or "")
        msg = cb.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id") or "").strip()
        msg_id = msg.get("message_id")
        data = str(cb.get("data") or "")
        if not chat_id:
            return

        user = self._authorize(chat_id)
        if user is None:
            self.notifier.answer_callback_query(cb_id, "Доступ ограничен")
            return

        self.notifier.answer_callback_query(cb_id)
        lvl = self._level(user)

        if data == "menu":
            self._send_main_menu(chat_id, user, edit_message_id=msg_id)
        elif data == "status":
            self._send_status(chat_id, edit_message_id=msg_id)
        elif data == "rules":
            self._send_rules(chat_id, user, edit_message_id=msg_id)
        elif data == "toggle_me":
            cur = self.db.get_telegram_user(chat_id)
            new_state = not bool(cur and cur["enabled"])
            self.db.set_telegram_user_enabled(chat_id, new_state)
            self._send_main_menu(chat_id, user, edit_message_id=msg_id)
        elif data.startswith("toggle_rule:"):
            if lvl < 2:
                self._safe_send(chat_id, "⛔ У вас доступ уровня 1 (только уведомления).")
                return
            rule_id = data.split(":", 1)[1]
            self._toggle_rule(chat_id, rule_id)
        elif data == "wizard_start":
            if lvl < 2:
                self._safe_send(chat_id, "⛔ У вас доступ уровня 1 (только уведомления).")
                return
            self._start_wizard(chat_id)
        elif data.startswith("wiz_reg:"):
            if lvl < 2:
                return
            slug = data.split(":", 1)[1]
            self._handle_wizard_region(chat_id, slug)
        elif data == "retry":
            if lvl < 2:
                return
            self._cmd_retry(chat_id)
        elif data == "rule_help":
            if lvl < 2:
                return
            self._send_rule_settings_help(chat_id, edit_message_id=msg_id)
        # Hidden Level 3 callbacks
        elif lvl >= 3:
            if data == "admin":
                self._send_admin_menu(chat_id, edit_message_id=msg_id)
            elif data == "users":
                self._send_users(chat_id, edit_message_id=msg_id)
            elif data == "toggle_dedup":
                new_dedup = not self.notifier.config.dedup_global
                self.notifier.config = replace(self.notifier.config, dedup_global=new_dedup)
                self._send_admin_menu(chat_id, edit_message_id=msg_id)
            elif data.startswith("user_view:"):
                self._send_user_rules(chat_id, data.split(":", 1)[1], edit_message_id=msg_id)
            elif data.startswith("user_role:"):
                _, target_cid, raw_lvl = data.split(":", 2)
                self.db.set_telegram_user_role(target_cid, raw_lvl)
                self._send_user_rules(chat_id, target_cid, edit_message_id=msg_id)
            elif data.startswith("user_wiz:"):
                target_cid = data.split(":", 1)[1]
                self._start_wizard(chat_id, target_chat_id=target_cid)
            elif data.startswith("user_assign_list:"):
                self._send_assign_rule_list(chat_id, data.split(":", 1)[1], edit_message_id=msg_id)
            elif data.startswith("user_assign:"):
                _, target_cid, rule_id = data.split(":", 2)
                self.db.assign_user_rule(target_cid, rule_id)
                self._send_user_rules(chat_id, target_cid, edit_message_id=msg_id)
            elif data.startswith("user_delrule:"):
                _, target_cid, rule_id = data.split(":", 2)
                self._remove_user_rule(target_cid, rule_id)
                self._send_user_rules(chat_id, target_cid, edit_message_id=msg_id)
            elif data == "logs":
                self._cmd_logs(chat_id, "15")
            elif data == "stop":
                self._safe_send(chat_id, "🛑 Останавливаю JCufar...")
                if self._on_stop:
                    self._on_stop()

    # ------------------------------------------------------------------
    # Views & Actions
    # ------------------------------------------------------------------
    def _send_main_menu(self, chat_id: str, user: dict, edit_message_id: int | None = None) -> None:
        fresh = self.db.get_telegram_user(chat_id) or user
        lvl = self._level(fresh)
        sub_label = "🔕  Отключить мои уведомления" if fresh.get("enabled") else "🔔  Включить мои уведомления"

        keyboard: list[list[dict[str, str]]] = [
            [
                {"text": "📋  Правила", "callback_data": "rules"},
                {"text": "📊  Статус", "callback_data": "status"},
            ],
            [{"text": sub_label, "callback_data": "toggle_me"}],
        ]
        if lvl >= 2:
            keyboard.append([
                {"text": "➕  Добавить правило", "callback_data": "wizard_start"},
                {"text": "⚙️  Настройки правил", "callback_data": "rule_help"},
            ])
            keyboard.append([
                {"text": "🔄  Повтор ошибок", "callback_data": "retry"},
            ])

        # NOTE: Level 3 commands are intentionally hidden from /menu and /help
        cmds = "/rules  •  /status  •  /mute  •  /unmute"
        if lvl >= 2:
            cmds += "\n/addrule  •  /toggle  •  /delrule  •  /setprice  •  /setinterval  •  /setpages  •  /retry"

        role_shown = _LEVEL_LABELS[1] if lvl == 1 else _LEVEL_LABELS[2]
        text = (
            "<b>JCufar — Панель управления</b>\n\n"
            f"Уведомления: {'🔔 включены' if fresh.get('enabled') else '🔕 на паузе'}\n"
            f"Уровень доступа: {role_shown}\n\n"
            f"Доступные команды:\n{cmds}"
        )
        self._safe_send(chat_id, text, reply_markup={"inline_keyboard": keyboard}, edit_message_id=edit_message_id)

    def _send_rule_settings_help(self, chat_id: str, edit_message_id: int | None = None) -> None:
        text = (
            "<b>Настройка параметров правил</b>\n\n"
            "• Изменить цену (BYN):\n"
            "  <code>/setprice ID МАКС [МИН]</code>\n"
            "  Пример: <code>/setprice iphone13 850 300</code> (или <code>0</code> чтобы снять лимит)\n\n"
            "• Изменить интервал (мин, минимум 5):\n"
            "  <code>/setinterval ID 15</code>\n\n"
            "• Глубина страниц (1–5):\n"
            "  <code>/setpages ID 2</code>\n\n"
            "• Удалить правило:\n"
            "  <code>/delrule ID</code>"
        )
        buttons = [[{"text": "⬅️  Назад в меню", "callback_data": "menu"}]]
        self._safe_send(chat_id, text, reply_markup={"inline_keyboard": buttons}, edit_message_id=edit_message_id)

    def _send_admin_menu(self, chat_id: str, edit_message_id: int | None = None) -> None:
        dedup_state = "вкл" if self.notifier.config.dedup_global else "выкл"
        text = (
            "<b>JCufar — Скрытая панель (Уровень 3)</b>\n\n"
            f"Глобальная дедупликация: <b>{dedup_state}</b>\n\n"
            "Скрытые команды:\n"
            "• <code>/users</code> — список пользователей\n"
            "• <code>/adduser CHAT_ID [1|2|3]</code> — добавить (по умолч. 2)\n"
            "• <code>/setrole CHAT_ID 1|2|3</code> — сменить уровень\n"
            "• <code>/deluser CHAT_ID</code> — удалить\n"
            "• <code>/userrules CHAT_ID</code> — правила пользователя\n"
            "• <code>/adduserrule CHAT_ID запрос | регион | цена</code>\n"
            "• <code>/assignrule CHAT_ID RULE_ID</code> — назначить правило\n"
            "• <code>/deluserrule CHAT_ID RULE_ID</code> — удалить правило\n"
            "• <code>/setdedup on|off</code> — дедупликация\n"
            "• <code>/broadcast ТЕКСТ</code> — рассылка всем\n"
            "• <code>/logs [N]</code> — последние строки лога\n"
            "• <code>/stop</code> — остановить JCufar"
        )
        buttons = [
            [
                {"text": "👥  Пользователи", "callback_data": "users"},
                {"text": f"🧩  Дедуп: {dedup_state}", "callback_data": "toggle_dedup"},
            ],
            [
                {"text": "📄  Логи", "callback_data": "logs"},
                {"text": "🛑  Стоп", "callback_data": "stop"},
            ],
            [{"text": "⬅️  Обычное меню", "callback_data": "menu"}],
        ]
        self._safe_send(chat_id, text, reply_markup={"inline_keyboard": buttons}, edit_message_id=edit_message_id)

    def _send_status(self, chat_id: str, edit_message_id: int | None = None) -> None:
        rules, _ = load_rules(self.rules_path)
        enabled_cnt = sum(1 for r in rules if r.enabled)
        outbox = self.db.outbox_counts("telegram")
        users = self.db.list_telegram_users()
        active_users = sum(1 for u in users if u["enabled"])
        text = (
            "<b>JCufar — Статус</b>\n\n"
            f"Правил всего: <b>{len(rules)}</b> (включено: <b>{enabled_cnt}</b>)\n"
            f"Найдено новых объявлений: <b>{self.db.count_new_ads()}</b>\n\n"
            f"Подписчиков Telegram: <b>{active_users}</b> из <b>{len(users)}</b>\n\n"
            f"Очередь Telegram:\n"
            f"• отправлено: <b>{outbox['sent']}</b>\n"
            f"• ожидает: <b>{outbox['pending']}</b>\n"
            f"• ошибок: <b>{outbox['failed']}</b>"
        )
        buttons = [[{"text": "⬅️  Назад в меню", "callback_data": "menu"}]]
        self._safe_send(chat_id, text, reply_markup={"inline_keyboard": buttons}, edit_message_id=edit_message_id)

    def _send_rules(self, chat_id: str, user: dict, edit_message_id: int | None = None) -> None:
        entries = _load_yaml_entries(self.rules_path)
        if not entries:
            self._safe_send(
                chat_id,
                "Правил в rules.yaml пока нет.",
                reply_markup={"inline_keyboard": [[{"text": "⬅️  Назад в меню", "callback_data": "menu"}]]},
                edit_message_id=edit_message_id,
            )
            return
        lvl = self._level(user)
        blocks = ["<b>Правила мониторинга:</b>"]
        buttons: list[list[dict[str, str]]] = []
        assigned = set(self.db.list_user_rules(chat_id))
        for entry in entries:
            rid = str(entry.get("id") or "?")
            owner = str(entry.get("owner_chat_id") or "").strip()
            if lvl < 3 and owner and owner != chat_id and rid not in assigned:
                continue
            name = html.escape(str(entry.get("name") or rid))
            enabled = bool(entry.get("enabled", True))
            icon = "✅" if enabled else "⏸"
            reg = entry.get("regions") or entry.get("region") or "вся Беларусь"
            price = f"\n   Цена: до {entry['max_price_byn']} BYN" if entry.get("max_price_byn") else ""
            interval = f" | интервал {entry.get('interval_minutes', 10)} мин"
            blocks.append(
                f"{icon}  <b>{name}</b>  (<code>{html.escape(rid)}</code>)\n"
                f"   Регион: {html.escape(str(reg))}{interval}{price}"
            )
            if lvl >= 2:
                action = "Выключить" if enabled else "Включить"
                buttons.append([{"text": f"{action}: {rid}", "callback_data": f"toggle_rule:{rid}"}])
        buttons.append([{"text": "⬅️  Назад в меню", "callback_data": "menu"}])
        self._safe_send(chat_id, "\n\n".join(blocks), reply_markup={"inline_keyboard": buttons}, edit_message_id=edit_message_id)

    def _toggle_rule(self, chat_id: str, rule_id: str) -> None:
        if not rule_id:
            self._safe_send(chat_id, "Укажите id правила: <code>/toggle iphone13</code>")
            return
        entries = _load_yaml_entries(self.rules_path)
        for entry in entries:
            if str(entry.get("id") or "") == rule_id:
                entry["enabled"] = not bool(entry.get("enabled", True))
                _save_yaml_entries(self.rules_path, entries)
                if self._on_rules_changed:
                    self._on_rules_changed()
                state = "включено ✅" if entry["enabled"] else "выключено ⏸"
                self._safe_send(chat_id, f"Правило <code>{html.escape(rule_id)}</code> {state}.")
                return
        self._safe_send(chat_id, f"Правило <code>{html.escape(rule_id)}</code> не найдено.")

    def _delete_rule(self, chat_id: str, rule_id: str) -> None:
        if not rule_id:
            self._safe_send(chat_id, "Укажите id правила: <code>/delrule iphone13</code>")
            return
        entries = _load_yaml_entries(self.rules_path)
        kept = [e for e in entries if str(e.get("id") or "") != rule_id]
        if len(kept) == len(entries):
            self._safe_send(chat_id, f"Правило <code>{html.escape(rule_id)}</code> не найдено.")
            return
        _save_yaml_entries(self.rules_path, kept)
        if self._on_rules_changed:
            self._on_rules_changed()
        self._safe_send(chat_id, f"🗑 Правило <code>{html.escape(rule_id)}</code> удалено.")

    def _cmd_set_price(self, chat_id: str, arg: str) -> None:
        parts = arg.split()
        if len(parts) < 2:
            self._safe_send(chat_id, "Использование: <code>/setprice ID МАКС_BYN [МИН_BYN]</code>")
            return
        rule_id = parts[0]
        try:
            max_p = float(parts[1].replace(",", "."))
            min_p = float(parts[2].replace(",", ".")) if len(parts) > 2 else None
        except ValueError:
            self._safe_send(chat_id, "Цена должна быть числом (BYN).")
            return
        entries = _load_yaml_entries(self.rules_path)
        for entry in entries:
            if str(entry.get("id") or "") == rule_id:
                if max_p <= 0:
                    entry.pop("max_price_byn", None)
                else:
                    entry["max_price_byn"] = int(max_p) if max_p.is_integer() else max_p
                if min_p is not None:
                    if min_p <= 0:
                        entry.pop("min_price_byn", None)
                    else:
                        entry["min_price_byn"] = int(min_p) if min_p.is_integer() else min_p
                _save_yaml_entries(self.rules_path, entries)
                if self._on_rules_changed:
                    self._on_rules_changed()
                self._safe_send(chat_id, f"✅ Цена для <code>{html.escape(rule_id)}</code> обновлена.")
                return
        self._safe_send(chat_id, f"Правило <code>{html.escape(rule_id)}</code> не найдено.")

    def _cmd_set_interval(self, chat_id: str, arg: str) -> None:
        parts = arg.split()
        if len(parts) < 2 or not parts[1].isdigit():
            self._safe_send(chat_id, "Использование: <code>/setinterval ID МИНУТЫ</code> (минимум 5)")
            return
        rule_id, minutes = parts[0], int(parts[1])
        if minutes < 5:
            self._safe_send(chat_id, "Минимальный интервал — 5 минут.")
            return
        entries = _load_yaml_entries(self.rules_path)
        for entry in entries:
            if str(entry.get("id") or "") == rule_id:
                entry["interval_minutes"] = minutes
                _save_yaml_entries(self.rules_path, entries)
                if self._on_rules_changed:
                    self._on_rules_changed()
                self._safe_send(chat_id, f"✅ Интервал для <code>{html.escape(rule_id)}</code>: {minutes} мин.")
                return
        self._safe_send(chat_id, f"Правило <code>{html.escape(rule_id)}</code> не найдено.")

    def _cmd_set_pages(self, chat_id: str, arg: str) -> None:
        parts = arg.split()
        if len(parts) < 2 or not parts[1].isdigit():
            self._safe_send(chat_id, "Использование: <code>/setpages ID 1..5</code>")
            return
        rule_id, pages = parts[0], int(parts[1])
        if not 1 <= pages <= 5:
            self._safe_send(chat_id, "Допустимо от 1 до 5 страниц.")
            return
        entries = _load_yaml_entries(self.rules_path)
        for entry in entries:
            if str(entry.get("id") or "") == rule_id:
                entry["max_pages"] = pages
                _save_yaml_entries(self.rules_path, entries)
                if self._on_rules_changed:
                    self._on_rules_changed()
                self._safe_send(chat_id, f"✅ Глубина страниц для <code>{html.escape(rule_id)}</code>: {pages}.")
                return
        self._safe_send(chat_id, f"Правило <code>{html.escape(rule_id)}</code> не найдено.")

    # ------------------------------------------------------------------
    # Level 3 (Hidden) Actions
    # ------------------------------------------------------------------
    def _send_users(self, chat_id: str, edit_message_id: int | None = None) -> None:
        users = self.db.list_telegram_users()
        blocks = ["<b>Пользователи Telegram:</b>"]
        user_lines = []
        buttons: list[list[dict[str, str]]] = []
        for u in users:
            icon = "🔔" if u["enabled"] else "🔕"
            lvl = self._level(u)
            cid = u["chat_id"]
            u_rules = self.db.list_user_rules(cid)
            rules_info = f", правил: {len(u_rules)}" if u_rules else ""
            user_lines.append(f"{icon}  <code>{html.escape(cid)}</code>  (уровень {lvl}{rules_info})")
            buttons.append([{"text": f"👤  {cid} (ур. {lvl})", "callback_data": f"user_view:{cid}"}])
        blocks.append("\n".join(user_lines) if user_lines else "Список пуст.")
        blocks.append(
            "Команды:\n"
            "• <code>/adduser CHAT_ID [1|2|3]</code>\n"
            "• <code>/setrole CHAT_ID 1|2|3</code>\n"
            "• <code>/deluser CHAT_ID</code>\n"
            "• <code>/userrules CHAT_ID</code>"
        )
        buttons.append([{"text": "⬅️  Панель уровня 3", "callback_data": "admin"}])
        self._safe_send(chat_id, "\n\n".join(blocks), reply_markup={"inline_keyboard": buttons}, edit_message_id=edit_message_id)

    def _send_user_rules(self, chat_id: str, target_cid: str, edit_message_id: int | None = None) -> None:
        if not target_cid:
            self._safe_send(chat_id, "Использование: <code>/userrules CHAT_ID</code>")
            return
        target_user = self.db.get_telegram_user(target_cid)
        if target_user is None:
            self._safe_send(chat_id, f"Пользователь <code>{html.escape(target_cid)}</code> не найден.")
            return

        entries = _load_yaml_entries(self.rules_path)
        by_id = {str(e.get("id") or ""): e for e in entries}
        assigned = self.db.list_user_rules(target_cid)
        owned = [str(e.get("id") or "") for e in entries if str(e.get("owner_chat_id") or "") == target_cid]
        effective_ids = list(dict.fromkeys([*assigned, *owned]))

        lines = [
            f"<b>Пользователь</b> <code>{html.escape(target_cid)}</code>",
            f"Уровень: <b>{self._level(target_user)}</b>  |  Уведомления: {'🔔 вкл' if target_user['enabled'] else '🔕 выкл'}",
        ]
        buttons: list[list[dict[str, str]]] = []
        if effective_ids:
            rule_blocks = ["<b>Личные/назначенные правила:</b>"]
            for rid in effective_ids:
                e = by_id.get(rid)
                if e:
                    reg = e.get("regions") or e.get("region") or "вся Беларусь"
                    rule_blocks.append(f"• <code>{html.escape(rid)}</code> — {html.escape(str(e.get('name') or rid))} ({html.escape(str(reg))})")
                else:
                    rule_blocks.append(f"• <code>{html.escape(rid)}</code> (нет в rules.yaml)")
                buttons.append([{"text": f"🗑  Удалить правило: {rid}", "callback_data": f"user_delrule:{target_cid}:{rid}"}])
            lines.append("\n".join(rule_blocks))
        else:
            lines.append("Правила: <i>все общие правила (персональный список не задан)</i>")

        buttons.append([
            {"text": "➕  Добавить правило", "callback_data": f"user_wiz:{target_cid}"},
            {"text": "🔗  Назначить из общих", "callback_data": f"user_assign_list:{target_cid}"},
        ])
        buttons.append([
            {"text": "Ур. 1", "callback_data": f"user_role:{target_cid}:1"},
            {"text": "Ур. 2", "callback_data": f"user_role:{target_cid}:2"},
            {"text": "Ур. 3", "callback_data": f"user_role:{target_cid}:3"},
        ])
        buttons.append([{"text": "⬅️  К пользователям", "callback_data": "users"}])
        self._safe_send(chat_id, "\n\n".join(lines), reply_markup={"inline_keyboard": buttons}, edit_message_id=edit_message_id)

    def _send_assign_rule_list(self, chat_id: str, target_cid: str, edit_message_id: int | None = None) -> None:
        entries = _load_yaml_entries(self.rules_path)
        buttons: list[list[dict[str, str]]] = []
        for e in entries:
            rid = str(e.get("id") or "")
            name = str(e.get("name") or rid)
            if rid:
                buttons.append([{"text": f"➕  {name} ({rid})", "callback_data": f"user_assign:{target_cid}:{rid}"}])
        buttons.append([{"text": "⬅️  Назад", "callback_data": f"user_view:{target_cid}"}])
        self._safe_send(
            chat_id,
            f"Выберите правило для назначения пользователю <code>{html.escape(target_cid)}</code>:",
            reply_markup={"inline_keyboard": buttons},
            edit_message_id=edit_message_id,
        )

    def _cmd_add_user_rule(self, chat_id: str, arg: str) -> None:
        parts = arg.split(maxsplit=1)
        if len(parts) < 2:
            self._safe_send(chat_id, "Использование: <code>/adduserrule CHAT_ID запрос | регион | макс_цена</code>")
            return
        target_cid, rule_spec = parts[0].strip(), parts[1].strip()
        if self.db.get_telegram_user(target_cid) is None:
            self._safe_send(chat_id, f"Пользователь <code>{html.escape(target_cid)}</code> не найден.")
            return
        self._quick_add_rule(chat_id, rule_spec, owner_chat_id=target_cid)

    def _cmd_assign_rule(self, chat_id: str, arg: str) -> None:
        parts = arg.split()
        if len(parts) < 2:
            self._safe_send(chat_id, "Использование: <code>/assignrule CHAT_ID RULE_ID</code>")
            return
        target_cid, rule_id = parts[0].strip(), parts[1].strip()
        if self.db.get_telegram_user(target_cid) is None:
            self._safe_send(chat_id, f"Пользователь <code>{html.escape(target_cid)}</code> не найден.")
            return
        self.db.assign_user_rule(target_cid, rule_id)
        self._safe_send(chat_id, f"✅ Правило <code>{html.escape(rule_id)}</code> назначено пользователю <code>{html.escape(target_cid)}</code>.")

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
        if len(parts) < 2:
            self._safe_send(chat_id, "Использование: <code>/deluserrule CHAT_ID RULE_ID</code>")
            return
        target_cid, rule_id = parts[0].strip(), parts[1].strip()
        if self._remove_user_rule(target_cid, rule_id):
            self._safe_send(chat_id, f"🗑 Правило <code>{html.escape(rule_id)}</code> удалено у пользователя <code>{html.escape(target_cid)}</code>.")
        else:
            self._safe_send(chat_id, "Указанная привязка или личное правило не найдены.")

    def _cmd_add_user(self, chat_id: str, arg: str) -> None:
        parts = arg.split()
        if not parts:
            self._safe_send(chat_id, "Использование: <code>/adduser 123456789 [1|2|3]</code> (по умолч. 2)")
            return
        target_id = parts[0].strip()
        if not target_id.lstrip("-").isdigit():
            self._safe_send(chat_id, "chat_id должен быть числом.")
            return
        raw_role = parts[1] if len(parts) > 1 else "2"
        level = Database.normalize_access_level(raw_role)
        self.db.add_telegram_user(target_id, role=str(level))
        self._safe_send(
            chat_id,
            f"✅ Пользователь <code>{html.escape(target_id)}</code> добавлен (уровень {level}).\n\n"
            "Напомните ему открыть бота и нажать /start.",
        )

    def _cmd_set_role(self, chat_id: str, arg: str) -> None:
        parts = arg.split()
        if len(parts) < 2:
            self._safe_send(chat_id, "Использование: <code>/setrole CHAT_ID 1|2|3</code>")
            return
        target_id, raw_role = parts[0].strip(), parts[1].strip()
        if raw_role not in ("1", "2", "3", "viewer", "editor", "admin"):
            self._safe_send(chat_id, "Уровень должен быть 1, 2 или 3.")
            return
        level = Database.normalize_access_level(raw_role)
        if self.db.set_telegram_user_role(target_id, level):
            self._safe_send(chat_id, f"✅ Для <code>{html.escape(target_id)}</code> установлен уровень {level}.")
        else:
            self._safe_send(chat_id, "Пользователь не найден.")

    def _cmd_del_user(self, chat_id: str, arg: str) -> None:
        target_id = arg.strip()
        if not target_id:
            self._safe_send(chat_id, "Использование: <code>/deluser 123456789</code>")
            return
        if target_id == chat_id:
            self._safe_send(chat_id, "Нельзя удалить самого себя.")
            return
        if self.db.remove_telegram_user(target_id):
            self._safe_send(chat_id, f"🗑 Пользователь <code>{html.escape(target_id)}</code> удалён.")
        else:
            self._safe_send(chat_id, "Пользователь не найден.")

    def _cmd_set_dedup(self, chat_id: str, arg: str) -> None:
        low = arg.strip().lower()
        if low in ("on", "true", "1", "вкл", "да"):
            self.notifier.config = replace(self.notifier.config, dedup_global=True)
            self._safe_send(chat_id, "✅ Глобальная дедупликация включена.")
        elif low in ("off", "false", "0", "выкл", "нет"):
            self.notifier.config = replace(self.notifier.config, dedup_global=False)
            self._safe_send(chat_id, "✅ Глобальная дедупликация выключена.")
        else:
            self._safe_send(chat_id, "Использование: <code>/setdedup on</code> или <code>/setdedup off</code>")

    def _cmd_broadcast(self, chat_id: str, text: str) -> None:
        if not text:
            self._safe_send(chat_id, "Использование: <code>/broadcast Текст сообщения</code>")
            return
        users = self.db.list_telegram_users(enabled_only=True)
        sent = 0
        for u in users:
            try:
                self.notifier.send_text(f"📢 <b>Сообщение администратора:</b>\n\n{html.escape(text)}", chat_id=u["chat_id"])
                sent += 1
            except TelegramError:
                pass
        self._safe_send(chat_id, f"✅ Рассылка отправлена: {sent} из {len(users)}.")

    def _cmd_logs(self, chat_id: str, arg: str) -> None:
        count = 20
        if arg.strip().isdigit():
            count = max(5, min(50, int(arg.strip())))
        log_path = self.rules_path.parent / "logs" / "jcufar.log"
        if not log_path.is_file():
            self._safe_send(chat_id, "Файл лога ещё не создан.")
            return
        try:
            lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-count:]
        except OSError as exc:
            self._safe_send(chat_id, f"Не удалось прочитать лог: {html.escape(str(exc))}")
            return
        safe = redact_secrets("\n".join(lines), (self.notifier.config.bot_token,))
        self._safe_send(chat_id, f"<b>Последние {len(lines)} строк лога:</b>\n\n<pre>{html.escape(safe[-3500:])}</pre>")

    def _cmd_retry(self, chat_id: str) -> None:
        count = self.db.retry_failed_notifications("telegram")
        self._safe_send(chat_id, f"🔄 Возвращено в очередь отправки: <b>{count}</b>.")
        if self._on_flush:
            self._on_flush()

    # ------------------------------------------------------------------
    # Add-rule wizard & quick command
    # ------------------------------------------------------------------
    def _quick_add_rule(self, chat_id: str, arg: str, owner_chat_id: str | None = None) -> None:
        parts = [p.strip() for p in arg.split("|")]
        query = parts[0]
        if not query:
            self._safe_send(chat_id, "Формат: <code>/addrule iPhone 13 | Минск | 900</code>")
            return
        region_in = parts[1] if len(parts) > 1 and parts[1] else None
        max_price = parts[2] if len(parts) > 2 and parts[2] else None

        region_display = None
        if region_in and region_in.lower() not in ("все", "вся беларусь", "all", "-"):
            try:
                _slug, region_display = resolve_region(region_in)
            except ValueError as exc:
                self._safe_send(chat_id, f"Ошибка региона: {html.escape(str(exc))}")
                return

        self._commit_new_rule(chat_id, query, region_display, max_price, owner_chat_id=owner_chat_id)

    def _start_wizard(self, chat_id: str, target_chat_id: str | None = None) -> None:
        self._wizards[chat_id] = {"step": "query", "owner_chat_id": target_chat_id}
        who = f" для пользователя <code>{html.escape(target_chat_id)}</code>" if target_chat_id else ""
        self._safe_send(chat_id, f"Введите поисковый запрос{who} (например: <code>iPhone 13</code> или <code>RTX 3060</code>):")

    def _handle_wizard_text(self, chat_id: str, _user: dict, text: str) -> None:
        state = self._wizards.get(chat_id)
        if not state:
            return
        if state["step"] == "query":
            state["query"] = text
            state["step"] = "region"
            buttons = [
                [{"text": label, "callback_data": f"wiz_reg:{slug}"}]
                for slug, label in _WIZARD_REGIONS
            ]
            self._safe_send(
                chat_id,
                f"Запрос: <b>{html.escape(text)}</b>\n\nВыберите регион:",
                reply_markup={"inline_keyboard": buttons},
            )
        elif state["step"] == "price":
            self._wizards.pop(chat_id, None)
            price = None if text in ("0", "-", "нет") else text
            self._commit_new_rule(
                chat_id,
                state["query"],
                state.get("region"),
                price,
                owner_chat_id=state.get("owner_chat_id"),
            )

    def _handle_wizard_region(self, chat_id: str, slug: str) -> None:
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
        self._safe_send(chat_id, "Введите максимальную цену в BYN (или <code>0</code> без ограничения):")

    def _commit_new_rule(
        self,
        chat_id: str,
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
            "interval_minutes": 10,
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
        if owner_chat_id:
            self.db.assign_user_rule(owner_chat_id, rule_id)
        if self._on_rules_changed:
            self._on_rules_changed()
        url = build_search_url(query, region_display)
        for_who = f" для <code>{html.escape(owner_chat_id)}</code>" if owner_chat_id else ""
        self._safe_send(
            chat_id,
            f"✅ Правило <code>{html.escape(rule_id)}</code>{for_who} добавлено!\n\n"
            f"Регион: {html.escape(region_display or 'вся Беларусь')}\n"
            f"URL: {html.escape(url)}",
        )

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
            log.warning("Не удалось ответить пользователю %s: %s", chat_id, exc)
