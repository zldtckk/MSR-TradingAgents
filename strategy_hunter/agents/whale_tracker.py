"""
WhaleTracker — 美国政要交易追踪

抓取 capitoltrades.com 跟踪美国政要（Pelosi 等）的股票交易，
以及 A 股龙虎榜数据，输出交易信号。
"""
from __future__ import annotations

import re
import time
from typing import Optional

import requests

# 重点跟踪人物
_POLITICIANS = ["Nancy Pelosi", "Josh Gottheimer", "Dan Goldman", "Ro Khanna",
                 "Tommy Tuberville", "Mark Green", "John Curtis"]

# 金额区间（美元）
_AMOUNT_RANGES = {
    "1K-15K": (1000, 15000),
    "15K-50K": (15000, 50000),
    "50K-100K": (50000, 100000),
    "100K-250K": (100000, 250000),
    "250K-500K": (250000, 500000),
    "500K-1M": (500000, 1000000),
    "1M-5M": (1000000, 5000000),
    "5M-25M": (5000000, 25000000),
    "25M+": (25000000, None),
}


class WhaleTracker:
    """政要交易追踪器"""

    def __init__(self, timeout: int = 20):
        self._session = requests.Session()
        self._session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "text/html,application/json,*/*",
        })
        self._timeout = timeout

    def hunt(self, max_trades: int = 30) -> dict:
        """扫荡美国政要近期交易

        Returns:
            {"status": "ok", "trades": [...], "signals": [...], "source": "capitoltrades"}
        """
        trades = self._fetch_trades(max_trades)

        # 聚合信号
        signals = self._aggregate_signals(trades)

        return {
            "status": "ok",
            "trades": trades[:max_trades],
            "signals": signals,
            "count": len(trades),
            "source": "capitoltrades",
            "hunted_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def _fetch_trades(self, limit: int) -> list:
        """从 capitoltrades.com 拉取交易数据"""
        trades = []

        # 方式 1: 尝试从 API 获取
        try:
            api_trades = self._fetch_api(limit)
            trades.extend(api_trades)
        except Exception:
            pass

        # 没拿到足够数据，尝试网页解析
        if len(trades) < limit:
            try:
                page_trades = self._fetch_html(limit - len(trades))
                trades.extend(page_trades)
            except Exception:
                pass

        # 去重
        seen = set()
        unique = []
        for t in trades:
            key = (t["politician"], t["stock"], t["date"])
            if key not in seen:
                seen.add(key)
                unique.append(t)

        return unique

    def _fetch_api(self, limit: int) -> list:
        """尝试调用 capitoltrades API"""
        # 尝试常见的 API 端点
        api_urls = [
            "https://api.capitoltrades.com/trades",
            "https://www.capitoltrades.com/api/trades",
            "https://capitoltrades.com/api/trades",
        ]

        for url in api_urls:
            try:
                resp = self._session.get(
                    url,
                    params={"limit": limit, "sort": "transaction_date", "order": "desc"},
                    timeout=self._timeout,
                )
                if resp.status_code == 200:
                    data = resp.json()
                    raw = data
                    # 处理嵌套响应
                    if isinstance(data, dict):
                        raw = data.get("data", data.get("trades", data.get("results", [])))
                    return [self._parse_api_trade(t) for t in raw if isinstance(t, dict)]
            except Exception:
                continue

        return []

    def _fetch_html(self, limit: int) -> list:
        """直接从页面 HTML 解析交易"""
        url = "https://www.capitoltrades.com/trades"
        try:
            resp = self._session.get(url, timeout=self._timeout)
            if resp.status_code != 200:
                return []

            html = resp.text
            trades = []

            # 尝试解析 JSON 数据内嵌在页面中
            json_patterns = [
                r'window\.__INITIAL_STATE__\s*=\s*({.*?});',
                r'<script id="__NEXT_DATA__"[^>]*>({.*?})</script>',
            ]
            for pat in json_patterns:
                match = re.search(pat, html, re.DOTALL)
                if match:
                    import json
                    try:
                        data = json.loads(match.group(1))
                        items = self._json_search(data, ["trades", "results", "items"])
                        for item in items[:limit]:
                            if isinstance(item, dict):
                                trades.append(self._parse_api_trade(item))
                    except (json.JSONDecodeError, TypeError):
                        pass
                    if trades:
                        break

            # 如果 JSON 提取失败，尝试正则解析表格行
            if not trades:
                trades = self._parse_html_table(html, limit)

            return trades

        except requests.RequestException:
            return []

    def _parse_html_table(self, html: str, limit: int) -> list:
        """从 HTML 表格行解析交易"""
        trades = []
        tables = re.findall(r'<table[^>]*>.*?</table>', html, re.DOTALL)
        if not tables:
            return trades

        for table_html in tables:
            rows = re.findall(r'<tr[^>]*>.*?</tr>', table_html, re.DOTALL)
            for row_html in rows:
                cells = re.findall(r'<td[^>]*>(.*?)</td>', row_html, re.DOTALL)
                if len(cells) < 7:
                    continue

                # 列: 0=politician, 1=asset+ticker, 2=trade_date, 3=disclosure,
                #      4=days, 5=owner, 6=type, 7=amount, 8=price, 9=link
                raw_pol = re.sub(r'<[^>]+>', '', cells[0]).strip()
                asset_raw = re.sub(r'<[^>]+>', '', cells[1]).strip()
                trade_date = re.sub(r'<[^>]+>', '', cells[2]).strip()
                trans_raw = re.sub(r'<[^>]+>', '', cells[6]).strip()
                amount_raw = re.sub(r'<[^>]+>', '', cells[7]).strip()

                # 从 asset name 提取 ticker（格式 "Name TICKER:US"）
                stock, ticker = self._extract_asset_info(asset_raw)

                # 格式化 politician 名字（去除 party/state）
                politician = self._clean_politician_name(raw_pol)

                trade = {
                    "politician": politician,
                    "stock": ticker or stock,
                    "stock_name": stock,
                    "transaction": "buy" if "buy" in trans_raw.lower() else "sell",
                    "amount_range": amount_raw,
                    "amount_min": self._parse_amount(amount_raw)[0],
                    "amount_max": self._parse_amount(amount_raw)[1],
                    "date": trade_date,
                    "source": "capitoltrades.com",
                    "url": "https://www.capitoltrades.com/trades",
                }
                trades.append(trade)

                if len(trades) >= limit:
                    return trades

        return trades

    def _parse_api_trade(self, item: dict) -> dict:
        """解析 API 返回的单条交易"""
        politician = (item.get("politician", {})
                      if isinstance(item.get("politician"), dict)
                      else {}).get("name", item.get("politician", item.get("issuer", "")))
        stock = item.get("ticker", item.get("stock", item.get("asset", "")))

        trans_type_raw = str(item.get("transactionType", item.get("type", item.get("transaction", ""))))
        trans_type = "buy" if "buy" in trans_type_raw.lower() else "sell"

        amount_range = item.get("amountRange", item.get("amount_range", item.get("size", "")))
        amount_min, amount_max = self._parse_amount(amount_range)

        return {
            "politician": str(politician),
            "stock": stock.upper(),
            "transaction": trans_type,
            "amount_range": str(amount_range),
            "amount_min": amount_min,
            "amount_max": amount_max,
            "date": item.get("transactionDate", item.get("date", item.get("transaction_date", ""))),
            "source": "capitoltrades.com",
            "url": f"https://www.capitoltrades.com/trades",
        }

    @staticmethod
    def _extract_ticker(text: str) -> str:
        """从文本中提取股票代码"""
        match = re.search(r'\b([A-Z]{1,5})\b', text.upper())
        return match.group(1) if match else text

    @staticmethod
    def _extract_asset_info(asset_raw: str) -> tuple:
        """从资产描述中提取名称和代码
        格式: 'iShares Russell 1000 Growth ETFIWF:US' → ('iShares Russell 1000 Growth ETF', 'IWF')
        """
        # 尝试匹配 TICKER:US 格式
        m = re.search(r'([A-Z]+):US', asset_raw)
        if m:
            ticker = m.group(1)
            name = asset_raw.replace(f"{ticker}:US", "").strip()
            return (name, ticker)
        # 尝试括号格式 Name (TICKER)
        m = re.search(r'\(([A-Z]+)\)', asset_raw)
        if m:
            ticker = m.group(1)
            name = asset_raw.replace(f"({ticker})", "").strip()
            return (name, ticker)
        return (asset_raw, "")

    @staticmethod
    def _clean_politician_name(raw: str) -> str:
        """清理政客名称：去除 party/state 后缀"""
        # 循环去除所有已知后缀
        cleaned = raw
        while True:
            new = re.sub(
                r'(Democrat|Republican|Independent|Senate|House|Representative|[A-Z]{2})$',
                '', cleaned
            ).strip()
            if new == cleaned:
                break
            cleaned = new
        return cleaned if cleaned else raw

    @staticmethod
    def _parse_amount(amount_str: str) -> tuple:
        """解析金额范围 → (min, max)"""
        if not amount_str:
            return (0, 0)
        for key, (lo, hi) in _AMOUNT_RANGES.items():
            if key.lower() in amount_str.lower() or key in amount_str:
                return (lo, hi or 999_999_999)
        # 尝试直接解析数字
        nums = re.findall(r'\$?([\d,]+)(?:[KM])?', amount_str.replace(",", ""))
        if len(nums) >= 2:
            return (int(nums[0]), int(nums[1]))
        if nums:
            v = int(nums[0])
            return (v, v)
        return (0, 0)

    def _aggregate_signals(self, trades: list) -> list:
        """聚合交易信号"""
        signals = []

        # 按股票聚合
        stock_activity = {}
        for t in trades:
            stock = t.get("stock", "")
            if stock not in stock_activity:
                stock_activity[stock] = {"buys": 0, "sells": 0, "politicians": set()}
            if t["transaction"] == "buy":
                stock_activity[stock]["buys"] += 1
            else:
                stock_activity[stock]["sells"] += 1
            stock_activity[stock]["politicians"].add(t.get("politician", ""))

        # 生成信号
        for stock, act in stock_activity.items():
            net = act["buys"] - act["sells"]
            if net >= 2:
                signals.append({
                    "stock": stock,
                    "direction": "strong_buy",
                    "reason": f"{act['buys']}位政要买入, 净买入{net}次",
                    "politicians": list(act["politicians"]),
                })
            elif net <= -2:
                signals.append({
                    "stock": stock,
                    "direction": "strong_sell",
                    "reason": f"{act['sells']}位政要卖出, 净卖出{abs(net)}次",
                    "politicians": list(act["politicians"]),
                })

        # 按政要影响力排序
        signals.sort(key=lambda x: abs(len(x.get("politicians", []))), reverse=True)
        return signals

    @staticmethod
    def _json_search(obj, keys: list):
        """递归搜索 JSON 对象中的指定 key 列表"""
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in keys and isinstance(v, list):
                    return v
                result = WhaleTracker._json_search(v, keys)
                if result:
                    return result
        elif isinstance(obj, list):
            for item in obj:
                result = WhaleTracker._json_search(item, keys)
                if result:
                    return result
        return []
