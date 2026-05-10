"""
FMZScavenger — 发明者量化 (FMZ.com) 策略挖掘

FMZ（发明者量化）是国内最大的量化策略分享平台。
由于 Cloudflare 保护，直接爬取受限，采用多层策略获取数据。
"""
from __future__ import annotations

import re
import time
import json
from typing import Optional

import requests

_SEARCH_STRATEGIES = [
    {"q": "发明者量化 策略", "source": "web"},
    {"q": "FMZ 量化 策略", "source": "web"},
    {"q": "site:fmz.com 策略 源码", "source": "web"},
    {"q": "fmz.com strategy", "source": "web"},
    {"q": "FMZ 高频 策略", "source": "web"},
    {"q": "FMZ 套利 策略", "source": "web"},
    {"q": "FMZ 网格 策略", "source": "web"},
    {"q": "inurl:fmz.com/strategy 策略", "source": "web"},
]

# GitHub 上 FMZ 相关开源仓库
_GITHUB_MIRROR_REPOS = [
    "fmzquant/strategies",
    "FMZ-Quant/strategy",
]

# GitHub 搜索 FMZ 策略的关键词
_GITHUB_SEARCH_QUERIES = [
    "fmz strategy",
    "FMZ 量化 策略",
    "发明者量化",
    "fmzquant",
]


