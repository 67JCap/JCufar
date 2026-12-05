"""Interactive Telegram bot controller for JCufar.

Handles incoming commands and inline keyboard callbacks via getUpdates,
enforces per-user authorization (admin vs subscriber), and lets users manage
rules, subscriptions, and notifications directly inside Telegram.
"""
from __future__ import annotations

import html
import logging
import re
from pathlib import Path
from typing import Any, Callable

import yaml

from core.database import Database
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
                    "Доступ ограничен.\n"
                    f"Ваш <code>chat_id</code>: <code>{html.escape(chat_id)}</code>\n"
                    f"Попросите администратора добавить вас командой:\n"
                    f"<code>/adduser {html.escape(chat_id)}</code>",
                    chat_id=chat_id,
                )
            except TelegramError:
                pass
            return None
        return user

    @staticmethod
    def _is_admin(user: dict) -> bool:
        return user.get("role") == "admin"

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

        log.info("Telegram сообщение от %s: %s", chat_id, text[:60])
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

        if cmd in ("/start", "/menu", "/help"):
            self._send_main_menu(chat_id, user)
        elif cmd == "/status":
            self._send_status(chat_id)
        elif cmd == "/rules":
            self._send_rules(chat_id, user)
        elif cmd == "/mute":
            self.db.set_telegram_user_enabled(chat_id, False)
            self._safe_send(chat_id, "🔕 Ваши уведомления приостановлены. Включить снова: /unmute")
        elif cmd == "/unmute":
            self.db.set_telegram_user_enabled(chat_id, True)
            self._safe_send(chat_id, "🔔 Ваши уведомления включены!")
        elif cmd == "/addrule":
            if not self._is_admin(user):
                self._safe_send(chat_id, "⛔ Команда доступна только администратору.")
                return
            if arg:
                self._quick_add_rule(chat_id, arg)
            else:
                self._start_wizard(chat_id)
        elif cmd == "/toggle":
            if not self._is_admin(user):
                self._safe_send(chat_id, "⛔ Команда доступна только администратору.")
                return
            self._toggle_rule(chat_id, arg)
        elif cmd == "/delrule":
            if not self._is_admin(user):
                self._safe_send(chat_id, "⛔ Команда доступна только администратору.")
                return
            self._delete_rule(chat_id, arg)
        elif cmd == "/users":
            if not self._is_admin(user):
                self._safe_send(chat_id, "⛔ Команда доступна только администратору.")
                return
            self._send_users(chat_id)
        elif cmd == "/adduser":
            if not self._is_admin(user):
                self._safe_send(chat_id, "⛔ Команда доступна только администратору.")
                return
            self._cmd_add_user(chat_id, arg)
        elif cmd == "/deluser":
            if not self._is_admin(user):
                self._safe_send(chat_id, "⛔ Команда доступна только администратору.")
                return
            self._cmd_del_user(chat_id, arg)
        elif cmd == "/retry":
            if not self._is_admin(user):
                self._safe_send(chat_id, "⛔ Команда доступна только администратору.")
                return
            self._cmd_retry(chat_id)
        elif cmd == "/stop":
            if not self._is_admin(user):
                self._safe_send(chat_id, "⛔ Команда доступна только администратору.")
                return
            self._safe_send(chat_id, "🛑 Запрос на остановку JCufar отправлен.")
            if self._on_stop:
                self._on_stop()
        else:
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
            self._safe_send(chat_id, "🔔 Уведомления включены." if new_state else "🔕 Уведомления приостановлены.")
        elif data.startswith("toggle_rule:"):
            if not self._is_admin(user):
                self._safe_send(chat_id, "⛔ Только для администратора.")
                return
            rule_id = data.split(":", 1)[1]
            self._toggle_rule(chat_id, rule_id)
        elif data == "wizard_start":
            if not self._is_admin(user):
                self._safe_send(chat_id, "⛔ Только для администратора.")
                return
            self._start_wizard(chat_id)
        elif data.startswith("wiz_reg:"):
            if not self._is_admin(user):
                return
            slug = data.split(":", 1)[1]
            self._handle_wizard_region(chat_id, slug)
        elif data == "users":
            if not self._is_admin(user):
                return
            self._send_users(chat_id, edit_message_id=msg_id)
        elif data == "retry":
            if not self._is_admin(user):
                return
            self._cmd_retry(chat_id)
        elif data == "stop":
            if not self._is_admin(user):
                return
            self._safe_send(chat_id, "🛑 Останавливаю JCufar...")
            if self._on_stop:
                self._on_stop()

    # ------------------------------------------------------------------
    # Views & Actions
    # ------------------------------------------------------------------
    def _send_main_menu(self, chat_id: str, user: dict, edit_message_id: int | None = None) -> None:
        fresh = self.db.get_telegram_user(chat_id) or user
        sub_label = "🔕  Отключить мои уведомления" if fresh.get("enabled") else "🔔  Включить мои уведомления"
        keyboard: list[list[dict[str, str]]] = [
            [
                {"text": "📋  Правила", "callback_data": "rules"},
                {"text": "📊  Статус", "callback_data": "status"},
            ],
            [{"text": sub_label, "callback_data": "toggle_me"}],
        ]
        if self._is_admin(fresh):
            keyboard.append([
                {"text": "➕  Добавить правило", "callback_data": "wizard_start"},
                {"text": "👥  Пользователи", "callback_data": "users"},
            ])
            keyboard.append([
                {"text": "🔄  Повтор ошибок", "callback_data": "retry"},
                {"text": "🛑  Стоп", "callback_data": "stop"},
            ])
        text = (
            "<b>JCufar — Панель управления</b>\n\n"
            f"Статус: {'🔔 уведомления активны' if fresh.get('enabled') else '🔕 на паузе'}\n"
            f"Роль: {'Администратор' if self._is_admin(fresh) else 'Подписчик'}\n\n"
            "Команды:\n"
            "/rules  •  /status  •  /mute  •  /unmute"
        )
        if self._is_admin(fresh):
            text += "\n/addrule  •  /users  •  /adduser  •  /deluser  •  /retry  •  /stop"
        self._safe_send(chat_id, text, reply_markup={"inline_keyboard": keyboard}, edit_message_id=edit_message_id)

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
        blocks = ["<b>Правила мониторинга:</b>"]
        buttons: list[list[dict[str, str]]] = []
        for entry in entries:
            rid = str(entry.get("id") or "?")
            name = html.escape(str(entry.get("name") or rid))
            enabled = bool(entry.get("enabled", True))
            icon = "✅" if enabled else "⏸"
            reg = entry.get("regions") or entry.get("region") or "вся Беларусь"
            price = f"\n   Цена: до {entry['max_price_byn']} BYN" if entry.get("max_price_byn") else ""
            blocks.append(
                f"{icon}  <b>{name}</b>  (<code>{html.escape(rid)}</code>)\n"
                f"   Регион: {html.escape(str(reg))}{price}"
            )
            if self._is_admin(user):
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

    def _send_users(self, chat_id: str, edit_message_id: int | None = None) -> None:
        users = self.db.list_telegram_users()
        blocks = ["<b>Пользователи Telegram:</b>"]
        user_lines = []
        for u in users:
            icon = "🔔" if u["enabled"] else "🔕"
            role = "админ" if u["role"] == "admin" else "подписчик"
            user_lines.append(f"{icon}  <code>{html.escape(u['chat_id'])}</code>  ({role})")
        blocks.append("\n".join(user_lines) if user_lines else "Список пуст.")
        blocks.append(
            "Управление:\n"
            "• Добавить: <code>/adduser CHAT_ID</code>\n"
            "• Удалить: <code>/deluser CHAT_ID</code>"
        )
        buttons = [[{"text": "⬅️  Назад в меню", "callback_data": "menu"}]]
        self._safe_send(chat_id, "\n\n".join(blocks), reply_markup={"inline_keyboard": buttons}, edit_message_id=edit_message_id)

    def _cmd_add_user(self, chat_id: str, arg: str) -> None:
        parts = arg.split()
        if not parts:
            self._safe_send(chat_id, "Использование: <code>/adduser 123456789 [admin]</code>")
            return
        target_id = parts[0].strip()
        if not target_id.lstrip("-").isdigit():
            self._safe_send(chat_id, "chat_id должен быть числом.")
            return
        role = "admin" if len(parts) > 1 and parts[1].lower() == "admin" else "user"
        self.db.add_telegram_user(target_id, role=role)
        self._safe_send(
            chat_id,
            f"✅ Пользователь <code>{html.escape(target_id)}</code> добавлен ({role}).\n"
            "Напомните ему открыть бота и нажать /start.",
        )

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

    def _cmd_retry(self, chat_id: str) -> None:
        count = self.db.retry_failed_notifications("telegram")
        self._safe_send(chat_id, f"🔄 Возвращено в очередь отправки: <b>{count}</b>.")
        if self._on_flush:
            self._on_flush()

    # ------------------------------------------------------------------
    # Add-rule wizard & quick command
    # ------------------------------------------------------------------
    def _quick_add_rule(self, chat_id: str, arg: str) -> None:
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

        self._commit_new_rule(chat_id, query, region_display, max_price)

    def _start_wizard(self, chat_id: str) -> None:
        self._wizards[chat_id] = {"step": "query"}
        self._safe_send(chat_id, "Введите поисковый запрос (например: <code>iPhone 13</code> или <code>RTX 3060</code>):")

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
                f"Запрос: <b>{html.escape(text)}</b>\nВыберите регион:",
                reply_markup={"inline_keyboard": buttons},
            )
        elif state["step"] == "price":
            self._wizards.pop(chat_id, None)
            price = None if text in ("0", "-", "нет") else text
            self._commit_new_rule(chat_id, state["query"], state.get("region"), price)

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
        url = build_search_url(query, region_display)
        self._safe_send(
            chat_id,
            f"✅ Правило <code>{html.escape(rule_id)}</code> добавлено!\n"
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
