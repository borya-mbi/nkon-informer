import io
import sqlite3
import json
import logging
import os
import hashlib
import time
from datetime import datetime, timedelta
from typing import Dict, Optional
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import settings
from db_manager import HistoryDB

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="uk">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>NKON History - {product_name}</title>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;800&display=swap" rel="stylesheet">
    <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
    <script src="https://cdn.jsdelivr.net/npm/chartjs-adapter-date-fns"></script>
    <style>
        body {
            font-family: 'Inter', sans-serif;
            background-color: #0f172a;
            color: #f8fafc;
            margin: 0;
            padding: 20px;
            display: flex;
            flex-direction: column;
            align-items: center;
        }
        .container {
            max-width: 1200px;
            width: 100%;
        }
        .header {
            text-align: center;
            margin-bottom: 30px;
        }
        h1 {
            color: #3b82f6;
            font-size: 1.5rem;
            margin-bottom: 5px;
        }
        .product-link {
            color: #60a5fa;
            text-decoration: none;
            word-break: break-all;
        }
        .product-link:hover { text-decoration: underline; }
        
        .card {
            background: rgba(30, 41, 59, 0.7);
            backdrop-filter: blur(12px);
            border: 1px solid rgba(255, 255, 255, 0.1);
            border-radius: 16px;
            padding: 20px;
            margin-bottom: 24px;
            box-shadow: 0 4px 6px -1px rgba(0, 0, 0, 0.1), 0 2px 4px -1px rgba(0, 0, 0, 0.06);
        }
        .stats-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
            gap: 15px;
            margin-bottom: 20px;
        }
        .stat-box {
            background: rgba(15, 23, 42, 0.5);
            border-radius: 12px;
            padding: 15px;
            text-align: center;
            border: 1px solid rgba(255,255,255,0.05);
        }
        .stat-value {
            font-size: 1.8rem;
            font-weight: 800;
            color: #f8fafc;
        }
        .stat-label {
            font-size: 0.85rem;
            color: #94a3b8;
            text-transform: uppercase;
            letter-spacing: 0.05em;
            margin-top: 5px;
        }
        .chart-container {
            position: relative;
            height: 350px;
            width: 100%;
        }
        .card-header {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            justify-content: space-between;
            gap: 12px;
            margin-bottom: 14px;
        }
        .card-title-group {
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: 10px;
        }
        .card-title-group h3 {
            margin: 0;
            color: #cbd5e1;
            font-weight: 600;
        }
        .period-badge {
            font-size: 0.78rem;
            color: #94a3b8;
            background: rgba(15, 23, 42, 0.6);
            border: 1px solid rgba(255, 255, 255, 0.08);
            border-radius: 999px;
            padding: 3px 10px;
        }
        .range-pills {
            display: flex;
            flex-wrap: wrap;
            gap: 6px;
        }
        .range-pill {
            appearance: none;
            border: 1px solid rgba(255, 255, 255, 0.12);
            background: rgba(15, 23, 42, 0.55);
            color: #94a3b8;
            font-family: inherit;
            font-size: 0.8rem;
            font-weight: 600;
            padding: 5px 12px;
            border-radius: 999px;
            cursor: pointer;
            transition: all 0.15s ease;
        }
        .range-pill:hover {
            color: #f8fafc;
            border-color: rgba(59, 130, 246, 0.5);
        }
        .range-pill.active {
            background: rgba(59, 130, 246, 0.22);
            border-color: #3b82f6;
            color: #e2e8f0;
        }
        .insights-strip {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
            gap: 10px;
            margin-bottom: 16px;
        }
        .insight-pill {
            background: rgba(15, 23, 42, 0.5);
            border: 1px solid rgba(255, 255, 255, 0.06);
            border-radius: 10px;
            padding: 10px 12px;
        }
        .insight-label {
            font-size: 0.72rem;
            color: #94a3b8;
            text-transform: uppercase;
            letter-spacing: 0.04em;
        }
        .insight-value {
            font-size: 1.05rem;
            font-weight: 700;
            color: #f8fafc;
            margin-top: 3px;
        }
        .insight-neg { color: #f87171; }
        .insight-pos { color: #10b981; }
        .insight-muted { color: #94a3b8; }
        .empty-state {
            display: none;
            align-items: center;
            justify-content: center;
            text-align: center;
            min-height: 220px;
            color: #94a3b8;
            font-size: 0.95rem;
            background: rgba(15, 23, 42, 0.35);
            border: 1px dashed rgba(255, 255, 255, 0.12);
            border-radius: 12px;
            padding: 20px;
        }
        @media (max-width: 768px) {
            .chart-container { height: 250px; }
            h1 { font-size: 1.2rem; }
            .stat-value { font-size: 1.4rem; }
        }
    </style>
</head>
<body>
    <div class="container">
        <div class="header">
            <h1><a href="{product_url}" target="_blank" class="product-link">{product_name}</a></h1>
            <p style="color:#94a3b8; font-size:0.9rem;">Останні зміни: {last_updated}</p>
        </div>
        
        <div class="stats-grid">
            <div class="stat-box">
                <div class="stat-value" id="current-price">€ --</div>
                <div class="stat-label">Ціна</div>
            </div>
            <div class="stat-box">
                <div class="stat-value" id="current-stock" style="color: #10b981;">--</div>
                <div class="stat-label">В наявності</div>
            </div>
            <div class="stat-box">
                <div class="stat-value" id="current-preorder" style="color: #f59e0b;">--</div>
                <div class="stat-label">У дорозі</div>
            </div>
        </div>

        <div class="card">
            <div class="card-header">
                <div class="card-title-group">
                    <h3>Наявність (шт)</h3>
                    <span class="period-badge" id="stock-period-label">Вікно: 3 міс</span>
                </div>
                <div class="range-pills" id="stock-range-pills">
                    <button type="button" class="range-pill" data-days="1">1д</button>
                    <button type="button" class="range-pill" data-days="3">3д</button>
                    <button type="button" class="range-pill" data-days="7">7д</button>
                    <button type="button" class="range-pill" data-days="30">30д</button>
                    <button type="button" class="range-pill active" data-days="90">3 міс</button>
                </div>
            </div>
            <div class="insights-strip" id="stock-insights">
                <div class="insight-pill">
                    <div class="insight-label">Зміна за період</div>
                    <div class="insight-value insight-muted" id="insight-delta">—</div>
                </div>
                <div class="insight-pill">
                    <div class="insight-label">Мін / Макс</div>
                    <div class="insight-value" id="insight-minmax">—</div>
                </div>
                <div class="insight-pill">
                    <div class="insight-label">Темп продажів</div>
                    <div class="insight-value insight-muted" id="insight-rate">—</div>
                </div>
            </div>
            <div class="chart-container" id="stock-chart-wrap">
                <canvas id="stockChart"></canvas>
            </div>
            <div class="empty-state" id="stock-empty">
                Немає даних про залишки за вибраний період
            </div>
        </div>

        <div class="card">
            <h3 style="margin-top:0; color:#cbd5e1; font-weight:600;">Історія Ціни (€)</h3>
            <div class="chart-container">
                <canvas id="priceChart"></canvas>
            </div>
        </div>
    </div>

    <script>
        const dashboardData = {__DATA__};
        const fmtNum = (n) => Math.round(n).toLocaleString('uk-UA');
        const fmtDate = (iso) => {
            const d = new Date(iso);
            if (isNaN(d.getTime())) return '';
            const dd = String(d.getDate()).padStart(2, '0');
            const mm = String(d.getMonth() + 1).padStart(2, '0');
            const yyyy = d.getFullYear();
            return `${dd}.${mm}.${yyyy}`;
        };
        const fmtDateTime = (iso) => {
            const d = new Date(iso);
            if (isNaN(d.getTime())) return '';
            const dd = String(d.getDate()).padStart(2, '0');
            const mm = String(d.getMonth() + 1).padStart(2, '0');
            const hh = String(d.getHours()).padStart(2, '0');
            const mi = String(d.getMinutes()).padStart(2, '0');
            return `${dd}.${mm} ${hh}:${mi}`;
        };
        const toLocalIso = (ms) => {
            const d = new Date(ms);
            const pad = (v) => String(v).padStart(2, '0');
            return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
        };
        const stockTotal = (p) => (p.in_stock || 0) + (p.preorder || 0);

        // Update stats
        if (dashboardData.price_history.length > 0) {
            const lastPrice = dashboardData.price_history[dashboardData.price_history.length - 1].y;
            document.getElementById('current-price').innerText = '€' + lastPrice.toFixed(2);
        }
        if (dashboardData.stock_history.length > 0) {
            const lastStock = dashboardData.stock_history[dashboardData.stock_history.length - 1];
            document.getElementById('current-stock').innerText = fmtNum(lastStock.in_stock || 0);
            document.getElementById('current-preorder').innerText = fmtNum(lastStock.preorder || 0);
        }

        // Common Chart Defaults
        Chart.defaults.color = '#94a3b8';
        Chart.defaults.font.family = "'Inter', sans-serif";

        // Stock Chart (Stacked Area with Range Selector & Insights)
        let stockChartInstance = null;
        const rangeLabels = { 1: '1д', 3: '3д', 7: '7д', 30: '30д', 90: '3 міс' };
        const stockHistoryAll = dashboardData.stock_history || [];
        const stockMeta = dashboardData.stock_meta || {};

        function filterStockByDays(points, rangeDays) {
            if (!points.length) return [];
            const lastTs = new Date(points[points.length - 1].x).getTime();
            const cutoffTs = lastTs - rangeDays * 86400000;
            const visible = [];
            let carry = null;
            for (const p of points) {
                const ts = new Date(p.x).getTime();
                if (ts < cutoffTs) {
                    carry = p;
                } else {
                    visible.push(p);
                }
            }
            if (carry) {
                const cutoffIso = toLocalIso(cutoffTs);
                if (!visible.length || new Date(visible[0].x).getTime() > cutoffTs) {
                    visible.unshift({
                        x: cutoffIso,
                        in_stock: carry.in_stock || 0,
                        preorder: carry.preorder || 0
                    });
                }
            }
            return visible;
        }

        function updateStockInsights(points, rangeDays) {
            const deltaEl = document.getElementById('insight-delta');
            const minMaxEl = document.getElementById('insight-minmax');
            const rateEl = document.getElementById('insight-rate');
            const periodEl = document.getElementById('stock-period-label');

            const labelPrefix = rangeLabels[rangeDays] || `${rangeDays}д`;
            const startIso = points.length ? points[0].x : stockMeta.effective_start;
            const startText = startIso ? (rangeDays <= 3 ? fmtDateTime(startIso) : fmtDate(startIso)) : '';
            periodEl.innerText = startText ? `Вікно: ${labelPrefix} · з ${startText}` : `Вікно: ${labelPrefix}`;

            if (!points.length) {
                deltaEl.innerText = '—';
                deltaEl.className = 'insight-value insight-muted';
                minMaxEl.innerText = '—';
                rateEl.innerText = '—';
                rateEl.className = 'insight-value insight-muted';
                return;
            }

            const totals = points.map(stockTotal);
            const firstTotal = totals[0];
            const lastTotal = totals[totals.length - 1];
            const netDelta = lastTotal - firstTotal;
            const minTotal = Math.min(...totals);
            const maxTotal = Math.max(...totals);

            if (netDelta < 0) {
                deltaEl.innerText = `${fmtNum(netDelta)} шт`;
                deltaEl.className = 'insight-value insight-neg';
            } else if (netDelta > 0) {
                deltaEl.innerText = `+${fmtNum(netDelta)} шт`;
                deltaEl.className = 'insight-value insight-pos';
            } else {
                deltaEl.innerText = '0 шт';
                deltaEl.className = 'insight-value insight-muted';
            }

            minMaxEl.innerText = minTotal === maxTotal
                ? `${fmtNum(minTotal)} шт`
                : `${fmtNum(minTotal)} – ${fmtNum(maxTotal)} шт`;

            let soldTotal = 0;
            for (let i = 1; i < totals.length; i++) {
                if (totals[i] < totals[i - 1]) {
                    soldTotal += totals[i - 1] - totals[i];
                }
            }
            const firstTs = new Date(points[0].x).getTime();
            const lastTs = new Date(points[points.length - 1].x).getTime();
            const spanMs = Math.max(0, lastTs - firstTs);
            if (soldTotal > 0 && spanMs >= 3600000) {
                if (spanMs >= 86400000) {
                    const perDay = soldTotal / (spanMs / 86400000);
                    rateEl.innerText = `~${fmtNum(perDay)} шт/день`;
                } else {
                    const perHour = soldTotal / (spanMs / 3600000);
                    rateEl.innerText = `~${fmtNum(perHour)} шт/год`;
                }
                rateEl.className = 'insight-value insight-neg';
            } else {
                rateEl.innerText = '—';
                rateEl.className = 'insight-value insight-muted';
            }
        }

        function renderStockChart(rangeDays) {
            const chartWrap = document.getElementById('stock-chart-wrap');
            const emptyEl = document.getElementById('stock-empty');
            const insightsEl = document.getElementById('stock-insights');
            const pillsEl = document.getElementById('stock-range-pills');

            if (!stockHistoryAll.length) {
                chartWrap.style.display = 'none';
                insightsEl.style.display = 'none';
                pillsEl.style.display = 'none';
                emptyEl.style.display = 'flex';
                updateStockInsights([], rangeDays);
                return;
            }

            const filtered = filterStockByDays(stockHistoryAll, rangeDays);
            updateStockInsights(filtered, rangeDays);

            if (!filtered.length) {
                chartWrap.style.display = 'none';
                emptyEl.style.display = 'flex';
                return;
            }

            chartWrap.style.display = 'block';
            emptyEl.style.display = 'none';

            const pointRadius = filtered.length <= 30 ? 3 : 0;
            const ctxStock = document.getElementById('stockChart').getContext('2d');
            if (stockChartInstance) {
                stockChartInstance.destroy();
            }

            stockChartInstance = new Chart(ctxStock, {
                type: 'line',
                data: {
                    datasets: [
                        {
                            label: 'В наявності',
                            data: filtered.map(d => ({ x: d.x, y: d.in_stock || 0 })),
                            borderColor: '#10b981',
                            backgroundColor: 'rgba(16, 185, 129, 0.2)',
                            fill: true,
                            stepped: true,
                            borderWidth: 2,
                            pointRadius: pointRadius,
                            pointHoverRadius: 5
                        },
                        {
                            label: 'Передзамовлення',
                            data: filtered.map(d => ({ x: d.x, y: d.preorder || 0 })),
                            borderColor: '#f59e0b',
                            backgroundColor: 'rgba(245, 158, 11, 0.2)',
                            fill: true,
                            stepped: true,
                            borderWidth: 2,
                            pointRadius: pointRadius,
                            pointHoverRadius: 5
                        }
                    ]
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    interaction: {
                        mode: 'index',
                        intersect: false,
                    },
                    scales: {
                        x: {
                            type: 'time',
                            time: { tooltipFormat: 'dd.MM.yyyy HH:mm' },
                            grid: { color: 'rgba(255,255,255,0.05)' }
                        },
                        y: {
                            stacked: true,
                            beginAtZero: true,
                            grid: { color: 'rgba(255,255,255,0.05)' },
                            ticks: {
                                precision: 0,
                                callback: function(value) {
                                    return Number.isInteger(value) ? fmtNum(value) : '';
                                }
                            }
                        }
                    },
                    plugins: {
                        legend: { position: 'top' },
                        tooltip: {
                            backgroundColor: 'rgba(15, 23, 42, 0.9)',
                            titleColor: '#f8fafc',
                            bodyColor: '#cbd5e1',
                            borderColor: 'rgba(255,255,255,0.1)',
                            borderWidth: 1,
                            callbacks: {
                                label: function(context) {
                                    return ` ${context.dataset.label}: ${fmtNum(context.parsed.y)} шт`;
                                }
                            }
                        }
                    }
                }
            });
        }

        const pillButtons = document.querySelectorAll('#stock-range-pills .range-pill');
        pillButtons.forEach(btn => {
            btn.addEventListener('click', () => {
                const days = Number(btn.dataset.days);
                pillButtons.forEach(b => b.classList.remove('active'));
                btn.classList.add('active');
                renderStockChart(days);
            });
        });
        renderStockChart(90);

        // Price Chart (Stepped Line)
        const ctxPrice = document.getElementById('priceChart').getContext('2d');
        new Chart(ctxPrice, {
            type: 'line',
            data: {
                datasets: [{
                    label: 'Ціна (€)',
                    data: dashboardData.price_history,
                    borderColor: '#3b82f6',
                    backgroundColor: 'rgba(59, 130, 246, 0.1)',
                    fill: true,
                    stepped: true,
                    borderWidth: 2,
                    pointRadius: 0,
                    pointHoverRadius: 5
                }]
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                interaction: {
                    mode: 'nearest',
                    intersect: false,
                    axis: 'x'
                },
                scales: {
                    x: {
                        type: 'time',
                        time: { tooltipFormat: 'dd.MM.yyyy HH:mm' },
                        grid: { color: 'rgba(255,255,255,0.05)' }
                    },
                    y: {
                        beginAtZero: false,
                        grid: { color: 'rgba(255,255,255,0.05)' },
                        ticks: {
                            callback: function(value) { return '€' + value; }
                        }
                    }
                },
                plugins: {
                    legend: { display: false },
                    tooltip: {
                        backgroundColor: 'rgba(15, 23, 42, 0.9)',
                        titleColor: '#f8fafc',
                        bodyColor: '#cbd5e1',
                        borderColor: 'rgba(255,255,255,0.1)',
                        borderWidth: 1,
                        callbacks: {
                            label: function(context) {
                                return ' Ціна: €' + context.parsed.y.toFixed(2);
                            }
                        }
                    }
                }
            }
        });
    </script>
</body>
</html>
"""

class HistoryVisualizer:
    def __init__(self, db_path="nkon_history.db", stock_start_date=None, stock_window_days=None):
        self.db_path = db_path
        self.ftp_host = settings.FTP_HOST
        self.ftp_user = settings.FTP_USER
        self.ftp_pass = settings.FTP_PASS
        self.ftp_dir = settings.FTP_DIR
        self.stock_start_date = settings.STOCK_GRAPH_START_DATE if stock_start_date is None else stock_start_date
        self.stock_window_days = settings.STOCK_GRAPH_WINDOW_DAYS if stock_window_days is None else int(stock_window_days)
        self.output_dir = "html_output"
        self._pending_uploads = {}

    @staticmethod
    def _ensure_upload_table(conn: sqlite3.Connection) -> None:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS graph_uploads (
                product_id INTEGER PRIMARY KEY,
                graph_id TEXT NOT NULL,
                content_hash TEXT NOT NULL,
                uploaded_at DATETIME NOT NULL,
                FOREIGN KEY (product_id) REFERENCES products (id)
            )
        ''')
        conn.commit()

    @staticmethod
    def _load_uploaded_hashes(conn: sqlite3.Connection) -> Dict[int, str]:
        cursor = conn.cursor()
        cursor.execute("SELECT product_id, content_hash FROM graph_uploads")
        return {row[0]: row[1] for row in cursor.fetchall()}

    @staticmethod
    def _mark_uploaded(conn: sqlite3.Connection, product_id: int, graph_id: str, content_hash: str) -> None:
        uploaded_at = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        conn.execute(
            '''
            INSERT OR REPLACE INTO graph_uploads (product_id, graph_id, content_hash, uploaded_at)
            VALUES (?, ?, ?, ?)
            ''',
            (product_id, graph_id, content_hash, uploaded_at),
        )
        conn.commit()

    def _template_fingerprint(self) -> str:
        payload = {
            "template": HTML_TEMPLATE,
            "sc_project": settings.STATCOUNTER_PROJECT or "",
            "sc_security": settings.STATCOUNTER_SECURITY or "",
            "stock_start_date": (self.stock_start_date or "").strip(),
            "stock_window_days": self.stock_window_days,
        }
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()

    @staticmethod
    def _format_display_ts(raw_ts: Optional[str], fallback_dt: datetime) -> str:
        if raw_ts:
            cleaned = str(raw_ts).strip().split(".")[0]
            for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
                try:
                    return datetime.strptime(cleaned, fmt).strftime("%d.%m.%Y %H:%M:%S")
                except ValueError:
                    continue
        return fallback_dt.strftime("%d.%m.%Y %H:%M:%S")

    def _resolve_stock_cutoff(self, now: datetime):
        """Повертає (floor_dt, effective_start_dt) для фільтрації графіка залишків."""
        floor_dt = None
        raw_start = (self.stock_start_date or "").strip()
        if raw_start:
            parsed = None
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
                try:
                    parsed = datetime.strptime(raw_start, fmt)
                    break
                except ValueError:
                    continue
            if parsed is None:
                logger.warning(f"Некоректне значення STOCK_GRAPH_START_DATE={raw_start!r}; обмеження дати вимкнено.")
            else:
                floor_dt = parsed

        rolling_dt = (
            (now - timedelta(days=self.stock_window_days)).replace(hour=0, minute=0, second=0, microsecond=0)
            if self.stock_window_days and self.stock_window_days > 0
            else None
        )

        if floor_dt is not None and rolling_dt is not None:
            effective_start_dt = max(floor_dt, rolling_dt)
        else:
            effective_start_dt = floor_dt if floor_dt is not None else rolling_dt

        return floor_dt, effective_start_dt

    def _inject_statcounter(self, html_content: str) -> str:
        """
        Вбудовує код Statcounter в HTML.
        Якщо налаштування (STATCOUNTER_PROJECT та STATCOUNTER_SECURITY) не задані,
        повертає оригінальний HTML.
        Для уникнення поломок з різними версіями HTML_TEMPLATE (напр. з GitHub)
        код просто вставляється перед тегом </body>.
        """
        if not settings.STATCOUNTER_PROJECT or not settings.STATCOUNTER_SECURITY:
            return html_content

        statcounter_snippet = f"""
<!-- Default Statcounter code for NKON Informer Graphs -->
<script type="text/javascript">
var sc_project={settings.STATCOUNTER_PROJECT}; 
var sc_invisible=1; 
var sc_security="{settings.STATCOUNTER_SECURITY}"; 
</script>
<script type="text/javascript"
src="https://www.statcounter.com/counter/counter.js" async></script>
<noscript><div class="statcounter"><a title="Web Analytics"
href="https://statcounter.com/" target="_blank"><img class="statcounter"
src="https://c.statcounter.com/{settings.STATCOUNTER_PROJECT}/0/{settings.STATCOUNTER_SECURITY}/1/"
alt="Web Analytics" referrerPolicy="no-referrer-when-downgrade"></a></div></noscript>
<!-- End of Statcounter Code -->
</body>"""

        # Замінюємо закриваючий тег </body> на наш сніпет + </body>
        # Використовуємо .replace() з обмеженням в 1 заміну для безпеки
        if "</body>" in html_content:
            return html_content.replace("</body>", statcounter_snippet, 1)
        return html_content

    def extract_data(self, product_ids=None, now: datetime = None):
        """Витягує дані з бази та форматує для Chart.js. Якщо product_ids задано, бере тільки їх."""
        now = now or datetime.now()
        now_str = now.strftime('%Y-%m-%dT%H:%M:%S')
        floor_dt, effective_start_dt = self._resolve_stock_cutoff(now)
        floor_str = floor_dt.strftime('%Y-%m-%d %H:%M:%S') if floor_dt else None
        effective_start_str = effective_start_dt.strftime('%Y-%m-%d %H:%M:%S') if effective_start_dt else None
        effective_start_iso = effective_start_dt.strftime('%Y-%m-%dT%H:%M:%S') if effective_start_dt else None
        template_fp = self._template_fingerprint()

        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        # Get products
        if product_ids:
            placeholders = ','.join(['?'] * len(product_ids))
            cursor.execute(f"SELECT id, product_key, name, url FROM products WHERE id IN ({placeholders})", product_ids)
        else:
            cursor.execute("SELECT id, product_key, name, url FROM products")
        
        products = cursor.fetchall()

        results = {}
        for p in products:
            p_id = p['id']
            p_key = p['product_key']
            graph_id = hashlib.md5(p_key.encode()).hexdigest()[:8]
            
            # Get Price History (FULL, untouched by stock window filters)
            cursor.execute("SELECT timestamp, price FROM price_history WHERE product_id = ? ORDER BY timestamp ASC", (p_id,))
            price_history = []
            for row in cursor.fetchall():
                ts = row['timestamp'].replace(' ', 'T')
                price_history.append({"x": ts, "y": row['price']})

            # Get Stock History (valid non-NULL rows only, respecting start floor & rolling window)
            if effective_start_str is not None:
                cursor.execute(
                    """
                    SELECT timestamp, in_stock_qty, preorder_qty
                    FROM stock_history
                    WHERE product_id = ?
                      AND in_stock_qty IS NOT NULL
                      AND preorder_qty IS NOT NULL
                      AND timestamp >= ?
                    ORDER BY timestamp ASC
                    """,
                    (p_id, effective_start_str),
                )
            else:
                cursor.execute(
                    """
                    SELECT timestamp, in_stock_qty, preorder_qty
                    FROM stock_history
                    WHERE product_id = ?
                      AND in_stock_qty IS NOT NULL
                      AND preorder_qty IS NOT NULL
                    ORDER BY timestamp ASC
                    """,
                    (p_id,),
                )
            stock_history = []
            for row in cursor.fetchall():
                ts = row['timestamp'].replace(' ', 'T')
                stock_history.append({
                    "x": ts,
                    "in_stock": row['in_stock_qty'],
                    "preorder": row['preorder_qty'],
                })

            # Raw DB timestamps BEFORE carry-forward and synthetic `now` extension
            raw_timestamps = [r['x'] for r in price_history] + [r['x'] for r in stock_history]
            last_change_raw = max(raw_timestamps) if raw_timestamps else None
            last_change_display = self._format_display_ts(last_change_raw, now)

            # Rolling boundary carry-forward ONLY once rolling window advances past floor_dt
            if effective_start_dt is not None and (floor_dt is None or effective_start_dt > floor_dt):
                if floor_str is not None:
                    cursor.execute(
                        """
                        SELECT timestamp, in_stock_qty, preorder_qty
                        FROM stock_history
                        WHERE product_id = ?
                          AND in_stock_qty IS NOT NULL
                          AND preorder_qty IS NOT NULL
                          AND timestamp < ?
                          AND timestamp >= ?
                        ORDER BY timestamp DESC
                        LIMIT 1
                        """,
                        (p_id, effective_start_str, floor_str),
                    )
                else:
                    cursor.execute(
                        """
                        SELECT timestamp, in_stock_qty, preorder_qty
                        FROM stock_history
                        WHERE product_id = ?
                          AND in_stock_qty IS NOT NULL
                          AND preorder_qty IS NOT NULL
                          AND timestamp < ?
                        ORDER BY timestamp DESC
                        LIMIT 1
                        """,
                        (p_id, effective_start_str),
                    )
                carry_row = cursor.fetchone()
                if carry_row and (not stock_history or stock_history[0]['x'] > effective_start_iso):
                    stock_history.insert(0, {
                        "x": effective_start_iso,
                        "in_stock": carry_row['in_stock_qty'],
                        "preorder": carry_row['preorder_qty'],
                    })

            # Deterministic content hash BEFORE appending synthetic `now_str` extension points
            hash_payload = {
                "template_fp": template_fp,
                "name": p['name'],
                "url": p['url'],
                "price_history": price_history,
                "stock_history": stock_history,
                "last_change": last_change_display,
            }
            content_hash = hashlib.sha256(
                json.dumps(hash_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
            ).hexdigest()

            # Extend final points to NOW to draw the graph until current time
            if price_history and price_history[-1]['x'] != now_str:
                price_history.append({"x": now_str, "y": price_history[-1]['y']})
            if stock_history and stock_history[-1]['x'] != now_str:
                last_stock = stock_history[-1].copy()
                last_stock['x'] = now_str
                stock_history.append(last_stock)

            results[p_id] = {
                "id": p_id,
                "graph_id": graph_id,
                "name": p['name'],
                "url": p['url'],
                "price_history": price_history,
                "stock_history": stock_history,
                "content_hash": content_hash,
                "last_change_display": last_change_display,
                "stock_meta": {
                    "window_days": self.stock_window_days,
                    "start_date": (self.stock_start_date or "").strip() or None,
                    "effective_start": effective_start_iso,
                },
            }

        conn.close()
        return results

    def generate_htmls(self, product_ids=None, now: datetime = None, only_changed: bool = False, in_memory: bool = False):
        """Генерує HTML графіки (на диск або в пам'ять). Якщо product_ids задано, бере тільки їх.
        Якщо only_changed=True, пропускає товари, чий content_hash уже вивантажено.
        Якщо in_memory=True, не створює директорію html_output/ і не записує файли на диск.
        """
        self._pending_uploads = {}
        uploaded_hashes = {}
        if only_changed:
            conn = sqlite3.connect(self.db_path)
            try:
                self._ensure_upload_table(conn)
                uploaded_hashes = self._load_uploaded_hashes(conn)
            finally:
                conn.close()

        data = self.extract_data(product_ids=product_ids, now=now)
        generated_files = []
        skipped_count = 0

        if not in_memory:
            os.makedirs(self.output_dir, exist_ok=True)

        for p_id, p_data in data.items():
            if not p_data['price_history'] and not p_data['stock_history']:
                continue # Skip if completely empty

            if only_changed and uploaded_hashes.get(p_id) == p_data['content_hash']:
                skipped_count += 1
                continue

            json_data = json.dumps({
                "price_history": p_data['price_history'],
                "stock_history": p_data['stock_history'],
                "stock_meta": p_data['stock_meta'],
            })

            html_content = HTML_TEMPLATE.replace(
                "{product_name}", p_data['name']
            ).replace(
                "{product_url}", p_data['url']
            ).replace(
                "{last_updated}", p_data['last_change_display']
            ).replace(
                "{__DATA__}", json_data
            )

            # --- Ін'єкція аналітики ---
            # Виконується динамічно, щоб не залежати від жорсткого HTML_TEMPLATE
            html_content = self._inject_statcounter(html_content)

            graph_id = p_data['graph_id']
            remote_name = f"graph_{graph_id}.html"
            self._pending_uploads[remote_name] = (p_id, graph_id, p_data['content_hash'])

            if in_memory:
                generated_files.append({
                    "remote_name": remote_name,
                    "html_content": html_content,
                    "product_id": p_id,
                    "graph_id": graph_id,
                    "content_hash": p_data['content_hash'],
                })
            else:
                file_path = os.path.join(self.output_dir, remote_name)
                with open(file_path, 'w', encoding='utf-8') as f:
                    f.write(html_content)
                generated_files.append((file_path, remote_name))

        if only_changed:
            logger.info(
                f"Графіки (only_changed): до вивантаження {len(generated_files)}, пропущено без змін {skipped_count}."
            )

        return generated_files

    def capture_screenshots(self, driver, files):
        """
        Captures screenshots of generated HTML files using the provided Selenium driver.
        Returns a list of paths to the generated PNG files.
        """
        png_files = []
        if not files:
            return png_files

        logger.info(f"Зняття скріншотів для {len(files)} графіків...")
        
        try:
            for html_path, _ in files:
                abs_html_path = os.path.abspath(html_path)
                file_url = f"file:///{abs_html_path.replace('\\', '/')}"
                
                logger.info(f"Loading {file_url}...")
                driver.get(file_url)
                
                # Wait for Chart.js animations to finish (approx 1-2s)
                time.sleep(2)
                
                # Try to find the container
                try:
                    container = WebDriverWait(driver, 5).until(
                        EC.presence_of_element_located((By.CLASS_NAME, "container"))
                    )
                    
                    png_path = html_path.replace(".html", ".png")
                    container.screenshot(png_path)
                    
                    png_files.append(png_path)
                    logger.info(f"✅ Screenshot saved: {png_path}")
                except Exception as e:
                    logger.error(f"Error capturing screenshot for {html_path}: {e}")
                    
        except Exception as e:
            logger.error(f"Critical error in capture_screenshots: {e}")
            
        return png_files

    def upload_to_sftp(self, files):
        """Завантажує згенеровані файли на SFTP сервер і фіксує їх хеші в graph_uploads."""
        uploaded_names = []
        if not files:
            logger.info("Немає файлів для вивантаження.")
            return uploaded_names

        logger.info(f"Підключення до SFTP {self.ftp_host}...")
        client = None
        sftp = None
        conn = None
        try:
            import paramiko
            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            client.connect(hostname=self.ftp_host, username=self.ftp_user, password=self.ftp_pass, timeout=15)

            sftp = client.open_sftp()

            if self.ftp_dir and self.ftp_dir != '/':
                try:
                    sftp.chdir(self.ftp_dir)
                except Exception as e:
                    logger.warning(f"Could not change to FTP_DIR {self.ftp_dir}: {e}")

            conn = sqlite3.connect(self.db_path)
            self._ensure_upload_table(conn)

            had_disk_files = False
            for item in files:
                if isinstance(item, dict):
                    remote_name = item["remote_name"]
                    html_content = item["html_content"]
                    logger.info(f"Uploading {remote_name} (in-memory)...")
                    sftp.putfo(io.BytesIO(html_content.encode('utf-8')), remote_name)
                    uploaded_names.append(remote_name)

                    pending = self._pending_uploads.get(remote_name)
                    if pending:
                        p_id, graph_id, content_hash = pending
                        self._mark_uploaded(conn, p_id, graph_id, content_hash)
                    elif "product_id" in item and "graph_id" in item and "content_hash" in item:
                        self._mark_uploaded(conn, item["product_id"], item["graph_id"], item["content_hash"])
                else:
                    local_path, remote_name = item
                    had_disk_files = True
                    logger.info(f"Uploading {remote_name}...")
                    sftp.put(local_path, remote_name)
                    uploaded_names.append(remote_name)

                    pending = self._pending_uploads.get(remote_name)
                    if pending:
                        p_id, graph_id, content_hash = pending
                        self._mark_uploaded(conn, p_id, graph_id, content_hash)

                    try:
                        if local_path.endswith('.html') and os.path.exists(local_path):
                            os.remove(local_path)
                    except Exception as e:
                        logger.warning(f"Не вдалося видалити тимчасовий файл {local_path}: {e}")

            logger.info(f"✅ Успішно завантажено {len(uploaded_names)} графіків на сервер!")
            if had_disk_files:
                logger.info("🧹 Локальні тимчасові файли очищено.")

        except Exception as e:
            logger.error(f"❌ Помилка SFTP: {e}")
        finally:
            if conn:
                conn.close()
            if sftp:
                try:
                    sftp.close()
                except Exception:
                    pass
            if client:
                try:
                    client.close()
                except Exception:
                    pass

        return uploaded_names

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Генератор графіків історії для NKON Monitor")
    parser.add_argument("--local-only", action="store_true", help="Згенерувати HTML тільки локально, без завантаження на FTP")
    parser.add_argument("--force", action="store_true", help="Примусово перегенерувати й вивантажити всі графіки, ігноруючи історію завантажень")
    args = parser.parse_args()

    visualizer = HistoryVisualizer()
    if args.local_only:
        files = visualizer.generate_htmls(only_changed=False, in_memory=False)
        logger.info(f"Згенеровано {len(files)} HTML файлів.")
        logger.info("Режим --local-only: Файли залишені в директорії html_output/. Вивантаження на FTP пропущено.")
    else:
        files = visualizer.generate_htmls(only_changed=not args.force, in_memory=True)
        logger.info(f"Згенеровано {len(files)} HTML графіків у пам'яті.")
        if files:
            visualizer.upload_to_sftp(files)
        else:
            logger.info("⏭️ Графіки не змінились — вивантаження по SFTP пропущено.")