class FMZScavenger:
    """发明者量化策略挖掘器"""

    def __init__(self, timeout: int = 20):
        self._session = requests.Session()
        self._session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
            "Accept": "text/html,application/json,*/*",
        })
        self._timeout = timeout

    def hunt(self, max_results: int = 20) -> dict:
        """扫荡 FMZ 策略

        采用多层策略：
        1. 直接访问 FMZ 策略广场（可能被 Cloudflare 拦截）
        2. 搜索引擎抓取（Bing/Google）
        3. GitHub 镜像仓库

        Returns:
            {"status": "ok", "strategies": [...], "count": N,
             "sources_used": [...], "source": "fmz"}
        """
        strategies = []
        sources_used = []

        # 方式 1: Playwright 直接访问（如果有浏览器环境）
        try:
            pw_strategies = self._fetch_via_playwright(max_results)
            if pw_strategies:
                strategies.extend(pw_strategies)
                sources_used.append("playwright_direct")
        except Exception:
            pass

        # 方式 2: 搜索引擎发现
        if len(strategies) < max_results:
            try:
                web_strategies = self._fetch_via_search(max_results - len(strategies))
                if web_strategies:
                    strategies.extend(web_strategies)
                    sources_used.append("web_search")
            except Exception:
                pass

        # 方式 3: GitHub 镜像
        if len(strategies) < max_results:
            try:
                gh_strategies = self._fetch_from_github(max_results - len(strategies))
                if gh_strategies:
                    strategies.extend(gh_strategies)
                    sources_used.append("github_mirror")
            except Exception:
                pass

        # 去重
        seen = set()
        unique = []
        for s in strategies:
            key = s.get("name", s.get("url", ""))
            if key not in seen:
                seen.add(key)
                unique.append(s)

        return {
            "status": "ok",
            "strategies": unique[:max_results],
            "count": min(len(unique), max_results),
            "sources_used": sources_used,
            "source": "fmz",
            "hunted_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def _fetch_via_playwright(self, limit: int) -> list:
        """通过 Playwright 访问 FMZ（需 playwright + chromium 安装）"""
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            return []

        import asyncio

        async def _scrape():
            strategies = []
            async with async_playwright() as p:
                browser = await p.chromium.launch(headless=True, args=[
                    "--disable-blink-features=AutomationControlled",
                    "--no-sandbox",
                ])
                context = await browser.new_context(
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0",
                    viewport={"width": 1920, "height": 1080},
                )
                page = await context.new_page()

                # 拦截 API 响应
                api_data = []

                def on_response(resp):
                    if '/api/' in resp.url and resp.status == 200:
                        try:
                            asyncio.ensure_future(self._capture_api(resp, api_data))
                        except Exception:
                            pass

                page.on("response", on_response)

                # 尝试多个页面路径
                paths = ["/square", "/strategies", "/strategy"]
                for path in paths:
                    try:
                        await page.goto(f"https://www.fmz.com{path}",
                                        wait_until="domcontentloaded", timeout=15000)
                        await page.wait_for_timeout(5000)

                        # 检查页面内容
                        content = await page.content()
                        if "404" not in content and "strategy" in content.lower():
                            parsed = self._parse_spa_content(content)
                            strategies.extend(parsed)
                            if strategies:
                                break
                    except Exception:
                        continue

                # 尝试从 API 响应中提取
                if api_data:
                    for data in api_data:
                        parsed = self._parse_api_data(data)
                        strategies.extend(parsed)

                await browser.close()
            return strategies[:limit]

        try:
            return asyncio.run(_scrape())
        except Exception:
            return []

    def _fetch_via_search(self, limit: int) -> list:
        """通过搜索引擎发现 FMZ 策略"""
        strategies = []
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        }

        for search in _SEARCH_STRATEGIES:
            if len(strategies) >= limit:
                break
            try:
                results = self._search_bing(search["q"], headers)
                for r in results:
                    if "fmz.com/strategy" in r.get("url", ""):
                        s = {
                            "name": r.get("title", ""),
                            "description": r.get("snippet", ""),
                            "url": r.get("url", ""),
                            "source": "web_search",
                            "language": "unknown",
                            "rating": 0,
                            "type": self._classify_from_text(r.get("title", "") + " " + r.get("snippet", "")),
                        }
                        id_match = re.search(r'/strategy/(\d+)', r.get("url", ""))
                        if id_match:
                            s["id"] = id_match.group(1)
                        strategies.append(s)
            except Exception:
                continue

        return strategies[:limit]

    def _fetch_from_github(self, limit: int) -> list:
        """从 GitHub 搜索 FMZ 相关策略仓库"""
        strategies = []

        # 1. 已知的镜像仓库
        for repo_name in _GITHUB_MIRROR_REPOS:
            if len(strategies) >= limit:
                break
            try:
                url = f"https://api.github.com/search/repositories?q={repo_name}&sort=stars"
                resp = self._session.get(url, timeout=self._timeout)
                if resp.status_code == 200:
                    items = resp.json().get("items", [])
                    for item in items[:3]:
                        s = {
                            "name": f"FMZ - {item['full_name']}",
                            "description": item.get("description", "") or "",
                            "url": item["html_url"],
                            "source": "github_mirror",
                            "language": item.get("language") or "unknown",
                            "stars": item.get("stargazers_count", 0),
                            "type": ["fmz_mirror"],
                        }
                        strategies.append(s)
            except Exception:
                continue

        # 2. 关键词搜索 FMZ 策略
        for query in _GITHUB_SEARCH_QUERIES:
            if len(strategies) >= limit:
                break
            try:
                url = "https://api.github.com/search/repositories"
                params = {"q": query, "sort": "stars", "order": "desc", "per_page": 5}
                resp = self._session.get(url, params=params, timeout=self._timeout)
                if resp.status_code == 200:
                    items = resp.json().get("items", [])
                    for item in items:
                        name = item["full_name"]
                        # 去重
                        if any(name in s.get("url", "") for s in strategies):
                            continue
                        s = {
                            "name": f"FMZ - {name}",
                            "description": item.get("description", "") or "",
                            "url": item["html_url"],
                            "source": "github_search",
                            "language": item.get("language") or "unknown",
                            "stars": item.get("stargazers_count", 0),
                            "type": ["fmz_mirror"],
                        }
                        strategies.append(s)
                        if len(strategies) >= limit:
                            break
            except Exception:
                continue

        return strategies

    def _search_bing(self, query: str, headers: dict) -> list:
        """Bing 搜索"""
        results = []
        try:
            resp = self._session.get(
                "https://www.bing.com/search",
                params={"q": query, "count": 10},
                headers=headers,
                timeout=self._timeout,
            )
            if resp.status_code == 200:
                html = resp.text
                # 解析搜索结果
                li_items = re.findall(r'<li class="b_algo"(.*?)</li>', html, re.DOTALL)
                for li in li_items[:10]:
                    title_match = re.search(r'<h2[^>]*><a[^>]*href="([^"]*)"[^>]*>(.*?)</a>', li, re.DOTALL)
                    snippet_match = re.search(r'<p[^>]*>(.*?)</p>', li, re.DOTALL)
                    if title_match:
                        url = title_match.group(1)
                        title = re.sub(r'<[^>]+>', '', title_match.group(2)).strip()
                        snippet = re.sub(r'<[^>]+>', '', snippet_match.group(1)).strip() if snippet_match else ""
                        results.append({"title": title, "url": url, "snippet": snippet})
        except Exception:
            pass
        return results

    def _parse_spa_content(self, html: str) -> list:
        """解析 SPA 页面中可能的策略数据"""
        strategies = []

        # 尝试从 script 标签中提取 JSON 数据
        json_patterns = [
            r'<script[^>]*>window\.__INITIAL_STATE__\s*=\s*({.*?})</script>',
            r'<script[^>]*>window\.__NUXT__\s*=\s*({.*?})</script>',
            r'<script id="__NEXT_DATA__"[^>]*>({.*?})</script>',
        ]
        for pat in json_patterns:
            match = re.search(pat, html, re.DOTALL)
            if match:
                try:
                    data = json.loads(match.group(1))
                    strategies.extend(self._extract_from_json(data))
                except (json.JSONDecodeError, Exception):
                    pass
                if strategies:
                    break

        return strategies

    def _parse_api_data(self, data: dict) -> list:
        """解析拦截到的 API 响应数据"""
        strategies = []
        items = data
        if isinstance(data, dict):
            items = data.get("data", data.get("list", data.get("results", data)))

        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    s = {
                        "name": item.get("name", item.get("title", "")),
                        "description": item.get("description", item.get("brief", "")),
                        "url": f"https://www.fmz.com/strategy/{item.get('id', '')}",
                        "source": "fmz_api",
                        "language": item.get("language", "unknown"),
                        "rating": item.get("star", item.get("rating", 0)),
                        "type": self._classify_from_text(
                            str(item.get("name", "")) + " " + str(item.get("description", ""))
                        ),
                    }
                    strategies.append(s)
        return strategies

    @staticmethod
    def _capture_api(resp, api_data: list):
        """捕获 API 响应（Playwright 回调用）"""
        import asyncio
        try:
            async def _get():
                if 'application/json' in resp.headers.get('content-type', ''):
                    data = asyncio.run(resp.json())
                    api_data.append(data)
            asyncio.run(_get())
        except Exception:
            pass

    @staticmethod
    def _classify_from_text(text: str) -> list:
        """从文本识别策略类型"""
        text_lower = text.lower()
        types = []
        if any(kw in text_lower for kw in ["grid", "网格", "网格交易"]):
            types.append("grid")
        if any(kw in text_lower for kw in ["arbitrage", "套利", "arb"]):
            types.append("arbitrage")
        if any(kw in text_lower for kw in ["momentum", "趋势", "trend"]):
            types.append("momentum")
        if any(kw in text_lower for kw in ["高频", "high-frequency", "hft"]):
            types.append("hft")
        if any(kw in text_lower for kw in ["market making", "做市", "mm"]):
            types.append("market_making")
        if any(kw in text_lower for kw in ["machine learning", "ml", "lstm", "深度学习"]):
            types.append("ml")
        if any(kw in text_lower for kw in ["量化", "strategy", "trading"]):
            types.append("quant")
        if not types:
            types.append("general")
        return types

    @staticmethod
    def _extract_from_json(data) -> list:
        """递归搜索 JSON 中的策略列表"""
        strategies = []
        if isinstance(data, dict):
            for v in data.values():
                strategies.extend(FMZScavenger._extract_from_json(v))
            # 检查当前 dict 是否包含策略字段
            if any(k in data for k in ["name", "title"]) and any(k in data for k in ["id", "strategy_id"]):
                strategies.append(data)
        elif isinstance(data, list):
            for item in data:
                strategies.extend(FMZScavenger._extract_from_json(item))
        return strategies
