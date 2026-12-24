#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
NKON LiFePO4 Battery Monitor
Моніторинг батарей LiFePO4 ємністю >=200Ah на nkon.nl з відправкою сповіщень в Telegram
"""

import html as html_lib
import json
import logging
import os
import re
import sys
import time
import random
import requests
import argparse
import shutil
import copy
from logging.handlers import RotatingFileHandler
from typing import List, Dict, Optional, Set, Tuple
from datetime import datetime
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup

import settings
from db_manager import HistoryDB
from fetcher import CurlCffiRoute, FetchError, build_fetcher
from proxy_manager import ProxyConfigError, check_proxy, load_proxy_file, resolve_run_proxy
from utils import clean_price, extract_capacity, shorten_name, mask_sensitive, extract_grade
from telegram_notifier import TelegramNotifier
try:
    from visualize_history import HistoryVisualizer
except ImportError:
    HistoryVisualizer = None
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import StaleElementReferenceException, TimeoutException

# Налаштування логування
handler = RotatingFileHandler(
    'nkon_monitor.log',
    maxBytes=10*1024*1024,  # 10MB
    backupCount=5,
    encoding='utf-8'
)
_initial_handlers = [handler]
if getattr(settings, 'LOG_TO_STDOUT', True):
    _initial_handlers.append(logging.StreamHandler())
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=_initial_handlers,
    force=True
)
logger = logging.getLogger(__name__)


def disable_stdout_logging() -> None:
    """Видаляє StreamHandler (stdout/stderr) із root-логера, залишаючи FileHandler."""
    root_logger = logging.getLogger()
    for h in list(root_logger.handlers):
        if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler):
            root_logger.removeHandler(h)


class NkonMonitor:
    """Клас для моніторингу батарей LiFePO4 на сайті NKON"""
    
    def __init__(self):
        """Ініціалізація монітора"""
        # Convert settings to dict for compatibility
        self.config = {
            'url': settings.NKON_URL,
            'telegram_bot_token': settings.TELEGRAM_BOT_TOKEN,
            'min_capacity_ah': settings.MIN_CAPACITY_AH,
            'price_alert_threshold': settings.PRICE_ALERT_THRESHOLD,
            'fetch_delivery_dates': settings.FETCH_DELIVERY_DATES,
            'fetch_real_stock': settings.FETCH_REAL_STOCK,
            'restock_threshold': settings.RESTOCK_THRESHOLD,
            'detail_fetch_delay': settings.DETAIL_FETCH_DELAY,
            'heartbeat_times': settings.HEARTBEAT_TIMES,
            'quiet_hours_start': settings.QUIET_HOURS_START,
            'quiet_hours_end': settings.QUIET_HOURS_END
        }
        
        self.state_file = 'state.json'
        self.previous_state = {}
        self.quietly_removed = {} # Додаємо сховище для тихо видалених
        self.last_messages = {}
        self.stock_cumulative_diffs = {}
        self.last_notification_time = datetime.min
        
        # Завантаження стану
        loaded_state = self._load_state()
        
        # Обробка версій State
        if (loaded_state.get('version') or 0) >= 2:
            self.previous_state = loaded_state.get('products', {})
            self.quietly_removed = loaded_state.get('quietly_removed', {})
            self.last_messages = loaded_state.get('last_messages', {})
            self.stock_cumulative_diffs = loaded_state.get('stock_cumulative_diffs', {})
            nt_str = loaded_state.get('last_notification_time')
            self.last_notification_time = datetime.fromisoformat(nt_str) if nt_str else datetime.min
        else:
            # Legacy state
            self.previous_state = loaded_state
            self.quietly_removed = {}
            
        self.session = requests.Session()
        
        # Налаштування legacy-проксі для requests (Telegram лишаємо напряму, якщо є файл ротації проксі)
        proxy_list_file = getattr(settings, 'PROXY_LIST_FILE', 'proxies.txt')
        has_proxy_list = bool(proxy_list_file and os.path.exists(proxy_list_file))
        if settings.PROXY_HOST and settings.PROXY_PORT and not has_proxy_list:
            proxy_url = f"http://{settings.PROXY_HOST}:{settings.PROXY_PORT}"
            if settings.PROXY_USER and settings.PROXY_PASS:
                proxy_url = f"http://{settings.PROXY_USER}:{settings.PROXY_PASS}@{settings.PROXY_HOST}:{settings.PROXY_PORT}"
            
            self.session.proxies = {
                "http": proxy_url,
                "https": proxy_url
            }
            logger.info(f"🌐 Проксі для requests налаштовано: {settings.PROXY_HOST}:{settings.PROXY_PORT}")

        self.telegram = TelegramNotifier(self.config, self.session)
        self.last_raw_item_count = 0
        self.last_catalog_has_empty_notice = False
        self.last_fetch_via = None
        self._active_proxy: Optional[str] = None
        self._active_proxy_display: Optional[str] = None
        self._driver = None
        self._driver_error = None
        self.fetcher = None
        

            
    def _save_history_to_db(self, products: List[Dict]):
        """Збереження інформації в історичну базу даних"""
        try:
            logger.info("Запис інформації до бази даних історії...")
            db = HistoryDB()
            try:
                db.sync_products(products)
                db.record_changes_bulk(products)
                logger.info("✅ Історія успішно збережена в БД.")
            finally:
                db.close()
        except Exception as e:
            logger.error(f"❌ Помилка при збереженні історії в БД: {e}", exc_info=True)

    @staticmethod
    def _runtime_path(filename: str, ensure_dir: bool = False) -> str:
        """Повертає шлях до ефемерного runtime-файлу всередині settings.RUNTIME_DIR."""
        runtime_dir = getattr(settings, 'RUNTIME_DIR', '.') or '.'
        if ensure_dir:
            os.makedirs(runtime_dir, exist_ok=True)
        return os.path.join(runtime_dir, filename)

    @staticmethod
    def _normalize_state_for_compare(state_dict: Dict) -> Dict:
        """Повертає копію State v2 без product['timestamp'] для порівняння на зміни."""
        if not isinstance(state_dict, dict):
            return state_dict
        normalized = copy.deepcopy(state_dict)
        products = normalized.get('products')
        if isinstance(products, dict):
            for prod in products.values():
                if isinstance(prod, dict):
                    prod.pop('timestamp', None)
        return normalized

    def _load_state(self) -> Dict:
        """Завантаження попереднього стану (для відстеження змін)"""
        if os.path.exists(self.state_file):
            try:
                with open(self.state_file, 'r', encoding='utf-8') as f:
                    return json.load(f)
            except Exception as e:
                logger.warning(f"Не вдалося завантажити state: {e}")
        return {}
    
    def _save_state(self, items: Dict):
        """Збереження поточного стану з бекапом попереднього (пропускає запис, якщо стан не змінився)."""
        try:
            if os.path.exists(self.state_file):
                try:
                    with open(self.state_file, 'r', encoding='utf-8') as f:
                        existing_state = json.load(f)
                    if self._normalize_state_for_compare(existing_state) == self._normalize_state_for_compare(items):
                        logger.info("💾 State без змін — запис на диск пропущено")
                        return
                except Exception:
                    pass

                # Ротація: зберігаємо попередній файл як .previous.json
                backup_file = self.state_file.replace('.json', '.previous.json')
                shutil.copy2(self.state_file, backup_file)
                # logger.debug(f"Створено бекап стейту: {backup_file}")
                
            with open(self.state_file, 'w', encoding='utf-8') as f:
                json.dump(items, f, ensure_ascii=False, indent=2)
            
            # Логуємо кількість товарів, якщо це State v2 об'єкт
            product_count = len(items.get('products', {})) if isinstance(items, dict) and 'products' in items else len(items)
            logger.info(f"💾 State збережено до {self.state_file}: {product_count} товарів")
        except Exception as e:
            logger.error(f"Помилка збереження state: {e}")

    def _update_stock_counters(self, current_products: List[Dict], msg_key: str):
        """
        Оновлює лічильники змін залишків для конкретного отримувача.
        """
        restock_threshold = self.config.get('restock_threshold', 100)
        
        # Отримуємо дельти конкретно для цього отримувача
        rec_all_diffs = self.stock_cumulative_diffs.get(msg_key, {})
        
        # Визначаємо, чи потрібно логувати (тільки для першого отримувача в списку)
        # Це допомагає уникнути дублювання логів, якщо отримувачів багато
        should_log = False
        if settings.RECIPIENTS:
            first_chat = str(settings.RECIPIENTS[0]['chat_id'])
            first_thread = settings.RECIPIENTS[0].get('thread_id')
            first_key = f"{first_chat}_{first_thread}" if first_thread else first_chat
            if msg_key == first_key:
                should_log = True

        for item in current_products:
            if item.get('real_stock') is None:
                continue
                
            current_stock = item['real_stock']
            key = f"{item['link']}_{item.get('capacity', '0')}"
            
            # Обчислення дельти відносно ПОПЕРЕДНЬОГО запуску
            prev_stock = self.previous_state.get(key, {}).get('real_stock')
            
            if prev_stock is None or prev_stock == current_stock:
                continue
                
            delta = current_stock - prev_stock
            diffs = rec_all_diffs.get(key, {"decrease": 0, "increase": 0})
            
            short = shorten_name(item.get('name', key))
            if delta < 0:
                diffs["decrease"] += delta
                if should_log: logger.info(f"📉 {short}: {delta} (продаж)")
            elif delta <= restock_threshold:
                diffs["decrease"] += delta
                before_clamp = diffs["decrease"]
                diffs["decrease"] = min(diffs["decrease"], 0)
                
                if should_log:
                    if diffs["decrease"] != before_clamp:
                        logger.info(f"🔄 {short}: +{delta} (повернення, decrease обрізано до 0)")
                    else:
                        logger.info(f"🔄 {short}: +{delta} (повернення, decrease: {diffs['decrease']})")
            else:
                diffs["increase"] += delta
                if should_log: logger.info(f"🟢 {short}: +{delta} (поповнення складу)")
                
            rec_all_diffs[key] = diffs
            
        self.stock_cumulative_diffs[msg_key] = rec_all_diffs

    def _init_driver(self):
        """Ініціалізація Selenium Chrome через Selenium Manager (без uc та підробленого UA)."""
        options = Options()
        options.add_argument('--headless=new')
        options.add_argument('--no-sandbox')
        options.add_argument('--disable-dev-shm-usage')
        options.add_argument('--disable-gpu')
        options.add_argument('--window-size=1920,1080')
        options.add_argument('--lang=uk-UA')
        options.add_argument('--disable-blink-features=AutomationControlled')

        local_proxy = os.getenv('CHROME_PROXY_SERVER') or settings.CHROME_PROXY_SERVER
        if local_proxy:
            options.add_argument(f'--proxy-server={local_proxy}')
            logger.info(f"🌐 Локальний проксі для Chrome налаштовано: {local_proxy}")
        elif settings.PROXY_HOST and settings.PROXY_PORT and not settings.PROXY_USER:
            options.add_argument(f'--proxy-server={settings.PROXY_HOST}:{settings.PROXY_PORT}')
            logger.info(f"🌐 Проксі без авторизації для Chrome: {settings.PROXY_HOST}:{settings.PROXY_PORT}")
        elif settings.PROXY_HOST and settings.PROXY_PORT and settings.PROXY_USER:
            logger.warning(
                "⚠️ PROXY_USER задано, але MV2-розширення для авторизації не працює в Chrome 138+. "
                "Використайте локальний форвардер без пароля (CHROME_PROXY_SERVER) або whitelist IP."
            )

        driver = webdriver.Chrome(options=options)
        logger.info(f"🧭 Chrome {driver.capabilities.get('browserVersion')} запущено")
        return driver

    def _get_driver(self):
        """Лінивий запуск Selenium драйвера (створюється лише коли реально потрібен).

        Якщо Chrome не запустився один раз, у цьому запуску більше не пробуємо:
        інакше кожен товар і кожен маршрут знову чекатиме на зламаний Chrome.
        """
        if self._driver is None:
            if self._driver_error:
                raise RuntimeError(f"Chrome недоступний у цьому запуску: {self._driver_error}")
            try:
                self._driver = self._init_driver()
            except Exception as exc:
                self._driver_error = (str(exc).splitlines() or [type(exc).__name__])[0][:200]
                logger.error(f"❌ Chrome не запустився: {self._driver_error}")
                raise
        return self._driver

    @staticmethod
    def _is_empty_catalog_notice(html: str) -> bool:
        """Перевіряє, чи сторінка містить явне повідомлення Magento про порожню вибірку."""
        lower = (html or '').lower()
        return any(
            marker in lower
            for marker in (
                'message info empty',
                'не можемо знайти товари',
                "can't find products matching",
                'we can&#039;t find products matching',
            )
        )

    @staticmethod
    def _validate_catalog_html(html: str) -> Optional[str]:
        """Перевіряє, що повернулась реальна сторінка каталогу Magento/NKON, а не заглушка."""
        if not html or len(html) < 5000:
            return f"catalog HTML too short ({len(html or '')} bytes)"
        lower = html.lower()
        if 'product-item' in lower or NkonMonitor._is_empty_catalog_notice(html):
            return None
        if 'page-wrapper' in lower and 'nkon' in lower:
            return None
        return "unexpected catalog HTML (missing Magento/NKON markers)"

    def fetch_page(self, url: str) -> str:
        """Завантаження сторінки через ланцюг маршрутів (curl_cffi -> curl -> selenium)."""
        if self.fetcher is None:
            self.fetcher = build_fetcher(self._get_driver, wait_class='product-item', proxy=self._active_proxy)
        page = self.fetcher.get(url, validate=self._validate_catalog_html, wait_class='product-item')
        self.last_fetch_via = page.via
        self.last_catalog_has_empty_notice = self._is_empty_catalog_notice(page.html)
        logger.info(f"✅ {url} отримано через {page.via} (HTTP {page.status}, {len(page.html)} bytes)")
        return page.html

    def fetch_page_with_selenium(self, url: str, driver=None) -> str:
        """
        Завантаження сторінки з використанням Selenium (резервний метод)
        """
        logger.info(f"Завантаження сторінки через Selenium: {url}")
        
        local_driver = False
        if driver is None:
            driver = self._init_driver()
            local_driver = True
            
        try:
            delay = random.uniform(2, 5)
            logger.info(f"Anti-ban затримка: {delay:.2f} сек...")
            time.sleep(delay)
            
            driver.get(url)
            time.sleep(5)
            
            try:
                WebDriverWait(driver, 15).until(
                    EC.presence_of_element_located((By.CLASS_NAME, "product-item"))
                )
            except Exception:
                pass
                
            return driver.page_source
        finally:
            if local_driver and driver:
                driver.quit()
            
    @staticmethod
    def _extract_delivery_date(soup: BeautifulSoup) -> Optional[str]:
        """Витягує дату доставки з .ampreorder-observed або за текстовим патерном UA/EN."""
        date_elem = soup.select_one('.ampreorder-observed')
        if date_elem:
            match = re.search(r'(\d{1,2})-(\d{1,2})-(\d{4})', date_elem.get_text())
            if match:
                d, m, y = match.groups()
                return f"{int(d):02d}-{int(m):02d}-{y}"

        # Текстовий fallback, якщо .ampreorder-observed немає в серверному HTML
        page_text = ' '.join(soup.get_text(' ', strip=True).split())
        text_match = re.search(
            r'(?:очікувана\s+дата\s+відправлення|дата\s+відправлення|expected\s+shipping\s+date|estimated\s+shipping\s+date|shipping\s+date)'
            r'[^0-9]{0,30}(\d{1,2})-(\d{1,2})-(\d{4})',
            page_text,
            re.IGNORECASE,
        )
        if text_match:
            d, m, y = text_match.groups()
            return f"{int(d):02d}-{int(m):02d}-{y}"
        return None

    def _fetch_delivery_date_details(self, url: str, driver=None, html: Optional[str] = None) -> Optional[str]:
        """
        Отримання дати доставки: спочатку з переданого HTML або через HTTP-ланцюг (fetcher), Selenium лише як fallback.
        """
        logger.info(f"Отримання дати доставки із {url}")
        try:
            via = "cached"
            if html is None:
                if self.fetcher is None:
                    self.fetcher = build_fetcher(self._get_driver, wait_class='ampreorder-observed', proxy=self._active_proxy)
                page = self.fetcher.get(url, wait_class='ampreorder-observed')
                html = page.html
                via = page.via
            soup = BeautifulSoup(html, 'html.parser')
            extracted_date = self._extract_delivery_date(soup)
            if extracted_date:
                logger.info(f"  └── Знайдено дату: {extracted_date} (через {via})")
                return extracted_date

            # Якщо дати немає в серверному HTML, а driver вже передано — спробуємо через нього
            if driver is not None and via != 'selenium':
                driver.get(url)
                try:
                    WebDriverWait(driver, 10).until(
                        EC.presence_of_element_located((By.CLASS_NAME, "ampreorder-observed"))
                    )
                    time.sleep(0.3)
                except Exception:
                    pass
                soup = BeautifulSoup(driver.page_source, 'html.parser')
                extracted_date = self._extract_delivery_date(soup)
                if extracted_date:
                    logger.info(f"  └── Знайдено дату: {extracted_date} (через selenium)")
                    return extracted_date

            logger.info("  └── Дату не знайдено")
            return None
        except Exception as e:
            logger.warning(f"  └── Не вдалося отримати дату доставки: {str(e).splitlines()[0]}")
            return None

    CART_URL = "https://www.nkon.nl/ua/checkout/cart/"
    CART_STOCK_PATTERNS = (
        r'only\s+(\d+)\s+left',
        r'most\s+you\s+can\s+purchase\s+is\s+(\d+)',
        r'максимальна\s+кількість\s+.*?\s+(\d+)',
        r'залишилося\s+лише\s+(\d+)',
    )
    CART_UNAVAILABLE_MARKERS = (
        'запитана кількість недоступна',
        'запитаної кількості немає',
        'requested qty is not available',
        'requested quantity is not available',
        'немає в наявності',
        'out of stock',
    )

    @classmethod
    def _extract_cart_stock_from_html(cls, html: str) -> Tuple[Optional[int], List[str]]:
        """Витягує точний залишок і список повідомлень про помилки зі сторінки кошика."""
        soup = BeautifulSoup(html or '', 'html.parser')
        messages: List[str] = []
        for el in soup.select('.message-error, .mage-error, .message.error, .cart.item.message.error, .item-msg.error'):
            txt = ' '.join(el.get_text(' ', strip=True).split())
            if txt and txt not in messages:
                messages.append(txt)

        for msg in messages:
            for pat in cls.CART_STOCK_PATTERNS:
                m = re.search(pat, msg, re.IGNORECASE)
                if m:
                    return int(m.group(1)), messages

        full_text = ' '.join(soup.get_text(' ', strip=True).split())
        for pat in cls.CART_STOCK_PATTERNS:
            m = re.search(pat, full_text, re.IGNORECASE)
            if m:
                return int(m.group(1)), messages

        return None, messages

    @staticmethod
    def _our_cart_rows(cart_soup, product_url: str) -> Tuple[List[Tuple[str, object]], int]:
        """Повертає ([(ім'я поля qty, блок рядка)], всього_рядків) лише для нашого товару в кошику.

        Шукаємо рядок за URL-шляхом товару. Якщо в кошику один рядок — беремо його.
        Якщо рядків кілька і жоден не збігся — повертаємо порожній список: краще не знати залишок,
        ніж приписати товару число з чужого рядка.
        """
        target_path = urlparse(product_url).path.rstrip('/')
        rows: List[Tuple[str, object]] = []
        all_rows: List[Tuple[str, object]] = []
        for qi in cart_soup.find_all('input', attrs={'name': re.compile(r'^cart\[\d+\]\[qty\]$')}):
            block = qi.find_parent('tbody') or qi.find_parent('tr') or qi.parent
            all_rows.append((qi.get('name'), block))
            hrefs = [a.get('href') or '' for a in block.find_all('a')] if block else []
            if any(urlparse(h).path.rstrip('/') == target_path for h in hrefs):
                rows.append((qi.get('name'), block))
        if rows:
            return rows, len(all_rows)
        if len(all_rows) == 1:
            return all_rows, 1
        return [], len(all_rows)

    @staticmethod
    def _qty_matches(raw_val: Optional[str], target_qty: int) -> bool:
        """Перевіряє, чи значення qty в HTML відповідає target_qty (враховуючи '30000.0000')."""
        if raw_val is None:
            return False
        s = raw_val.strip()
        if s == str(target_qty):
            return True
        try:
            return float(s) == float(target_qty)
        except ValueError:
            return False

    CONDITION_DEFECT_KEYWORDS = (
        # UA
        'пошкодж', 'дефект', 'зірвав', 'зірван', 'подряп', "вм'ят", 'вмят',
        'недолік', 'косметич', 'роздут', 'потерт', 'тріщин', 'злама', 'скол',
        'без гарант', 'б/в', 'уцінк',
        # EN
        'damage', 'defect', 'torn', 'scratch', 'dent', 'cosmetic', 'swollen',
        'blemish', 'crack', 'broken', 'chipped', 'no warranty', 'used cell',
        'second hand', 'wrinkl',
    )
    CONDITION_NORMAL_OPTION_KEYWORDS = (
        'busbar', 'шини', 'шин', 'клеми', 'terminal', 'stud', 'штир',
        'зварюван', 'weld', 'solder tag', 'гайк', 'nut', 'bolt',
    )
    CONDITION_ACK_PHRASES = (
        'так, я бачу', 'я розумію', 'я погоджуюсь', 'я приймаю',
        'yes, i see', 'i understand', 'i acknowledge', 'i accept', 'i agree',
    )

    @staticmethod
    def _is_required_input(inp, form=None) -> bool:
        """Визначає, чи є checkbox/radio поле обов'язковим у формі Magento."""
        if inp.has_attr('required'):
            return True
        classes = inp.get('class') or []
        if isinstance(classes, str):
            classes = classes.split()
        for cls in classes:
            if cls in ('required', 'required-entry') or cls.startswith('validate-one-required'):
                return True
        if 'required' in (inp.get('data-validate') or '').lower():
            return True
        parent = inp.parent
        while parent is not None and parent is not form:
            if parent.name == 'div':
                p_classes = parent.get('class') or []
                if isinstance(p_classes, str):
                    p_classes = p_classes.split()
                if 'field' in p_classes and 'required' in p_classes:
                    return True
            parent = parent.parent
        return False

    @staticmethod
    def _input_price_value(inp) -> float:
        """Повертає числову доплату опції з атрибуту price (0.0 якщо немає або некоректно)."""
        raw = (inp.get('price') or '').strip()
        if not raw:
            return 0.0
        try:
            return float(raw.replace(',', '.'))
        except ValueError:
            return 0.0

    @classmethod
    def _extract_product_condition_warning(cls, html: Optional[str]) -> Optional[str]:
        """Виявляє обов'язкові застереження про пошкодження/недоліки товару зі сторінки товару."""
        if not html:
            return None
        soup = BeautifulSoup(html, 'html.parser')
        root = soup.find(id='product-options-wrapper')
        if root is None:
            form = soup.find('form', id='product_addtocart_form') or soup.find(
                'form', action=lambda a: a and 'checkout/cart/add' in a
            )
            root = form.find(id='product-options-wrapper') if form else None
        if root is None:
            return None

        for field in root.find_all('div', class_='field'):
            f_classes = field.get('class') or []
            if isinstance(f_classes, str):
                f_classes = f_classes.split()
            if 'required' not in f_classes or 'choice' in f_classes:
                continue

            label_el = field.find('label', class_='label')
            field_title = ' '.join(label_el.get_text(' ', strip=True).split()) if label_el else ''
            field_title = field_title.replace('*', '').strip()

            control = field.find('div', class_='control') or field
            opt_texts: List[str] = []
            checkbox_inputs = []
            for inp in control.find_all('input'):
                itype = (inp.get('type') or '').lower()
                if itype not in ('checkbox', 'radio'):
                    continue
                if itype == 'checkbox':
                    checkbox_inputs.append(inp)
                inp_id = inp.get('id')
                lbl = control.find('label', attrs={'for': inp_id}) if inp_id else None
                if lbl is None:
                    lbl = inp.find_parent('label')
                if lbl is not None:
                    txt = ' '.join(lbl.get_text(' ', strip=True).split())
                    if txt:
                        opt_texts.append(txt)
            for sel in control.find_all('select'):
                for opt in sel.find_all('option'):
                    txt = ' '.join(opt.get_text(' ', strip=True).split())
                    if txt:
                        opt_texts.append(txt)

            combined = f"{field_title} {' '.join(opt_texts)}".lower()
            matched = any(kw in combined for kw in cls.CONDITION_DEFECT_KEYWORDS)

            if not matched and len(checkbox_inputs) == 1:
                if (
                    cls._is_required_input(checkbox_inputs[0], form=root)
                    and not any(kw in combined for kw in cls.CONDITION_NORMAL_OPTION_KEYWORDS)
                    and any(ph in combined for ph in cls.CONDITION_ACK_PHRASES)
                ):
                    matched = True

            if matched:
                cleaned_title = (
                    field_title.replace('*', '')
                    .replace('_', ' ')
                    .replace('`', '')
                    .replace('[', '')
                    .replace(']', '')
                    .strip()
                )
                if cleaned_title and len(cleaned_title) <= 25:
                    return cleaned_title.lower()
                return 'є недоліки'
        return None

    @classmethod
    def _pick_required_form_options(cls, form) -> Dict[str, str]:
        """Підбирає значення для обов'язкових <select>, checkbox та radio у формі додавання в кошик."""
        extra: Dict[str, str] = {}
        priority_keywords = ('busbar', 'шини', 'шин', 'так', 'yes')
        negative_patterns = (r'\bні\b', r'\bбез\b', r'\bno\b', r'\bnone\b', r'не потрібні')

        for sel in form.find_all('select'):
            name = sel.get('name')
            if not name:
                continue
            options = [opt for opt in sel.find_all('option') if (opt.get('value') or '').strip()]
            if not options:
                continue

            chosen = None
            for opt in options:
                txt = opt.get_text(' ', strip=True).lower()
                if any(kw in txt for kw in priority_keywords) and not any(re.search(p, txt) for p in negative_patterns):
                    chosen = opt.get('value')
                    break
            if chosen is None:
                chosen = options[0].get('value')
            extra[name] = chosen

        # Обов'язкові checkbox / radio (групуємо за name у порядку DOM)
        required_groups: Dict[str, List] = {}
        for inp in form.find_all('input'):
            itype = (inp.get('type') or '').lower()
            if itype not in ('checkbox', 'radio'):
                continue
            if inp.has_attr('disabled'):
                continue
            name = inp.get('name')
            val = inp.get('value')
            if not name or val is None or not str(val).strip():
                continue
            if not cls._is_required_input(inp, form=form):
                continue
            required_groups.setdefault(name, []).append(inp)

        for name, inputs in required_groups.items():
            checked = next((i for i in inputs if i.has_attr('checked')), None)
            if checked is not None:
                extra[name] = checked.get('value', '')
                continue
            if len(inputs) == 1:
                extra[name] = inputs[0].get('value', '')
                continue

            # Для групи з кількох варіантів віддаємо перевагу безкоштовним (price == 0)
            free_inputs = [i for i in inputs if cls._input_price_value(i) <= 0]
            candidates = free_inputs if free_inputs else inputs
            chosen_inp = None
            for inp in candidates:
                inp_id = inp.get('id')
                lbl = form.find('label', attrs={'for': inp_id}) if inp_id else None
                if lbl is None:
                    lbl = inp.find_parent('label')
                txt = ' '.join(lbl.get_text(' ', strip=True).split()).lower() if lbl else ''
                if txt and any(kw in txt for kw in priority_keywords) and not any(re.search(p, txt) for p in negative_patterns):
                    chosen_inp = inp
                    break
            if chosen_inp is None:
                chosen_inp = candidates[0]
            extra[name] = chosen_inp.get('value', '')
        return extra

    def _get_http_cart_session(self):
        """Повертає curl_cffi.Session (перевикористовує сесію з CurlCffiRoute або створює нову)."""
        if self.fetcher:
            for route in self.fetcher.routes:
                if isinstance(route, CurlCffiRoute) and getattr(route, 'session', None) is not None:
                    return route.session
        from curl_cffi import requests as cffi_requests
        sess = cffi_requests.Session(impersonate='chrome')
        proxy = self._active_proxy
        if proxy:
            sess.proxies = {'http': proxy, 'https': proxy}
        return sess

    @staticmethod
    def _human_cart_pause(kind: str = "step") -> None:
        """Імітація людської паузи перед запитом оновлення кошика."""
        dmin = max(0.0, float(getattr(settings, 'CART_PROBE_DELAY_MIN', 1.5)))
        dmax = max(dmin, float(getattr(settings, 'CART_PROBE_DELAY_MAX', 3.2)))
        if dmax <= 0:
            return
        if kind == "initial":
            lo = min(dmin, 1.2)
            hi = min(dmax, 2.5)
            time.sleep(random.uniform(lo, max(lo, hi)))
            return
        if random.random() < 0.15:
            time.sleep(random.uniform(dmax + 0.3, dmax + 2.3))
        else:
            time.sleep(random.uniform(dmin, dmax))

    def _fetch_real_stock(self, url: str, prev_stock: Optional[int] = None,
                          product_html: Optional[str] = None,
                          stock_status: Optional[str] = None,
                          prefer_small_probe: bool = False) -> Optional[int]:
        """
        Отримання реального залишку по HTTP через кошик NKON (curl_cffi, без Chrome):
        1) Додає 1 шт. у кошик.
        2) Для in_stock із відомим prev_stock спершу перевіряє prev_stock і prev_stock+1
           (незмінний залишок підтверджується точно за 2 запити), а при зміні розширює вікно.
           Якщо prefer_small_probe=True (товар із недоліками/застереженням без великого prev_stock),
           крокує від малого вгору: (1 ->) 5 -> 10 -> 100 -> 1000 -> upper_probe.
           Для preorder / холодного старту пробує випадкове велике число (25000..35000).
        3) При потребі дотискає діапазон точним HTTP бінарним пошуком ((high - low) > 1).
        4) Очищає кошик (qty=0) у finally.
        """
        logger.info(f"Отримання реального залишку (HTTP кошик): {url}")
        headers = {'Accept-Language': 'uk-UA,uk;q=0.9,en;q=0.8'}
        post_headers = {**headers, 'Referer': url, 'Origin': 'https://www.nkon.nl'}
        cart_headers = {**headers, 'Referer': self.CART_URL, 'Origin': 'https://www.nkon.nl'}

        try:
            session = self._get_http_cart_session()
        except Exception as exc:
            logger.warning(f"  └── Не вдалося ініціалізувати curl_cffi для залишків: {exc}")
            return None

        update_action = None
        item_qty_names: List[str] = []
        cart_fk = ''

        try:
            # 1. HTML сторінки товару (перевикористовуємо, якщо вже завантажено)
            if not product_html:
                r_prod = session.get(url, headers=headers, timeout=30)
                if r_prod.status_code != 200:
                    logger.warning(f"  └── Сторінка товару повернула HTTP {r_prod.status_code}")
                    return None
                product_html = r_prod.text

            soup = BeautifulSoup(product_html, 'html.parser')
            form = soup.find('form', id='product_addtocart_form') or soup.find(
                'form', action=lambda a: a and 'checkout/cart/add' in a
            )
            if not form:
                logger.warning("  └── Форму додавання в кошик не знайдено")
                return None

            action = urljoin(url, form.get('action', ''))
            payload: Dict[str, str] = {}
            for inp in form.find_all('input'):
                name = inp.get('name')
                if not name:
                    continue
                itype = (inp.get('type') or 'text').lower()
                if itype in ('checkbox', 'radio') and not inp.has_attr('checked'):
                    continue
                payload[name] = inp.get('value', '')

            payload.update(self._pick_required_form_options(form))
            payload['qty'] = '1'

            cookie_fk = session.cookies.get('form_key')
            form_fk = payload.get('form_key')
            if cookie_fk:
                payload['form_key'] = cookie_fk
            elif form_fk:
                session.cookies.set('form_key', form_fk, domain='www.nkon.nl', path='/')

            # 2. Додаємо 1 шт. у кошик
            session.post(action, data=payload, headers=post_headers, timeout=30, allow_redirects=True)

            # 3. Відкриваємо кошик
            r_cart = session.get(self.CART_URL, headers={**headers, 'Referer': url}, timeout=30)
            cart_soup = BeautifulSoup(r_cart.text, 'html.parser')
            cart_form = cart_soup.find('form', id='form-validate') or cart_soup.find(
                'form', action=lambda a: a and 'checkout/cart/updatePost' in a
            )
            if not cart_form:
                logger.warning("  └── Товар не додався в кошик (updatePost форму не знайдено)")
                return None

            our_rows, _ = self._our_cart_rows(cart_form, url)
            if not our_rows:
                logger.warning("  └── Товару немає в кошику або його рядок не вдалося розпізнати")
                return None

            # Перевіряємо початковий рядок (qty=1): якщо вже є точна помилка залишку або 1 підтверджено
            row_html_init = ''.join(str(blk) for _, blk in our_rows if blk is not None)
            init_exact, init_errs = self._extract_cart_stock_from_html(row_html_init)
            if init_exact is not None:
                logger.info(f"  ✅ Знайдено точний залишок (кошик): {init_exact}")
                return init_exact
            confirmed_one = bool(not init_errs) and all(
                blk is not None
                and self._qty_matches((blk.find('input', attrs={'name': name}) or {}).get('value'), 1)
                for name, blk in our_rows
            )

            update_action = urljoin(self.CART_URL, cart_form.get('action', '/ua/checkout/cart/updatePost/'))
            cart_fk_input = cart_form.find('input', attrs={'name': 'form_key'})
            cart_fk = (
                session.cookies.get('form_key')
                or (cart_fk_input.get('value') if cart_fk_input else None)
                or payload.get('form_key', '')
            )
            item_qty_names = [name for name, _ in our_rows if name]

            class _CartUnknown(Exception):
                pass

            def _update_cart_qty(target_qty: int) -> Tuple[Optional[int], bool]:
                upd = {
                    'form_key': session.cookies.get('form_key') or cart_fk,
                    'update_cart_action': 'update_qty',
                }
                for qname in item_qty_names:
                    upd[qname] = str(target_qty)
                resp = session.post(update_action, data=upd, headers=cart_headers, timeout=30, allow_redirects=True)
                if resp.status_code in (429, 503):
                    time.sleep(random.uniform(5.0, 10.0))
                    raise _CartUnknown(f"HTTP {resp.status_code} під час оновлення кошика (qty={target_qty})")
                resp_soup = BeautifulSoup(resp.text or '', 'html.parser')
                rows_now, total_rows = self._our_cart_rows(resp_soup, url)
                if not rows_now:
                    raise _CartUnknown(f"кошик не містить рядка товару після qty={target_qty}")

                # Спочатку читаємо повідомлення лише в межах рядка нашого товару
                row_html = ''.join(str(blk) for _, blk in rows_now if blk is not None)
                exact_val, errs = self._extract_cart_stock_from_html(row_html)

                # Fallback на помилки рівня сторінки безпечний лише коли наш товар — єдиний у кошику
                if exact_val is None and not errs and total_rows == 1:
                    exact_val, errs = self._extract_cart_stock_from_html(resp.text)

                joined = ' | '.join(errs).lower()
                is_high = any(m in joined for m in self.CART_UNAVAILABLE_MARKERS)

                # Якщо Magento повернув помилку про залишок/недоступність, повертаємо її одразу
                # (навіть якщо Magento сам відкотив value поля qty).
                if exact_val is not None or is_high:
                    return exact_val, is_high

                # Немає помилки — підтверджуємо, що Magento справді прийняв target_qty,
                # інакше відсутність помилки НЕ означає «стільки є на складі».
                for name, blk in rows_now:
                    if blk is None:
                        continue
                    inp = blk.find('input', attrs={'name': name})
                    val = inp.get('value') if inp else None
                    if not self._qty_matches(val, target_qty):
                        raise _CartUnknown(f"кошик не підтвердив qty={target_qty} (value={val!r})")

                return None, False

            # 4. Стратегія пошуку залишку з людським темпом та випадковою верхньою пробою
            upper_probe = random.randint(25000, 35000)
            low, high = 0, upper_probe
            iters = 0
            MAX_ITERS = 20
            bracketed_high = False

            self._human_cart_pause("initial")

            if stock_status == 'in_stock' and prev_stock and 0 < prev_stock < upper_probe:
                # Case A: in_stock із відомим попереднім залишком — перевіряємо від prev_stock
                iters += 1
                ex, is_hi = _update_cart_qty(prev_stock)
                if ex is not None:
                    logger.info(f"  ✅ Знайдено точний залишок (кошик): {ex}")
                    return ex

                if not is_hi:
                    low = prev_stock
                    self._human_cart_pause("step")
                    iters += 1
                    ex_next, is_hi_next = _update_cart_qty(prev_stock + 1)
                    if ex_next is not None:
                        logger.info(f"  ✅ Знайдено точний залишок (кошик): {ex_next}")
                        return ex_next
                    if is_hi_next:
                        logger.info(f"  ✅ Залишок не змінився (кошик, 2 кроки): {prev_stock}")
                        return prev_stock

                    # Поповнення складу: крокуємо вгору
                    low = prev_stock + 1
                    step = max(50, int(prev_stock * 0.15))
                    while iters < MAX_ITERS and low < upper_probe:
                        cand = min(upper_probe, low + step)
                        if cand <= low:
                            break
                        self._human_cart_pause("step")
                        iters += 1
                        ex_up, is_hi_up = _update_cart_qty(cand)
                        if ex_up is not None:
                            logger.info(f"  ✅ Знайдено точний залишок (кошик, крок {iters}): {ex_up}")
                            return ex_up
                        if is_hi_up:
                            high = cand
                            bracketed_high = True
                            break
                        low = cand
                        if cand >= upper_probe:
                            logger.info(f"  ✅ Залишок >= {upper_probe} шт.")
                            return upper_probe
                        step = max(step * 2, int(cand * 0.15))
                else:
                    # Продажі: крокуємо вниз людськими відступами
                    high = prev_stock
                    bracketed_high = True
                    offsets = (20, 80, 250)
                    off_idx = 0
                    while iters < MAX_ITERS and high > 1:
                        if off_idx < len(offsets):
                            step = offsets[off_idx]
                            off_idx += 1
                        else:
                            step = max(250, int(prev_stock * 0.15))
                        cand = max(1, high - step)
                        if cand >= high:
                            break
                        self._human_cart_pause("step")
                        iters += 1
                        ex_dn, is_hi_dn = _update_cart_qty(cand)
                        if ex_dn is not None:
                            logger.info(f"  ✅ Знайдено точний залишок (кошик, крок {iters}): {ex_dn}")
                            return ex_dn
                        if not is_hi_dn:
                            low = cand
                            break
                        high = cand
                        if cand <= 1:
                            logger.info(f"  ✅ Знайдено точний залишок (кошик, крок {iters}): 0")
                            return 0
            elif prefer_small_probe and not (prev_stock and prev_stock > 100):
                # Case B1: товар із застереженням/недоліками - зазвичай мала партія,
                # тому крокуємо від малого вгору: (1 ->) 5 -> 10 -> 100 -> 1000 -> upper_probe
                if confirmed_one:
                    low = 1
                    ladder = (5, 10, 100, 1000, upper_probe)
                else:
                    ladder = (1, 5, 10, 100, 1000, upper_probe)

                for idx, probe in enumerate(ladder):
                    if idx > 0:
                        self._human_cart_pause("step")
                    iters += 1
                    exact, too_high = _update_cart_qty(probe)
                    if exact is not None:
                        logger.info(f"  ✅ Знайдено точний залишок (кошик, крок {iters}): {exact}")
                        return exact
                    if too_high:
                        high = probe
                        bracketed_high = True
                        if probe <= 1:
                            logger.info(f"  ✅ Знайдено точний залишок (кошик, крок {iters}): 0")
                            return 0
                        break
                    low = probe
                    if probe >= upper_probe:
                        logger.info(f"  ✅ Залишок >= {upper_probe} шт.")
                        return upper_probe
            else:
                # Case B: preorder або холодний старт без prev_stock
                if confirmed_one:
                    low = 1
                iters += 1
                exact, too_high = _update_cart_qty(upper_probe)
                if exact is not None:
                    logger.info(f"  ✅ Знайдено точний залишок (кошик): {exact}")
                    return exact
                if not too_high:
                    logger.info(f"  ✅ Залишок >= {upper_probe} шт.")
                    return upper_probe
                high = upper_probe
                bracketed_high = True

                # Вузьке вікно навколо prev_stock (якщо є) для зменшення кількості запитів
                if prev_stock and 0 < prev_stock < upper_probe:
                    self._human_cart_pause("step")
                    iters += 1
                    ex, is_hi = _update_cart_qty(prev_stock)
                    if ex is not None:
                        logger.info(f"  ✅ Знайдено точний залишок (кошик): {ex}")
                        return ex
                    if is_hi:
                        high = prev_stock
                        probe2 = max(1, prev_stock - max(50, int(prev_stock * 0.15)))
                    else:
                        low = prev_stock
                        probe2 = min(upper_probe - 1, prev_stock + max(50, int(prev_stock * 0.15)))

                    if probe2 != prev_stock and low < probe2 < high:
                        self._human_cart_pause("step")
                        iters += 1
                        ex2, is_hi2 = _update_cart_qty(probe2)
                        if ex2 is not None:
                            logger.info(f"  ✅ Знайдено точний залишок (кошик): {ex2}")
                            return ex2
                        if is_hi2:
                            high = probe2
                        else:
                            low = probe2

            # 5. Точний HTTP бінарний пошук ((high - low) > 1 => похибка 0 шт.)
            while bracketed_high and iters < MAX_ITERS and (high - low) > 1:
                mid = (low + high) // 2
                if mid < 1 or mid == low or mid == high:
                    break
                self._human_cart_pause("step")
                iters += 1
                ex, is_hi = _update_cart_qty(mid)
                if ex is not None:
                    logger.info(f"  ✅ Знайдено точний залишок (кошик, крок {iters}): {ex}")
                    return ex
                if is_hi:
                    high = mid
                else:
                    low = mid

            if low > 0:
                if bracketed_high and (high - low) == 1:
                    logger.info(f"  ✅ Знайдено точний залишок (кошик, {iters} кроків): {low}")
                else:
                    logger.info(f"  📊 Знайдено залишок (кошик, {iters} кроків): {low} (діапазон [{low}, {high}])")
                return low
            return None

        except Exception as e:
            if type(e).__name__ == '_CartUnknown':
                logger.warning(f"  └── Залишок невідомий: {e}")
                return None
            logger.error(f"Помилка при HTTP-отриманні залишку для {url}: {str(e).splitlines()[0]}")
            return None
        finally:
            # 6. Завжди очищаємо кошик (qty=0)
            if update_action and item_qty_names:
                try:
                    clear_payload = {
                        'form_key': session.cookies.get('form_key') or cart_fk,
                        'update_cart_action': 'update_qty',
                    }
                    for qname in item_qty_names:
                        clear_payload[qname] = '0'
                    session.post(update_action, data=clear_payload, headers=cart_headers, timeout=20, allow_redirects=True)
                except Exception as clr_err:
                    logger.debug(f"  Не вдалося очистити кошик: {str(clr_err).splitlines()[0]}")
    

    
    def _get_next_page_url(self, html: str) -> Optional[str]:
        """
        Знаходить URL наступної сторінки в пагінації Magento 2
        """
        soup = BeautifulSoup(html, 'html.parser')
        next_item = soup.find('li', class_='pages-item-next')
        if next_item:
            next_link = next_item.find('a')
            if next_link and next_link.get('href'):
                return next_link.get('href')
        return None

    def parse_products(self, html: str) -> List[Dict]:
        """
        Парсинг товарів зі сторінки
        
        Args:
            html: HTML контент сторінки
            
        Returns:
            Список товарів
        """
        soup = BeautifulSoup(html, 'html.parser')
        products = []
        
        # Magento 2 StructurE: li.product-item
        product_items = soup.find_all('li', class_='product-item')
        self.last_raw_item_count = len(product_items)
        
        logger.info(f"Знайдено {len(product_items)} товарів на сторінці")
        
        for item in product_items:
            try:
                product = self._parse_single_product(item)
                if product:
                    products.append(product)
            except Exception as e:
                logger.warning(f"Помилка парсингу товару: {e}")
                continue
        
        logger.info(f"Успішно розпарсено {len(products)} товарів (>=200Ah, In Stock/Pre-order)")
        return products
    
    def _parse_single_product(self, item) -> Optional[Dict]:
        """Парсинг одного товару"""
        # Назва товару (a.product-item-link)
        name_elem = item.find('a', class_='product-item-link')
        if not name_elem:
            return None
        
        name = name_elem.get_text(strip=True)
        
        # Витягування ємності
        capacity = extract_capacity(name)
        
        # Фільтрація: тільки >= min_capacity_ah
        min_capacity = self.config.get('min_capacity_ah', 200)
        if not capacity or capacity < min_capacity:
            return None
        
        # Посилання
        link = name_elem.get('href', '')
        if link and not link.startswith('http'):
            link = 'https://www.nkon.nl' + link
        
        # Ціна (UA магазин завжди показує ціни без ПДВ)
        includes_tax = False
        
        # Беремо головну ціну
        price_elem = item.find('span', class_='price')
            
        price_raw = 'N/A'
        if price_elem:
            price_raw = price_elem.get_text(strip=True)
        else:
            logger.warning(f"Ціну не знайдено для {name}")
            
        price_float = clean_price(price_raw)
        
        # Нормалізація відображення ціни (завжди €52.95 замість 52,95 EUR)
        if price_float is not None:
            price_raw = f"€{price_float:.2f}"
            
        # Статус наявності
        stock_status = self._check_stock_status(item)
        
        if not stock_status:
            return None  # Тільки In Stock та Pre-order
        
        return {
            'name': name,
            'capacity': capacity,
            'price': price_raw,      # Оригінальний текст для відображення
            'price_value': price_float, # Числове значення для аналізу
            'includes_tax': includes_tax, # Boolean: True if VAT included
            'link': link,
            'stock_status': stock_status,  # 'in_stock' або 'preorder'
            'delivery_date': None,       # Буде заповнено пізніше в run() якщо preorder
            'real_stock': None,          # Реальний залишок
            'timestamp': datetime.now().isoformat()
        }
    
    # Тексти кнопок у каталозі NKON (UA/EN)
    PREORDER_TEXTS = ('передзамовлення', 'pre-order', 'preorder', 'pre order')
    INSTOCK_TEXTS = ('додати до кошика', 'в кошик', 'add to cart')
    OUT_TEXTS = ('підписатися на сповіщення', 'немає в наявності', 'out of stock', 'notify')

    def _check_stock_status(self, item) -> Optional[str]:
        """
        Перевірка статусу наявності товару за текстом кнопки з fallback на CSS-класи.
        """
        for btn in item.find_all('button'):
            if btn.has_attr('disabled'):
                continue
            text = ' '.join(btn.get_text(' ', strip=True).split()).lower()
            label = f"{text} {(btn.get('title') or '').lower()}"
            classes = ' '.join(btn.get('class', [])).lower()

            if any(t in label for t in self.OUT_TEXTS) or 'stockalert' in classes:
                continue
            if any(t in label for t in self.PREORDER_TEXTS) or 'preorder' in classes:
                return 'preorder'
            if (
                any(t in label for t in self.INSTOCK_TEXTS)
                or 'btn--cart' in classes
                or 'btn-cart' in classes
                or 'tocart' in classes
            ):
                return 'in_stock'
        return None

    def _admin_chat_ids(self) -> Set[str]:
        """Лише ADMIN_CHAT_ID: технічні попередження не повинні потрапляти в канали підписників."""
        admin = os.getenv('ADMIN_CHAT_ID') or settings.ADMIN_CHAT_ID
        return {str(admin)} if admin else set()

    def _abort_run(self, reason: str, dry_run: bool = False) -> None:
        """Стан НЕ зберігаємо, підписникам нічого не шлемо, адміну одне повідомлення на 3 год."""
        logger.error(f"🛑 Запуск перервано: {reason}")
        self._notify_admin(reason, dry_run=dry_run)

    def _notify_admin(self, reason: str, dry_run: bool = False) -> None:
        admins = self._admin_chat_ids()
        if not admins:
            logger.warning("ADMIN_CHAT_ID не задано: попередження про збій нікому не піде, лише в лог")
        flag = self._runtime_path('last_alert.txt')
        if not dry_run and admins:
            if not (os.path.exists(flag) and time.time() - os.path.getmtime(flag) < 3 * 3600):
                try:
                    sent = self.telegram.send_telegram_message(
                        f"⚠️ NKON-інформер: {reason}",
                        chat_ids=admins,
                        parse_mode=None,
                    )
                    if sent:
                        flag = self._runtime_path('last_alert.txt', ensure_dir=True)
                        with open(flag, 'w', encoding='utf-8') as f:
                            f.write(datetime.now().isoformat())
                    else:
                        logger.warning("Alert адміну не доставлено — last_alert.txt не оновлюємо")
                except Exception as exc:
                    logger.warning(f"Не вдалося надіслати alert адміну: {exc}")

    def _sanity_ok(self, products: List[Dict], dry_run: bool = False) -> bool:
        """Запобіжник проти порожнього стану та хибної розсилки."""
        raw = getattr(self, 'last_raw_item_count', 0)
        has_empty_notice = getattr(self, 'last_catalog_has_empty_notice', False)

        # 0 карток БЕЗ явного повідомлення Magento про порожній фільтр = зламалась верстка або заглушка
        if raw == 0 and not has_empty_notice:
            self._abort_run(
                "На сторінці 0 карток товарів: змінилась верстка або сайт віддав заглушку",
                dry_run=dry_run,
            )
            return False

        counter_file = self._runtime_path('empty_runs.txt')
        prev_n_items = len(self.previous_state)
        sudden_drop = prev_n_items >= 5 and len(products) < prev_n_items * 0.3
        if (not products and prev_n_items >= 3) or sudden_drop:
            try:
                prev_n = int(open(counter_file, 'r', encoding='utf-8').read().strip() or 0) if os.path.exists(counter_file) else 0
            except Exception:
                prev_n = 0
            n = prev_n + 1
            if not dry_run:
                counter_file = self._runtime_path('empty_runs.txt', ensure_dir=True)
                with open(counter_file, 'w', encoding='utf-8') as f:
                    f.write(str(n))
            if n < 3:
                self._abort_run(
                    f"{raw} карток, у наявності {len(products)} (було {prev_n_items}), спроба {n}/3",
                    dry_run=dry_run,
                )
                return False
        elif not dry_run and os.path.exists(counter_file):
            try:
                os.remove(counter_file)
            except OSError:
                pass
        return True
    
    def detect_changes(self, current_products: List[Dict]) -> Dict:
        """
        Виявлення змін між поточним та попереднім станом
        
        Args:
            current_products: Список поточних товарів
            
        Returns:
            Словник зі змінами
        """
        current_state = {f"{p['link']}_{p.get('capacity', '0')}": p for p in current_products}
        
        new_items = []
        removed_items = []
        price_changes = []
        status_changes = []
        
        # Ініціалізуємо список тихо видалених з поточного стану класу
        quietly_removed = self.quietly_removed.copy()
        
        for link, product in current_state.items():
            # Перевірка наявності в попередньому стані
            prev_products = self.previous_state
            if link not in prev_products:
                # is_first_run is not defined here, assuming it's meant to be `True` if previous_state is empty
                is_first_run = not bool(prev_products)
                if not is_first_run:
                    real_stock = product.get('real_stock')
                    # Перевіряємо, чи був він раніше тихо видалений
                    was_quietly_removed = link in quietly_removed
                    
                    if real_stock is not None and real_stock <= settings.SMALL_RESTOCK_THRESHOLD:
                        product['small_stock_notified'] = True
                        if was_quietly_removed:
                            logger.info(f"🔕 Ігноруємо ПОВТОРНУ появу товару після зникнення (залишок {real_stock} <= {settings.SMALL_RESTOCK_THRESHOLD} шт): {product['name']}")
                        else:
                            logger.info(f"🔔 Новий товар з малим залишком ({real_stock} <= {settings.SMALL_RESTOCK_THRESHOLD} шт): {product['name']}")
                            new_items.append(product)
                    else:
                        new_items.append(product)
                        # Якщо товару багато, він виходить з тихого режиму
                        if was_quietly_removed:
                            logger.info(f"📈 Товар {product['name']} повернувся з ВЕЛИКИМ залишком ({real_stock}), скидаємо тихий режим.")
                            quietly_removed.pop(link, None)
            else:
                old_product = prev_products[link]
                
                # Перенесення прапорця
                if 'small_stock_notified' in old_product:
                    product['small_stock_notified'] = old_product['small_stock_notified']
                
                # Скидання прапорця, якщо залишок перевищив поріг
                real_stock = product.get('real_stock')
                if real_stock is not None and real_stock > settings.SMALL_RESTOCK_THRESHOLD:
                    product.pop('small_stock_notified', None)
                    # Також про всяк випадок прибираємо з тихого списку
                    quietly_removed.pop(link, None)
                
                # Зміни цін
                old_price_val = old_product.get('price_value')
                new_price_val = product.get('price_value')
                
                # Порівнюємо number values якщо є, інакше рядки
                changed = False
                if old_price_val is not None and new_price_val is not None:
                    if old_price_val != new_price_val:
                        changed = True
                elif product['price'] != old_product['price']:
                    changed = True
                    
                if changed:
                    price_changes.append({
                        'name': product['name'],
                        'capacity': product['capacity'],
                        'link': product['link'],
                        'old_price': old_product.get('price', 'N/A'),
                        'new_price': product.get('price', 'N/A'),
                        'old_price_value': old_price_val,
                        'new_price_value': new_price_val
                    })
                
                # Зміни статусу або дати доставки
                status_changed = product['stock_status'] != old_product['stock_status']
                date_changed = product.get('delivery_date') != old_product.get('delivery_date')
                
                if status_changed or date_changed:
                    real_stock = product.get('real_stock')
                    # Якщо статус змінився на in_stock або preorder і кількість <= порогу, ігноруємо цю подію
                    is_restock = status_changed and product['stock_status'] in ['in_stock', 'preorder']
                    
                    should_notify = True
                    if is_restock and real_stock is not None and real_stock <= settings.SMALL_RESTOCK_THRESHOLD:
                        if product.get('small_stock_notified'):
                            should_notify = False
                            logger.info(f"🔕 Ігноруємо ПОВТОРНУ появу товару ({product['stock_status']}, залишок {real_stock} <= {settings.SMALL_RESTOCK_THRESHOLD} шт): {product['name']}")
                        else:
                            product['small_stock_notified'] = True
                            logger.info(f"🔔 ПЕРША поява товару з малим залишком ({product['stock_status']}, залишок {real_stock} <= {settings.SMALL_RESTOCK_THRESHOLD} шт): {product['name']}")
                            
                    if should_notify:
                        status_changes.append({
                            'name': product['name'],
                            'capacity': product['capacity'],
                            'link': product['link'],
                            'price': product['price'],
                            'old_status': old_product['stock_status'],
                            'new_status': product['stock_status'],
                            'old_date': old_product.get('delivery_date'),
                            'new_date': product.get('delivery_date')
                        })
        
        # Пошук видалених товарів
        prev_products = self.previous_state
        for link, product in prev_products.items():
            if link not in current_state:
                # Якщо товар мав ознаку малого залишку, відмічаємо його як тихо видалений
                if product.get('small_stock_notified'):
                    logger.info(f"🔕 Тихо видаляємо товар, що мав малим залишок: {product['name']}")
                    quietly_removed[link] = True
                else:
                    removed_items.append(product)
                    # Якщо зникла велика партія - забуваємо про тихий режим для цього посилання
                    quietly_removed.pop(link, None)
                    
        return {
            'new': new_items,
            'removed': removed_items,
            'price_changes': price_changes,
            'status_changes': status_changes,
            'current': current_products,
            'quietly_removed': quietly_removed
        }
    

    def _build_frozen_previous_snapshot(self, rec_products: List[Dict], rec_min_ah: int) -> Dict:
        """
        Формує знімок попереднього стану (без секцій змін) для фіксації дельт залишків
        у старому повідомленні last_nc_id перед відправкою нового повідомлення про зміни.
        """
        current_by_key = {f"{p['link']}_{p.get('capacity', '0')}": p for p in rec_products}
        frozen_items = []
        for key, prev_prod in self.previous_state.items():
            if not isinstance(prev_prod, dict):
                continue
            if (prev_prod.get('capacity') or 0) < rec_min_ah:
                continue
            item_copy = copy.deepcopy(prev_prod)
            curr_prod = current_by_key.get(key)
            if curr_prod is not None and curr_prod.get('real_stock') is not None:
                item_copy['real_stock'] = curr_prod['real_stock']
            frozen_items.append(item_copy)
        return {
            'new': [],
            'removed': [],
            'price_changes': [],
            'status_changes': [],
            'current': frozen_items,
        }

    def run(self, dry_run: bool = False, force_notify: bool = False, no_db: bool = False, no_fetch: bool = False, no_graphs: bool = False, force_stock: bool = False, reanchor: bool = False):
        """
        Основний цикл моніторингу
        
        Args:
            dry_run: Якщо True, не відправляти Telegram повідомлення
            force_notify: Примусова нотифікація зі звуком
            no_db: Якщо True, не записувати в БД
            no_fetch: Якщо True, використовувати останній стан замість парсингу
        """
        logger.info("=" * 60)
        logger.info(f"Запуск моніторингу NKON (Фаза 5: {len(settings.RECIPIENTS)} отримувачів)")
        if no_fetch:
            logger.info("🟢 Режим BEЗ ПАРСИНГУ: використання останнього стану зі state.json")
        logger.info("=" * 60)
        
        # --- Aggregation Logic (Розрахунок мінімальних вимог для скрапера) ---
        effective_min_ah = settings.MIN_CAPACITY_AH
        effective_fetch_dates = settings.FETCH_DELIVERY_DATES
        effective_fetch_stock = settings.FETCH_REAL_STOCK
        
        if settings.RECIPIENTS:
            # Скрапер бере найменшу ємність серед усіх отримувачів, щоб зібрати всі потрібні дані
            effective_min_ah = min([r.get('min_capacity_ah', settings.MIN_CAPACITY_AH) for r in settings.RECIPIENTS])
            # Глибокий збір (дати/залишки) запускається, якщо хоча б один отримувач його потребує
            effective_fetch_dates = any([r.get('fetch_delivery_dates', settings.FETCH_DELIVERY_DATES) for r in settings.RECIPIENTS])
            effective_fetch_stock = any([r.get('fetch_real_stock', settings.FETCH_REAL_STOCK) for r in settings.RECIPIENTS])
        if force_stock:
            effective_fetch_stock = True

        self._driver = None
        self._driver_error = None
        self._active_proxy = None
        self._active_proxy_display = None
        products = []
        try:
            if not no_fetch:
                try:
                    proxy_url, proxy_display, proxy_failures = resolve_run_proxy(persist_last=not dry_run)
                except ProxyConfigError as cfg_err:
                    for err_line in cfg_err.errors:
                        logger.error(f"❌ {err_line}")
                    self._abort_run(
                        f"Помилка синтаксису у файлі проксі ({cfg_err.file_path}): {'; '.join(cfg_err.errors[:5])}",
                        dry_run=dry_run,
                    )
                    raise

                if proxy_url is None and proxy_failures:
                    logger.warning(
                        f"⚠️ Усі перевірені проксі ({len(proxy_failures)}) не відповідають — працюємо без проксі (напряму)."
                    )
                    self._notify_admin(
                        f"Усі перевірені проксі ({len(proxy_failures)}) не відповідають, працюємо без проксі: "
                        f"{'; '.join(proxy_failures[:4])}",
                        dry_run=dry_run,
                    )
                self._active_proxy = proxy_url
                self._active_proxy_display = proxy_display

            self.fetcher = build_fetcher(
                self._get_driver,
                wait_class='product-item',
                proxy=self._active_proxy,
            )
            if not no_fetch:
                # Завантаження сторінок з пагінацією (HTTP-first, Selenium лише fallback)
                url = settings.NKON_URL
                
                current_url = url
                page_num = 1
                max_pages = 5
                total_raw_items = 0
                
                while current_url and page_num <= max_pages:
                    if page_num > 1:
                        logger.info(f"Перехід до сторінки {page_num}: {current_url}")
                    
                    try:
                        html = self.fetch_page(current_url)
                    except FetchError as fetch_err:
                        self._abort_run(f"Каталог не завантажено: {fetch_err}", dry_run=dry_run)
                        return
                    
                    # Парсинг товарів з поточної сторінки
                    page_products = self.parse_products(html)
                    total_raw_items += self.last_raw_item_count
                    
                    # Попередня фільтрація за ефективною мінімальною ємністю
                    page_products = [p for p in page_products if p['capacity'] >= effective_min_ah]
                    products.extend(page_products)
                    
                    # Пошук наступної сторінки
                    current_url = self._get_next_page_url(html)
                    if current_url:
                        page_num += 1
                    else:
                        break
                
                self.last_raw_item_count = total_raw_items
                if page_num > 1:
                    logger.info(f"Загалом знайдено {len(products)} товарів (>={effective_min_ah}Ah) на {page_num} сторінках")

                if not self._sanity_ok(products, dry_run=dry_run):
                    return
                
                # Додатково: отримання деталей
                if effective_fetch_dates or effective_fetch_stock:
                    target_items = [p for p in products if p['stock_status'] in ['in_stock', 'preorder']]
                    
                    if target_items:
                        logger.info(f"Збір деталей для {len(target_items)} товарів (Dates={effective_fetch_dates}, Stock={effective_fetch_stock})...")
                        for p in target_items:
                            product_html = None
                            try:
                                page = self.fetcher.get(p['link'], wait_class='ampreorder-observed')
                                product_html = page.html
                            except Exception as fetch_err:
                                logger.warning(f"Не вдалося завантажити сторінку товару {p['link']}: {str(fetch_err).splitlines()[0]}")

                            key = f"{p['link']}_{p.get('capacity', '0')}"
                            old_p = self.previous_state.get(key)

                            # 0. Застереження про пошкодження/недоліки з обов'язкових опцій
                            if product_html:
                                warning = self._extract_product_condition_warning(product_html)
                                if warning:
                                    p['condition_warning'] = warning
                                    logger.info(f"  ⚠️ Виявлено застереження/недоліки ({warning}): {p['name']}")
                            elif old_p and old_p.get('condition_warning'):
                                p['condition_warning'] = old_p['condition_warning']

                            # 1. Дата доставки (з уже завантаженого HTML)
                            if effective_fetch_dates:
                                date = self._fetch_delivery_date_details(p['link'], driver=self._driver, html=product_html)
                                if date:
                                    p['delivery_date'] = date
                                    if p['stock_status'] == 'in_stock':
                                        logger.info(f"  Каталог вказав in_stock, але знайдено дату передзамовлення -> preorder")
                                        p['stock_status'] = 'preorder'
                                else:
                                    key = f"{p['link']}_{p.get('capacity', '0')}"
                                    old_p = self.previous_state.get(key)
                                    if p['stock_status'] == 'preorder' and old_p and old_p.get('stock_status') == 'preorder' and old_p.get('delivery_date'):
                                        p['delivery_date'] = old_p['delivery_date']
                            
                            # 2. Реальний залишок (чистий HTTP через кошик, без Chrome)
                            if effective_fetch_stock and p['stock_status'] in ('preorder', 'in_stock'):
                                key = f"{p['link']}_{p.get('capacity', '0')}"
                                old_p = self.previous_state.get(key)
                                prev_stock = old_p.get('real_stock') if old_p else None
                                
                                stock = self._fetch_real_stock(
                                    p['link'],
                                    prev_stock=prev_stock,
                                    product_html=product_html,
                                    stock_status=p['stock_status'],
                                    prefer_small_probe=bool(p.get('condition_warning')),
                                )
                                if stock is not None:
                                    p['real_stock'] = stock
                                    if stock == 0:
                                        logger.warning(f"  ⚠️ {p.get('capacity')}Ah: 0 шт на складі, статус -> out_of_stock")
                                        p['stock_status'] = 'out_of_stock'
                                else:
                                    # Якщо не вдалося отримати новий, зберігаємо старий (якщо був)
                                    if old_p and old_p.get('real_stock') is not None:
                                        p['real_stock'] = old_p['real_stock']
            else:
                # Режим використання стану без парсингу
                test_state_file = 'test_new_state.json'
                if os.path.exists(test_state_file):
                    try:
                        with open(test_state_file, 'r', encoding='utf-8') as f:
                            test_state = json.load(f)
                            products = copy.deepcopy(list(test_state.get('products', {}).values()))
                        logger.info(f"🟢 Використовуємо ТЕСТОВИЙ стан з {test_state_file}: завантажено {len(products)} товарів")
                    except Exception as e:
                        logger.error(f"❌ Помилка читання {test_state_file}: {e}")
                        products = []
                elif self.previous_state:
                    logger.info(f"📂 test_new_state.json не знайдено. Використовуємо поточний стан (Без змін)")
                    products = copy.deepcopy(list(self.previous_state.values()))
                else:
                    logger.warning("⚠️ Попередній стан порожній, нічого обробляти у режимі --no-fetch")
                    products = []
            
            # Остаточна фільтрація: видаляємо виявлені out_of_stock
            products = [p for p in products if p['stock_status'] in ['in_stock', 'preorder']]
            
            if not products:
                logger.warning("Не знайдено товарів після фільтрації")
                # Навіть якщо товарів немає, ми маємо зберегти стан (пустий)
            
            # --- Per-Recipient Notification Loop ---
            new_last_messages = {}
            active_no_changes = {}
            merged_quietly_removed = None
            last_known_ids = {
                k: int(v)
                for k, v in (self.last_messages.get('_last_known_id') or {}).items()
                if v is not None
            }
            last_update_id = self.last_messages.get('_last_update_id')

            fetched_ids, new_update_id = self.telegram.get_latest_message_ids(
                last_update_id,
                max_pages=1 if dry_run else 10,
            )
            for k, v in fetched_ids.items():
                if v > last_known_ids.get(k, 0):
                    last_known_ids[k] = v
            if not dry_run and new_update_id is not None:
                last_update_id = new_update_id
            
            # Спочатку створюємо загальний список товарів для збереження в state
            current_state = {HistoryDB.generate_key(p): p for p in products}

            # Визначаємо URL головного каналу (з першого реципієнта)
            main_channel_url = settings.RECIPIENTS[0].get('url') if settings.RECIPIENTS else None
            # Збір всіх посилань для футера (всі, крім першого - головного каналу)
            all_footer_links = [
                {'url': r['url'], 'name': r.get('name', 'Чат')}
                for r in settings.RECIPIENTS[1:] if r.get('url')
            ]

            logger.info(f"Початок розсилки для {len(settings.RECIPIENTS)} отримувачів...")
            
            for i, recipient in enumerate(settings.RECIPIENTS):
                chat_id = str(recipient['chat_id'])
                thread_id = recipient.get('thread_id')
                rpt_type = recipient.get('type', 'changes')
                
                # Logic: Smart Header
                header_link = main_channel_url if i > 0 else None
                
                # Footer Links: посилання тільки для головного каналу (i == 0)
                footer_links = all_footer_links if i == 0 else None
                
                # Ключ для відстеження повідомлень: chat_id_threadID щоб уникнути конфліктів у топіках
                msg_key = f"{chat_id}_{thread_id}" if thread_id else chat_id
                
                # Фільтрація товарів конкретно для цього отримувача
                rec_min_ah = recipient.get('min_capacity_ah', settings.MIN_CAPACITY_AH)
                rec_products = [p for p in products if p['capacity'] >= rec_min_ah]
                
                # Оновлюємо лічильники залишків та виявляємо зміни для цього отримувача
                self._update_stock_counters(rec_products, msg_key)
                rec_changes = self.detect_changes(rec_products)
                if merged_quietly_removed is None:
                    merged_quietly_removed = dict(rec_changes.get('quietly_removed', {}))
                else:
                    merged_quietly_removed.update(rec_changes.get('quietly_removed', {}))
                
                # 1. Повні звіти
                if rpt_type == 'full':
                    msg_full = self.telegram.format_telegram_message(rec_changes, include_unchanged=True, is_update=False, msg_key=msg_key, header_link=header_link, footer_links=footer_links, stock_cumulative_diffs=self.stock_cumulative_diffs)
                    if msg_full:
                        sent = self.telegram.send_telegram_message(msg_full, chat_ids={chat_id}, thread_id=thread_id, dry_run=dry_run)
                        if chat_id in sent:
                            new_last_messages[msg_key] = sent[chat_id]
                            last_known_ids[msg_key] = max(last_known_ids.get(msg_key, 0), sent[chat_id])
                
                # 2. Звіти про зміни
                elif rpt_type == 'changes':
                    msg_ch = self.telegram.format_telegram_message(rec_changes, include_unchanged=False, is_update=False, msg_key=msg_key, header_link=header_link, footer_links=footer_links, stock_cumulative_diffs=self.stock_cumulative_diffs)
                    should_notify, reason = self.telegram._should_notify(recipient, bool(msg_ch), self.last_notification_time)
                    if force_notify:
                        should_notify, reason = True, "force-notify"
                    
                    old_nc_msgs = self.last_messages.get('_no_changes', {})
                    last_nc_id = old_nc_msgs.get(msg_key)

                    if msg_ch:
                        # Зафіксувати дельти у старому повідомленні (лише попередні товари, без секцій змін)
                        if last_nc_id and not dry_run:
                            frozen_prev = self._build_frozen_previous_snapshot(rec_products, rec_min_ah)
                            msg_upd = self.telegram.format_telegram_message(frozen_prev, include_unchanged=True, is_update=True, show_stock_diffs=True, msg_key=msg_key, header_link=header_link, footer_links=footer_links, stock_cumulative_diffs=self.stock_cumulative_diffs)
                            if msg_upd:
                                self.telegram.edit_telegram_message(chat_id, last_nc_id, msg_upd)
                        
                        # Скидаємо лічильники ТІЛЬКИ ПІСЛЯ оновлення старого (як контрольна точка)
                        self.stock_cumulative_diffs[msg_key] = {}

                        # Нове повідомлення про зміни
                        logger.info(f"📣 Зміни для {msg_key}: надсилаємо звіт")
                        sent_ch = self.telegram.send_telegram_message(msg_ch, chat_ids={chat_id}, thread_id=thread_id, dry_run=dry_run)
                        if chat_id in sent_ch:
                            last_known_ids[msg_key] = max(last_known_ids.get(msg_key, 0), sent_ch[chat_id])
                        self.last_notification_time = datetime.now()
                        
                        if not dry_run: time.sleep(2)
                        
                        # Новий стан (тихо)
                        no_changes_only = {'new': [], 'removed': [], 'price_changes': [], 'status_changes': [], 'current': rec_changes['current']}
                        msg_ns = self.telegram.format_telegram_message(no_changes_only, include_unchanged=True, is_update=False, show_stock_diffs=False, unchanged_header="Новий стан", msg_key=msg_key, header_link=header_link, footer_links=footer_links, stock_cumulative_diffs=self.stock_cumulative_diffs)
                        sent_st = self.telegram.send_telegram_message(msg_ns, chat_ids={chat_id}, thread_id=thread_id, dry_run=dry_run, disable_notification=True)
                        if chat_id in sent_st:
                            active_no_changes[msg_key] = sent_st[chat_id]
                            last_known_ids[msg_key] = max(last_known_ids.get(msg_key, 0), sent_st[chat_id])
                    
                    elif reason == "heartbeat" or reason == "force-notify":
                        logger.info(f"🔔 Heartbeat/Force для {msg_key}")
                        no_changes_only = {'new': [], 'removed': [], 'price_changes': [], 'status_changes': [], 'current': rec_changes['current']}
                        if last_nc_id and not dry_run:
                            msg_upd = self.telegram.format_telegram_message(no_changes_only, include_unchanged=True, is_update=True, show_stock_diffs=True, msg_key=msg_key, header_link=header_link, footer_links=footer_links, stock_cumulative_diffs=self.stock_cumulative_diffs)
                            self.telegram.edit_telegram_message(chat_id, last_nc_id, msg_upd)
                        
                        self.stock_cumulative_diffs[msg_key] = {}
                        if not dry_run: time.sleep(2)
                        
                        msg_hb = self.telegram.format_telegram_message(no_changes_only, include_unchanged=True, is_update=False, show_stock_diffs=False, unchanged_header="Новий стан", msg_key=msg_key, header_link=header_link, footer_links=footer_links, stock_cumulative_diffs=self.stock_cumulative_diffs)
                        sent_hb = self.telegram.send_telegram_message(msg_hb, chat_ids={chat_id}, thread_id=thread_id, dry_run=dry_run, disable_notification=False)
                        self.last_notification_time = datetime.now()
                        if chat_id in sent_hb:
                            active_no_changes[msg_key] = sent_hb[chat_id]
                            last_known_ids[msg_key] = max(last_known_ids.get(msg_key, 0), sent_hb[chat_id])
                    
                    else:
                        # Без змін - тихо редагувати (або переякорити вниз, якщо повідомлення вже не останнє)
                        msg_upd = self.telegram.format_telegram_message(rec_changes, include_unchanged=True, is_update=True, show_stock_diffs=True, msg_key=msg_key, header_link=header_link, footer_links=footer_links, stock_cumulative_diffs=self.stock_cumulative_diffs)
                        if not msg_upd:
                            if header_link:
                                msg_upd = f'<a href="{html_lib.escape(header_link, quote=True)}">🔋 NKON Monitor</a>\n\n📋 Без змін\n\n🕒 {datetime.now().strftime("%d.%m.%Y %H:%M:%S")}'
                            else:
                                msg_upd = f'🔋 <b>NKON Monitor</b>\n\n📋 Без змін\n\n🕒 {datetime.now().strftime("%d.%m.%Y %H:%M:%S")}'
                            
                            if footer_links:
                                links_list = [
                                    f'<a href="{html_lib.escape(link["url"], quote=True)}">{html_lib.escape(link.get("name", "Чат"))}</a>'
                                    for link in footer_links if link.get('url')
                                ]
                                if links_list:
                                    msg_upd += f"\n\n💬 Обговорення: " + " | ".join(links_list)
                        
                        is_not_last = bool(last_nc_id and (reanchor or last_known_ids.get(msg_key, 0) > int(last_nc_id)))
                        if is_not_last:
                            reason_msg = (
                                "примусовий --reanchor"
                                if reanchor and not (last_known_ids.get(msg_key, 0) > int(last_nc_id))
                                else f"last_known_id={last_known_ids.get(msg_key)}"
                            )
                            logger.info(
                                f"📌 Статусне повідомлення {last_nc_id} переякорюємо вниз в {msg_key} "
                                f"({reason_msg})"
                            )
                            if dry_run:
                                logger.info(
                                    f"[DRY RUN] Надіслали б нове тихе повідомлення 'Без змін' для {msg_key} "
                                    f"та видалили б старе повідомлення {last_nc_id}"
                                )
                            sent_nc = self.telegram.send_telegram_message(
                                msg_upd,
                                chat_ids={chat_id},
                                thread_id=thread_id,
                                dry_run=dry_run,
                                disable_notification=True,
                            )
                            if chat_id in sent_nc and not dry_run:
                                self.telegram.delete_telegram_message(chat_id, int(last_nc_id))
                                active_no_changes[msg_key] = sent_nc[chat_id]
                                last_known_ids[msg_key] = max(last_known_ids.get(msg_key, 0), sent_nc[chat_id])
                            elif not dry_run:
                                active_no_changes[msg_key] = last_nc_id
                        else:
                            success = False
                            if last_nc_id and not dry_run:
                                success = self.telegram.edit_telegram_message(chat_id, last_nc_id, msg_upd)
                                if success:
                                    active_no_changes[msg_key] = last_nc_id
                            
                            if not success:
                                sent_nc = self.telegram.send_telegram_message(msg_upd, chat_ids={chat_id}, thread_id=thread_id, dry_run=dry_run, disable_notification=True)
                                if chat_id in sent_nc:
                                    active_no_changes[msg_key] = sent_nc[chat_id]
                                    last_known_ids[msg_key] = max(last_known_ids.get(msg_key, 0), sent_nc[chat_id])
            
            new_last_messages['_no_changes'] = active_no_changes
            new_last_messages['_last_known_id'] = last_known_ids
            new_last_messages['_last_update_id'] = last_update_id
            
            # Оновлюємо глобальний стан тихо видалених з результатів усіх отримувачів
            if merged_quietly_removed is not None:
                self.quietly_removed = merged_quietly_removed

            # State V2
            state_to_save = {
                'products': current_state,
                'last_messages': new_last_messages,
                'stock_cumulative_diffs': self.stock_cumulative_diffs,
                'last_notification_time': self.last_notification_time.isoformat(),
                'quietly_removed': self.quietly_removed,
                'version': 2
            }
            
            if not dry_run:
                self._save_state(state_to_save)
            else:
                logger.info("🚫 Dry Run: State НЕ оновлено")
            
            # Запис в БД після розсилки (Фаза 5+)
            if not no_db:
                self._save_history_to_db(products)
                
                # Генерація та завантаження графіків історії
                if not no_graphs and settings.GENERATE_GRAPHS and HistoryVisualizer and settings.FTP_HOST and settings.VISUALIZATION_BASE_URL:
                    try:
                        logger.info("Генерація та вивантаження графіків історії...")
                        visualizer = HistoryVisualizer()
                        files = visualizer.generate_htmls(only_changed=True, in_memory=True)
                        if files:
                            visualizer.upload_to_sftp(files)
                        else:
                            logger.info("⏭️ Графіки не змінились — вивантаження по SFTP пропущено.")
                    except Exception as e:
                        logger.error(f"Помилка при обробці графіків візуалізації: {e}")
            else:
                logger.info("🚫 No-DB Run: Запис до БД пропущено")
            
            logger.info("=" * 60)
            logger.info("Моніторинг завершено успішно")
            logger.info("=" * 60)

        except ProxyConfigError:
            raise
        except Exception as e:
            error_msg = f"❌ *КРИТИЧНА ПОМИЛКА МОНІТОРИНГУ*\n\n"
            error_msg += f"Тип: `{type(e).__name__}`\n"
            error_msg += f"Помилка: `{str(e)}`\n"
            error_msg += f"Час: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"
            
            logger.error(f"Критична помилка: {e}", exc_info=True)
            
            # Спроба відправити помилку в Telegram (спочатку ADMIN_CHAT_ID, інакше адмінам з типом 'full')
            if not dry_run:
                try:
                    admin_chats = self._admin_chat_ids() or {str(r['chat_id']) for r in settings.RECIPIENTS if r.get('type') == 'full'}
                    if admin_chats:
                        self.telegram.send_telegram_message(error_msg, chat_ids=admin_chats, parse_mode=None)
                except Exception as send_err:
                    logger.error(f"Не вдалося відправити помилку в Telegram: {send_err}")
            
            raise
        finally:
            if self._driver:
                try:
                    logger.info("Закриття Selenium драйвера...")
                    self._driver.quit()
                except Exception as e:
                    # Ignore harmless WinError 6 on Windows
                    if "WinError 6" not in str(e):
                        logger.warning(f"Note during driver close: {e}")
                finally:
                    self._driver = None


    def announce(self, text: str, dry_run: bool = False, silent: bool = False, force_notify: bool = False) -> None:
        """
        Ручна розсилка оголошення в головний канал і всі підлеглі канали/топіки.
        Не парсить сайт і не змінює products, quietly_removed, stock_cumulative_diffs,
        last_notification_time або БД; оновлює лише last_messages['_last_known_id'] у state.json.
        """
        cleaned_text = (text or '').strip()
        if not cleaned_text:
            logger.error("❌ Текст оголошення порожній. Відправку скасовано.")
            return

        logger.info("=" * 60)
        logger.info(f"📢 Розсилка ручного оголошення для {len(settings.RECIPIENTS)} отримувачів")
        logger.info("=" * 60)

        main_channel_url = settings.RECIPIENTS[0].get('url') if settings.RECIPIENTS else None
        all_footer_links = [
            {'url': r['url'], 'name': r.get('name', 'Чат')}
            for r in settings.RECIPIENTS[1:] if r.get('url')
        ]

        updated_known = False
        for i, recipient in enumerate(settings.RECIPIENTS):
            chat_id = str(recipient['chat_id'])
            thread_id = recipient.get('thread_id')
            msg_key = f"{chat_id}_{thread_id}" if thread_id else chat_id
            header_link = main_channel_url if i > 0 else None
            footer_links = all_footer_links if i == 0 else None

            msg = self.telegram.format_announcement_message(
                cleaned_text,
                header_link=header_link,
                footer_links=footer_links,
            )
            sent = self.telegram.send_telegram_message(
                msg,
                chat_ids={chat_id},
                thread_id=thread_id,
                dry_run=dry_run,
                disable_notification=silent,
                parse_mode="HTML",
                ignore_quiet_hours=force_notify,
            )
            if chat_id in sent:
                last_known = self.last_messages.setdefault('_last_known_id', {})
                last_known[msg_key] = max(int(last_known.get(msg_key, 0)), int(sent[chat_id]))
                updated_known = True
            if not dry_run and i < len(settings.RECIPIENTS) - 1:
                time.sleep(1)

        if not dry_run and updated_known:
            loaded_state = self._load_state()
            if (loaded_state.get('version') or 0) >= 2:
                loaded_last_msgs = loaded_state.get('last_messages')
                if not isinstance(loaded_last_msgs, dict):
                    loaded_last_msgs = {}
                loaded_known = loaded_last_msgs.get('_last_known_id')
                if not isinstance(loaded_known, dict):
                    loaded_known = {}
                for k, v in self.last_messages.get('_last_known_id', {}).items():
                    loaded_known[k] = max(int(loaded_known.get(k, 0)), int(v))
                loaded_last_msgs['_last_known_id'] = loaded_known
                loaded_state['last_messages'] = loaded_last_msgs
                self._save_state(loaded_state)
            elif not loaded_state:
                self._save_state({
                    'products': {},
                    'last_messages': self.last_messages,
                    'stock_cumulative_diffs': {},
                    'last_notification_time': self.last_notification_time.isoformat(),
                    'quietly_removed': {},
                    'version': 2,
                })

        logger.info("✅ Розсилку оголошення завершено.")


def main():
    """Точка входу"""
    parser = argparse.ArgumentParser(description='NKON LiFePO4 Battery Monitor')
    parser.add_argument('--dry-run', action='store_true', 
                        help='Запуск без відправки Telegram повідомлень (для тестування)')
    parser.add_argument('--force-notify', action='store_true',
                        help='Примусова нотифікація зі звуком (для тестування або ігнорування тихого часу для --announce)')
    parser.add_argument('--no-db', action='store_true',
                        help='Не записувати дані в базу даних історії (nkon_history.db)')
    parser.add_argument('--no-fetch', action='store_true',
                        help='Запуск без фактичного парсингу веб-сторінки (використовується останній стан зі state.json)')
    parser.add_argument('--no-graphs', action='store_true',
                        help='Не генерувати графіки історії')
    parser.add_argument('--force-stock', action='store_true',
                        help='Примусово перевіряти реальні залишки через HTTP кошик (ігнорує FETCH_REAL_STOCK=false)')
    parser.add_argument('--announce', type=str, default=None,
                        help='Текст ручного оголошення для розсилки без парсингу та зміни state.json/БД')
    parser.add_argument('--announce-file', type=str, default=None,
                        help='Шлях до UTF-8 файлу з текстом ручного оголошення')
    parser.add_argument('--silent', action='store_true',
                        help='Надіслати ручне оголошення без звуку')
    parser.add_argument('--reanchor', action='store_true',
                        help='Примусово переякорити статусні повідомлення "Без змін" у кінець чату (видалити старе і надіслати нове)')
    parser.add_argument('--check-proxies', action='store_true',
                        help='Перевірити синтаксис і працездатність усіх активних проксі з PROXY_LIST_FILE без зміни state.json')
    parser.add_argument('--no-stdout-log', action='store_true',
                        help='Вимкнути дублювання INFO-логів у stdout (писати лише в nkon_monitor.log)')
    
    args = parser.parse_args()

    if args.no_stdout_log or not getattr(settings, 'LOG_TO_STDOUT', True):
        disable_stdout_logging()

    if args.check_proxies:
        proxy_file = getattr(settings, 'PROXY_LIST_FILE', 'proxies.txt')
        if not proxy_file or not os.path.exists(proxy_file):
            print(f"Файл проксі не знайдено: {proxy_file}")
            print("Скопіюйте proxies.example.txt -> proxies.txt та додайте адреси.")
            sys.exit(0)
        try:
            entries = load_proxy_file(
                proxy_file,
                default_user=getattr(settings, 'PROXY_USER', ''),
                default_pass=getattr(settings, 'PROXY_PASS', ''),
            )
        except ProxyConfigError as cfg_err:
            print(f"❌ Помилка синтаксису у {cfg_err.file_path}:")
            for err_line in cfg_err.errors:
                print(f"  - {err_line}")
            sys.exit(2)

        if not entries:
            print(f"ℹ️ У {proxy_file} немає активних проксі (усі рядки закоментовані або файл порожній).")
            sys.exit(0)

        print(f"Перевірка {len(entries)} активних проксі з {proxy_file} (URL: {settings.PROXY_CHECK_URL}, timeout: {settings.PROXY_CHECK_TIMEOUT}s)...")
        ok_count = 0
        for entry in entries:
            t0 = time.monotonic()
            ok, detail = check_proxy(entry)
            elapsed = time.monotonic() - t0
            mark = "OK  " if ok else "FAIL"
            if ok:
                ok_count += 1
            print(f"  [{mark}] {entry.display} ({elapsed:.2f}s) - {detail}")
        print(f"\nПідсумок: {ok_count}/{len(entries)} працюють.")
        sys.exit(0 if ok_count > 0 else 1)
    
    monitor = NkonMonitor()

    if args.announce is not None or args.announce_file is not None:
        if args.announce_file is not None:
            with open(args.announce_file, 'r', encoding='utf-8') as f:
                announce_text = f.read()
        else:
            announce_text = args.announce
        monitor.announce(
            announce_text,
            dry_run=args.dry_run,
            silent=args.silent,
            force_notify=args.force_notify,
        )
        return

    try:
        monitor.run(dry_run=args.dry_run, force_notify=args.force_notify, no_db=args.no_db, no_fetch=args.no_fetch, no_graphs=args.no_graphs, force_stock=args.force_stock, reanchor=args.reanchor)
    except ProxyConfigError:
        sys.exit(2)


if __name__ == '__main__':
    main()
