import os
import json
from datetime import time
from typing import List, Dict, Any

# Force reload of .env to ensure fresh data
try:
    from dotenv import load_dotenv
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
    load_dotenv(dotenv_path=env_path, override=True)
except ImportError:
    pass

# --- Global Settings ---
NKON_URL = os.getenv('NKON_URL', 'https://www.nkon.nl/ua/rechargeable/lifepo4/prismatisch.html')
TELEGRAM_BOT_TOKEN = os.getenv('TELEGRAM_BOT_TOKEN')
MIN_CAPACITY_AH = int(os.getenv('MIN_CAPACITY_AH', 200))
PRICE_ALERT_THRESHOLD = int(os.getenv('PRICE_ALERT_THRESHOLD', 5))
FETCH_DELIVERY_DATES = os.getenv('FETCH_DELIVERY_DATES', 'true').lower() == 'true'
FETCH_REAL_STOCK = os.getenv('FETCH_REAL_STOCK', 'true').lower() == 'true'
RESTOCK_THRESHOLD = int(os.getenv('RESTOCK_THRESHOLD', 100))
SMALL_RESTOCK_THRESHOLD = int(os.getenv('SMALL_RESTOCK_THRESHOLD', 16))
DETAIL_FETCH_DELAY = float(os.getenv('DETAIL_FETCH_DELAY', 2.0))
CART_PROBE_DELAY_MIN = float(os.getenv('CART_PROBE_DELAY_MIN', 1.5))
CART_PROBE_DELAY_MAX = float(os.getenv('CART_PROBE_DELAY_MAX', 3.2))
PROXY_HOST = os.getenv('PROXY_HOST', '')
PROXY_PORT = os.getenv('PROXY_PORT', '')
PROXY_USER = os.getenv('PROXY_USER', '')
PROXY_PASS = os.getenv('PROXY_PASS', '')
def _default_runtime_dir() -> str:
    if os.name == 'posix' and os.path.isdir('/dev/shm') and os.access('/dev/shm', os.W_OK):
        return '/dev/shm/nkon-informer'
    return '.'


RUNTIME_DIR = os.getenv('RUNTIME_DIR', '').strip() or _default_runtime_dir()
LOG_TO_STDOUT = os.getenv('LOG_TO_STDOUT', 'true').lower() == 'true'

PROXY_LIST_FILE = os.getenv('PROXY_LIST_FILE', 'proxies.txt').strip()
PROXY_LAST_FILE = os.getenv('PROXY_LAST_FILE', '').strip() or os.path.join(RUNTIME_DIR, 'last_proxy.txt')
PROXY_MAX_RETRIES = int(os.getenv('PROXY_MAX_RETRIES', 3))
PROXY_CHECK_URL = os.getenv('PROXY_CHECK_URL', 'https://www.nkon.nl/robots.txt').strip()
PROXY_CHECK_TIMEOUT = float(os.getenv('PROXY_CHECK_TIMEOUT', 8.0))
CHROME_PROXY_SERVER = os.getenv('CHROME_PROXY_SERVER', '')
NKON_TRANSPORT_CHAIN = os.getenv('NKON_TRANSPORT_CHAIN', 'curl_cffi,curl,selenium')
ADMIN_CHAT_ID = os.getenv('ADMIN_CHAT_ID', '')

# --- Quiet Mode (Global Defaults) ---
QUIET_HOURS_START = int(os.getenv('QUIET_HOURS_START', 21))
QUIET_HOURS_END = int(os.getenv('QUIET_HOURS_END', 8))

# --- Visualization ---
FTP_HOST = os.getenv('FTP_HOST', '')
FTP_USER = os.getenv('FTP_USER', '')
FTP_PASS = os.getenv('FTP_PASS', '')
FTP_DIR = os.getenv('FTP_DIR', '/')
VISUALIZATION_BASE_URL = os.getenv('VISUALIZATION_BASE_URL', '')
GENERATE_GRAPHS = os.getenv('GENERATE_GRAPHS', 'true').lower() == 'true'
TELEGRAPH_ACCESS_TOKEN = os.getenv('TELEGRAPH_ACCESS_TOKEN', '')
STOCK_GRAPH_START_DATE = os.getenv('STOCK_GRAPH_START_DATE', '2026-12-23').strip()
STOCK_GRAPH_WINDOW_DAYS = int(os.getenv('STOCK_GRAPH_WINDOW_DAYS', 90))

# --- Statcounter Analytics ---
STATCOUNTER_PROJECT = os.getenv('STATCOUNTER_PROJECT', '')
STATCOUNTER_SECURITY = os.getenv('STATCOUNTER_SECURITY', '')

# --- Recipients Configuration ---
raw_config = os.getenv('TELEGRAM_CONFIG_JSON', '[]')
RECIPIENTS: List[Dict[str, Any]] = []

try:
    RECIPIENTS = json.loads(raw_config)
except json.JSONDecodeError:
    # Use empty list if JSON is invalid to prevent crash
    print(f"❌ Error parsing TELEGRAM_CONFIG_JSON: {raw_config}")
    RECIPIENTS = []

# --- Smart Heartbeat ---
DEFAULT_HEARTBEAT_INTERVAL = int(os.getenv('DEFAULT_HEARTBEAT_INTERVAL', 24))
_hb_times = os.getenv('HEARTBEAT_TIMES', '8:00').split(',')
HEARTBEAT_TIMES = []
for t in _hb_times:
    try:
        # Support both 8:00 and 08:00
        parts = t.strip().split(':')
        if len(parts) == 2:
            H, M = map(int, parts)
            HEARTBEAT_TIMES.append(time(hour=H, minute=M))
    except (ValueError, TypeError):
        pass
