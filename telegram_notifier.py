#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Telegram Notification Manager for NKON Monitor
"""

import html
import logging
import time
import hashlib
import requests
from datetime import datetime
from typing import List, Dict, Optional, Set, Tuple

import settings
from utils import extract_grade, shorten_name, mask_sensitive

logger = logging.getLogger(__name__)

class TelegramNotifier:
    LINE_PREFIX = "└──▷"

    def __init__(self, config: Dict, session: requests.Session = None):
        self.config = config
        self.session = session or requests.Session()

    def is_quiet_hours(self) -> bool:
        """Перевіряє, чи активний зараз тихий час (за замовчуванням 21:00 - 08:00)"""
        now = datetime.now()
        start = self.config.get('quiet_hours_start', settings.QUIET_HOURS_START)
        end = self.config.get('quiet_hours_end', settings.QUIET_HOURS_END)
        
        if start > end: # Перехід через північ (напр. 21 - 8)
            return now.hour >= start or now.hour < end
        else: # В межах однієї доби
            return start <= now.hour < end

    def _format_warning_display(self, item: Dict) -> str:
        """Формує компактну позначку про виявлені недоліки/застереження товару."""
        warning = item.get('condition_warning')
        if not warning:
            return ""
        if isinstance(warning, str):
            safe = warning.replace('*', '').replace('_', ' ').replace('`', '').replace('[', '(').replace(']', ')').strip()
            if safe and safe.lower() not in ('є недоліки', 'warning', 'defect', 'підтвердження', 'confirmation') and len(safe) <= 25:
                return f" ⚠️Є недоліки: {html.escape(safe.lower())}"
        return " ⚠️Є недоліки"

    def _format_stock_display(self, item: Dict, show_diffs: bool = True, msg_key: str = None, stock_cumulative_diffs: Dict = None) -> str:
        """Формує рядок залишку (жирними лише цифри кількості, HTML)."""
        if item.get('real_stock') is None:
            return ""
            
        current = item['real_stock']
        
        if not show_diffs or not msg_key or not stock_cumulative_diffs:
            return f"<b>{current}</b> шт"
        
        key = f"{item['link']}_{item.get('capacity', '0')}"
        rec_diffs = stock_cumulative_diffs.get(msg_key, {})
        diffs = rec_diffs.get(key, {"decrease": 0, "increase": 0})
        
        dec = diffs["decrease"]
        inc = diffs["increase"]
        
        if dec != 0 or inc != 0:
            diff_str = ""
            if dec != 0: diff_str += str(dec)
            if inc != 0: diff_str += f"+{inc}"
            return f"<b>{current}</b>({diff_str}) шт"
            
        return f"<b>{current}</b> шт"

    def format_telegram_message(self, changes: Dict, include_unchanged: bool = True, is_update: bool = False, 
                               show_stock_diffs: bool = False, unchanged_header: str = "Без змін", 
                               msg_key: str = None, header_link: str = None, footer_links: list = None,
                               stock_cumulative_diffs: Dict = None) -> Optional[str]:
        """
        Форматування повідомлення для Telegram (HTML).
        """
        if header_link:
            esc_header_url = html.escape(header_link, quote=True)
            msg = f'<a href="{esc_header_url}">🔋 NKON LiFePO4 Monitor</a>\n\n'
        else:
            msg = '🔋 <b>NKON LiFePO4 Monitor</b>\n\n'
        
        has_changes = False
        threshold = self.config.get('price_alert_threshold', 5)
        
        def get_grade_display(grade_str: str) -> str:
            if grade_str == "?":
                return ""
            emoji = "🅰️" if "Grade A" in grade_str else "🅱️" if "Grade B" in grade_str else "❓"
            if "-" in grade_str:
                emoji += "➖"
            return f"{emoji} {html.escape(grade_str)} | "

        def get_graph_link(item: Dict) -> str:
            if settings.VISUALIZATION_BASE_URL:
                p_key = f"{item['link']}_{item.get('capacity', '0')}"
                graph_id = hashlib.md5(p_key.encode()).hexdigest()[:8]
                graph_url = f"{settings.VISUALIZATION_BASE_URL.rstrip('/')}/graph_{graph_id}.html"
                esc_graph_url = html.escape(graph_url, quote=True)
                return f' <a href="{esc_graph_url}">📈Stat</a>'
            return ""

        def format_line(item, prefix_emoji="", show_status=False):
            grade = extract_grade(item['name'])
            short_name = html.escape(shorten_name(item['name']))
            price = html.escape(str(item.get('price', 'N/A')))
            grade_msg = get_grade_display(grade)
            esc_url = html.escape(item['link'], quote=True)
            
            stock_msg = self._format_stock_display(item, show_diffs=show_stock_diffs, msg_key=msg_key, stock_cumulative_diffs=stock_cumulative_diffs)
            
            status_ico = ""
            delivery_msg = ""
            
            stock_suffix = f": {stock_msg}" if stock_msg else ""
            if item.get('stock_status') == 'preorder':
                status_ico = f' <a href="{esc_url}">📦Pre</a>'
                if item.get('delivery_date'):
                    esc_date = html.escape(str(item['delivery_date']))
                    delivery_msg = f'\n  <a href="{esc_url}">{self.LINE_PREFIX} {esc_date}{stock_suffix}</a>'
                elif stock_msg:
                    status_ico = f' <a href="{esc_url}">📦Pre: {stock_msg}</a>'
            elif item.get('stock_status') == 'in_stock':
                status_ico = f' <a href="{esc_url}">✅In</a>'
                delivery_msg = f'\n  <a href="{esc_url}">{self.LINE_PREFIX} В\u00a0наявності{stock_suffix}</a>'
            elif item.get('stock_status') == 'out_of_stock':
                status_ico = f' ❌Out{stock_suffix}'
                
            link_text = f'<a href="{esc_url}">{html.escape(str(item["capacity"]))}Ah</a>'
            warning_msg = self._format_warning_display(item)
            graph_icon = get_graph_link(item)
            return f"{prefix_emoji} {link_text} {grade_msg}{short_name} | {price}{status_ico}{delivery_msg}{warning_msg}{graph_icon}"

        if changes.get('new'):
            has_changes = True
            msg += f"✨ <b>Нові товари ({len(changes['new'])}):</b>\n"
            for item in changes['new']:
                msg += format_line(item, "•") + "\n"
            msg += "\n"
        
        if changes.get('price_changes'):
            has_changes = True
            msg += f"💰 <b>Зміни цін ({len(changes['price_changes'])}):</b>\n"
            for item in changes['price_changes']:
                old_price = html.escape(str(item.get('old_price', 'N/A')))
                new_price = html.escape(str(item.get('new_price', 'N/A')))
                change_str = f"{old_price} → {new_price}"
                old_val = item.get('old_price_value')
                new_val = item.get('new_price_value')
                
                if old_val and new_val:
                    try:
                        change_percent = ((new_val - old_val) / old_val) * 100
                        if abs(change_percent) >= threshold:
                            emoji = "🔴" if change_percent > 0 else "🟢"
                            sign = "+" if change_percent > 0 else ""
                            change_str += f" ({emoji}{sign}{change_percent:.1f}%)"
                    except ZeroDivisionError:
                        pass
                
                grade = extract_grade(item['name'])
                grade_msg = get_grade_display(grade)
                short_name = html.escape(shorten_name(item['name']))
                esc_url = html.escape(item['link'], quote=True)
                link_text = f'<a href="{esc_url}">{html.escape(str(item["capacity"]))}Ah</a>'
                graph_icon = get_graph_link(item)
                msg += f"• {link_text} {grade_msg}{short_name} | {change_str}{graph_icon}\n"
            msg += "\n"
        
        if changes.get('status_changes'):
            has_changes = True
            msg += f"📦 <b>Зміни статусу({len(changes['status_changes'])}):</b>\n"
            for item in changes['status_changes']:
                new_status = item.get('new_status')
                old_status = item.get('old_status')
                price = html.escape(str(item.get('price', 'N/A')))
                status_map = {'preorder': 'Pre', 'in_stock': 'In', 'out_of_stock': 'Out'}
                status_emoji = "✅" if new_status == 'in_stock' else "📦"
                old_str = status_map.get(old_status, 'Out')
                new_str = status_map.get(new_status, 'Out')
                
                status_info = f" | {old_str} → {new_str}" if old_status != new_status else ""
                
                date_msg = ""
                old_date = item.get('old_date')
                new_date = item.get('new_date')
                if new_date:
                    esc_new_date = html.escape(str(new_date))
                    if old_date and old_date != new_date:
                        esc_old_date = html.escape(str(old_date))
                        date_msg = f"\n  {self.LINE_PREFIX} {esc_old_date} → {esc_new_date}"
                    else:
                        date_msg = f"\n  {self.LINE_PREFIX} {esc_new_date}"
                
                grade_raw = extract_grade(item['name'])
                grade_msg = get_grade_display(grade_raw)
                short_name = html.escape(shorten_name(item['name']))
                esc_url = html.escape(item['link'], quote=True)
                link_text = f'<a href="{esc_url}">{html.escape(str(item["capacity"]))}Ah</a>'
                graph_icon = get_graph_link(item)
                msg += f"• {status_emoji} {link_text} {grade_msg}{short_name}{status_info}{date_msg} | {price}{graph_icon}\n"
            msg += "\n"
        
        if changes.get('removed'):
            has_changes = True
            msg += f"❌ <b>Видалені ({len(changes['removed'])}):</b>\n"
            for item in changes['removed']:
                esc_url = html.escape(item['link'], quote=True)
                link_text = f'<a href="{esc_url}">{html.escape(str(item["capacity"]))}Ah</a>'
                short_name = html.escape(shorten_name(item['name']))
                graph_icon = get_graph_link(item)
                msg += f"• {link_text} {short_name}{graph_icon}\n"
            msg += "\n"
            
        if not has_changes and not include_unchanged:
            return None
        
        changed_links = set()
        for item in changes.get('new', []): changed_links.add(item['link'])
        for item in changes.get('price_changes', []): changed_links.add(item['link'])
        for item in changes.get('status_changes', []): changed_links.add(item['link'])
        
        if include_unchanged:
            current = changes.get('current', [])
            unchanged = [p for p in current if p['link'] not in changed_links]
            if unchanged:
                esc_header = html.escape(str(unchanged_header))
                msg += f"📋 <b>{esc_header} ({len(unchanged)}):</b>\n"
                for item in unchanged:
                    msg += format_line(item, "•") + "\n"
        
        msg = msg.strip()
        status_emoji = "🆕" if not is_update else "🔄"
        msg += f"\n\n{status_emoji} {datetime.now().strftime('%d.%m.%Y %H:%M:%S')}"
        
        if footer_links:
            links_list = [
                f'<a href="{html.escape(link["url"], quote=True)}">{html.escape(link.get("name", "Чат"))}</a>'
                for link in footer_links if link.get('url')
            ]
            if links_list:
                msg += f"\n\n💬 Обговорення: " + " | ".join(links_list)
        return msg

    def format_announcement_message(self, text: str, header_link: str = None, footer_links: list = None,
                                    title: str = "Оновлення") -> str:
        """Форматування ручного оголошення для Telegram (безпечний HTML з екрануванням тексту)."""
        if header_link:
            escaped_header_url = html.escape(header_link, quote=True)
            msg = f'<a href="{escaped_header_url}">🔋 NKON LiFePO4 Monitor</a>\n\n'
        else:
            msg = "🔋 <b>NKON LiFePO4 Monitor</b>\n\n"

        escaped_title = html.escape(title)
        escaped_text = html.escape(text.strip())
        msg += f"📢 <b>{escaped_title}:</b>\n{escaped_text}\n\n🆕 {datetime.now().strftime('%d.%m.%Y %H:%M:%S')}"

        if footer_links:
            links_list = [
                f'<a href="{html.escape(link["url"], quote=True)}">{html.escape(link.get("name", "Чат"))}</a>'
                for link in footer_links if link.get('url')
            ]
            if links_list:
                msg += "\n\n💬 Обговорення: " + " | ".join(links_list)
        return msg

    def send_telegram_message(self, text: str, chat_ids: Set[str] = None, thread_id: int = None, 
                              dry_run: bool = False, disable_notification: bool = False,
                              parse_mode: Optional[str] = "HTML",
                              ignore_quiet_hours: bool = False) -> Dict[str, int]:
        """Відправлення повідомлення в Telegram групі отримувачів"""
        sent_messages = {}
        bot_token = self.config.get('telegram_bot_token')
        if not bot_token or not chat_ids: 
            if not bot_token: logger.error("Telegram bot token не налаштований")
            return sent_messages

        is_silent = disable_notification or (False if ignore_quiet_hours else self.is_quiet_hours())

        if dry_run:
            logger.info(f"[DRY RUN] Telegram повідомлення для {[mask_sensitive(c) for c in chat_ids]} (silent={is_silent}):\n{text}")
            return sent_messages

        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        
        for chat_id in chat_ids:
            masked_chat = mask_sensitive(chat_id)
            target_chat = chat_id
            if isinstance(chat_id, str):
                if (chat_id.startswith('-') and chat_id[1:].isdigit()) or chat_id.isdigit():
                    target_chat = int(chat_id)
            
            payload = {
                "chat_id": target_chat,
                "text": text,
                "disable_web_page_preview": True,
                "disable_notification": is_silent
            }
            if parse_mode:
                payload["parse_mode"] = parse_mode
            if thread_id:
                payload["message_thread_id"] = thread_id
                
            try:
                response = self.session.post(url, json=payload, timeout=15)
                result = response.json()
                if result.get("ok"):
                    msg_id = result["result"]["message_id"]
                    sent_messages[chat_id] = msg_id
                    logger.info(f"✅ Повідомлення відправлено до чату {masked_chat}")
                else:
                    desc = result.get('description') or ''
                    if parse_mode and "can't parse entities" in desc.lower():
                        logger.warning(f"⚠️ Помилка парсингу розмітки для {masked_chat} ({desc}) — повтор без parse_mode")
                        plain_payload = dict(payload)
                        plain_payload.pop("parse_mode", None)
                        retry_resp = self.session.post(url, json=plain_payload, timeout=15)
                        retry_res = retry_resp.json()
                        if retry_res.get("ok"):
                            sent_messages[chat_id] = retry_res["result"]["message_id"]
                            logger.info(f"✅ Повідомлення відправлено (plain text) до чату {masked_chat}")
                        else:
                            logger.error(f"❌ Помилка Telegram (plain text retry) для {masked_chat}: {retry_res.get('description')}")
                    else:
                        logger.error(f"❌ Помилка Telegram для {masked_chat}: {desc}")
            except Exception as e:
                logger.error(f"❌ Помилка при відправці до чату {masked_chat}: {e}")
        
        return sent_messages

    def edit_telegram_message(self, chat_id: str, message_id: int, text: str,
                              parse_mode: Optional[str] = "HTML") -> bool:
        """Редагування повідомлення в Telegram"""
        bot_token = self.config.get('telegram_bot_token')
        if not bot_token: return False
        
        target_chat = chat_id
        if isinstance(chat_id, str):
            if (chat_id.startswith('-') and chat_id[1:].isdigit()) or chat_id.isdigit():
                target_chat = int(chat_id)
        
        url = f"https://api.telegram.org/bot{bot_token}/editMessageText"
        payload = {
            "chat_id": target_chat,
            "message_id": message_id,
            "text": text,
            "disable_web_page_preview": True
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        try:
            response = self.session.post(url, json=payload, timeout=15)
            result = response.json()
            return result.get("ok", False)
        except Exception as e:
            logger.error(f"❌ Помилка при редагуванні в Telegram: {e}")
        return False

    def delete_telegram_message(self, chat_id: str, message_id: int) -> bool:
        """Видалення повідомлення в Telegram"""
        bot_token = self.config.get('telegram_bot_token')
        if not bot_token:
            return False

        masked_chat = mask_sensitive(str(chat_id))
        target_chat = chat_id
        if isinstance(chat_id, str):
            if (chat_id.startswith('-') and chat_id[1:].isdigit()) or chat_id.isdigit():
                target_chat = int(chat_id)

        url = f"https://api.telegram.org/bot{bot_token}/deleteMessage"
        payload = {
            "chat_id": target_chat,
            "message_id": int(message_id),
        }
        try:
            response = self.session.post(url, json=payload, timeout=15)
            result = response.json()
            if result.get("ok"):
                logger.info(f"🗑️ Видалено старе повідомлення {message_id} у чаті {masked_chat}")
                return True
            logger.warning(
                f"⚠️ Не вдалося видалити повідомлення {message_id} у чаті {masked_chat}: "
                f"{result.get('description')}"
            )
            return False
        except Exception as e:
            logger.warning(f"⚠️ Помилка при видаленні повідомлення {message_id} у чаті {masked_chat}: {e}")
            return False

    def get_latest_message_ids(self, last_update_id: Optional[int] = None, max_pages: int = 10) -> Tuple[Dict[str, int], Optional[int]]:
        """
        Неблокуюче отримання останніх message_id по чатах/топіках через getUpdates з пагінацією.
        При будь-якій помилці (напр. 409 webhook conflict або мережева помилка) на першій сторінці
        логує warning і повертає ({}, last_update_id); на наступних — повертає вже зібрані дані.
        """
        bot_token = self.config.get('telegram_bot_token')
        if not bot_token:
            return {}, last_update_id

        url = f"https://api.telegram.org/bot{bot_token}/getUpdates"
        current_offset: Optional[int] = int(last_update_id) + 1 if last_update_id is not None else None
        latest_ids: Dict[str, int] = {}
        max_update_id: Optional[int] = int(last_update_id) if last_update_id is not None else None
        pages_limit = max(1, int(max_pages))

        for page_idx in range(pages_limit):
            payload: Dict = {
                "timeout": 0,
                "limit": 100,
                "allowed_updates": ["channel_post", "message"],
            }
            if current_offset is not None:
                payload["offset"] = current_offset

            try:
                response = self.session.post(url, json=payload, timeout=15)
                result = response.json()
                if not result.get("ok"):
                    logger.warning(
                        f"⚠️ getUpdates повернув помилку: {result.get('description')} "
                        f"(code={result.get('error_code')})"
                    )
                    if page_idx == 0:
                        return {}, last_update_id
                    break

                updates = result.get("result") or []
                prev_max_update_id = max_update_id

                for upd in updates:
                    upd_id = upd.get("update_id")
                    if upd_id is not None:
                        upd_id_int = int(upd_id)
                        max_update_id = upd_id_int if max_update_id is None else max(max_update_id, upd_id_int)

                    msg = upd.get("channel_post") or upd.get("message")
                    if not isinstance(msg, dict):
                        continue
                    chat = msg.get("chat") or {}
                    chat_id = chat.get("id")
                    msg_id = msg.get("message_id")
                    if chat_id is None or msg_id is None:
                        continue

                    thread_id = msg.get("message_thread_id")
                    msg_key = f"{chat_id}_{thread_id}" if thread_id else str(chat_id)
                    msg_id_int = int(msg_id)
                    if msg_id_int > latest_ids.get(msg_key, 0):
                        latest_ids[msg_key] = msg_id_int

                if len(updates) < 100 or max_update_id is None or max_update_id == prev_max_update_id:
                    break
                current_offset = max_update_id + 1
            except Exception as e:
                logger.warning(f"⚠️ Помилка при виклику getUpdates: {e}")
                if page_idx == 0:
                    return {}, last_update_id
                break

        if latest_ids:
            logger.info(f"🔎 getUpdates: знайдено новіші повідомлення для {len(latest_ids)} чатів/топіків")

        return latest_ids, max_update_id

    def _should_notify(self, recipient_config: Dict, has_changes: bool, last_notification_time: Optional[float]) -> tuple:
        """
        Перевірка, чи потрібно відправляти повідомлення згідно з логікою Heartbeat/Quiet mode
        Повертає: (should_notify: bool, reason: str)
        """
        if has_changes:
            return True, "changes"
            
        quiet_mode = recipient_config.get('quiet_mode', False)
        if not quiet_mode:
            return True, "no_quiet"
            
        # Якщо Quiet mode включений, перевіряємо кулдаун для Heartbeat
        default_hb = getattr(settings, 'DEFAULT_HEARTBEAT_INTERVAL', 24)
        heartbeat_hours = recipient_config.get('heartbeat_interval_hours', default_hb)
        
        if last_notification_time is None:
            return True, "first_run"
            
        # Якщо last_notification_time це datetime
        if isinstance(last_notification_time, datetime):
            last_ts = last_notification_time.timestamp()
        else:
            last_ts = float(last_notification_time) if last_notification_time else 0
            
        elapsed_hours = (time.time() - last_ts) / 3600
        if elapsed_hours >= heartbeat_hours:
            return True, "heartbeat"
            
        return False, "cooldown"

