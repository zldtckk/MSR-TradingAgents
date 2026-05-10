"""
GitHubScavenger — GitHub 开源策略扫荡

通过 GitHub REST API 搜索量化交易相关仓库，提取策略元数据。
"""
from __future__ import annotations

import time
import requests
from typing import Optional

_SEARCH_QUERIES = [
    "quantitative trading strategy",
    "量化策略 股票",
    "qlib strategy",
    "algorithmic trading backtest",
    "factor model stock",
    "machine learning trading",
    "statistical arbitrage",
    "pairs trading",
]

_STRATEGY_KEYWORDS = {
    "ml": ["machine learning", "xgboost", "lightgbm", "lstm", "transformer", "cnn", "神经网络", "深度学习", "reinforcement learning", "强化学习"],
    "factor": ["factor", "因子", "alpha", "multi-factor", "多因子"],
    "stat_arb": ["statistical arbitrage", "pairs trading", "cointegration", "统计套利", "协整"],
    "momentum": ["momentum", "趋势", "trend", "动能"],
    "technical": ["technical analysis", "技术分析", "ta-lib", "指标"],
    "sentiment": ["sentiment", "舆情", "nlp", "自然语言"],
}


class GitHubScavenger:
    """GitHub 量化策略搜寻器"""

    def __init__(self, token: Optional[str] = None):
        self._token = token
        self._session = requests.Session()
        self._session.headers.update({"Accept": "application/vnd.github.v3+json"})
        if token:
            self._session.headers.update({"Authorization": f"token {token}"})

    def hunt(self, keywords: Optional[list[str]] = None, max_results: int = 20) -> dict:
        """搜索 GitHub 量化策略仓库

        Args:
            keywords: 搜索关键词列表，默认使用内置策略关键词
            max_results: 最大结果数

        Returns:
            {"status": "ok", "repos": [...], "count": N, "source": "github"}
        """
        queries = keywords or _SEARCH_QUERIES
        seen = set()
        repos = []

        for q in queries:
            if len(repos) >= max_results:
                break
            try:
                results = self._search(q, per_page=min(10, max_results - len(repos)))
                for r in results:
                    if r["full_name"] not in seen:
                        seen.add(r["full_name"])
                        repos.append(self._parse_repo(r))
                        if len(repos) >= max_results:
                            break
            except Exception as e:
                # 单个查询失败不影响其他
                pass

        # 去重 + 排序（按 star 数）
        repos = sorted(repos, key=lambda x: x["stars"], reverse=True)[:max_results]

        return {
            "status": "ok",
            "repos": repos,
            "count": len(repos),
            "source": "github",
            "hunted_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def _search(self, query: str, per_page: int = 10) -> list:
        """执行一次 GitHub 搜索"""
        url = "https://api.github.com/search/repositories"
        params = {
            "q": query,
            "sort": "stars",
            "order": "desc",
            "per_page": per_page,
        }
        resp = self._session.get(url, params=params, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        return data.get("items", [])

    def _parse_repo(self, item: dict) -> dict:
        """提取仓库关键信息"""
        name = item["full_name"]
        desc = item.get("description") or ""
        stars = item.get("stargazers_count", 0)
        topics = item.get("topics", [])
        lang = item.get("language") or "unknown"

        # 识别策略类型
        strategy_types = self._classify_strategy(desc, topics, name)

        return {
            "name": name,
            "url": item["html_url"],
            "description": desc,
            "stars": stars,
            "language": lang,
            "topics": topics,
            "last_push": item.get("pushed_at", ""),
            "open_issues": item.get("open_issues_count", 0),
            "strategy_types": strategy_types,
            "score": self._score(stars, strategy_types),
        }

    def _classify_strategy(self, desc: str, topics: list, name: str) -> list:
        """根据描述和主题识别策略类型"""
        text = (desc + " " + " ".join(topics) + " " + name).lower()
        types = []
        for stype, keywords in _STRATEGY_KEYWORDS.items():
            if any(kw.lower() in text for kw in keywords):
                types.append(stype)
        if not types:
            types.append("general")
        return types

    @staticmethod
    def _score(stars: int, strategy_types: list) -> int:
        """综合评分 (0~100)"""
        s = min(stars, 5000) / 5000 * 60  # star 贡献 60 分
        s += len(strategy_types) * 10      # 每识别出一种策略 +10
        return min(int(s), 100)
