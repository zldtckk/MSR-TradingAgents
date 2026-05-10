"""
PaperScavenger — 学术论文挖掘

通过 arXiv API 搜索量化金融最新论文，提取可操作的策略 idea。
"""
from __future__ import annotations

import time
from typing import Optional

import feedparser
import requests

_ARXIV_CATEGORIES = {
    "q-fin.PM": "Portfolio Management",
    "q-fin.ST": "Statistical Finance",
    "q-fin.TR": "Trading",
    "q-fin.GN": "General Finance",
    "q-fin.CP": "Computational Finance",
    "cs.LG": "Machine Learning",
}

_ACTIONABLE_KEYWORDS = [
    "trading strategy", "backtest", "portfolio", "factor", "alpha",
    "momentum", "mean reversion", "arbitrage", "risk parity",
    "机器学习", "量化", "交易策略",
]


class PaperScavenger:
    """学术论文挖掘器"""

    def __init__(self):
        self._base_url = "https://export.arxiv.org/api/query"

    def hunt(self, max_results: int = 20, categories: Optional[list[str]] = None) -> dict:
        """搜索 arXiv 量化金融论文

        Args:
            max_results: 最大结果数
            categories: arXiv 分类列表，默认 q-fin 下所有子类

        Returns:
            {"status": "ok", "papers": [...], "count": N, "source": "arxiv"}
        """
        cats = categories or list(_ARXIV_CATEGORIES.keys())
        all_papers = []

        for cat in cats:
            if len(all_papers) >= max_results:
                break
            try:
                papers = self._fetch(cat)
                all_papers.extend(papers)
            except Exception:
                continue

        # 按 updated 日期降序排列
        all_papers.sort(key=lambda p: p.get("updated", ""), reverse=True)

        # 去重（按 title）
        seen = set()
        unique = []
        for p in all_papers:
            key = p["title"].lower().strip()
            if key not in seen:
                seen.add(key)
                unique.append(p)

        # 标记 actionable
        for p in unique:
            p["actionable"] = self._is_actionable(p)

        return {
            "status": "ok",
            "papers": unique[:max_results],
            "count": min(len(unique), max_results),
            "source": "arxiv",
            "hunted_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }

    def _fetch(self, category: str) -> list:
        """从 arXiv 拉取指定分类的最新论文"""
        params = {
            "search_query": f"cat:{category}",
            "sortBy": "submittedDate",
            "sortOrder": "descending",
            "max_results": 10,
        }
        # 用 requests 处理 URL 编码，再用 feedparser 解析
        resp = requests.get(self._base_url, params=params, timeout=15)
        resp.raise_for_status()

        parsed = feedparser.parse(resp.text)
        papers = []
        for entry in parsed.entries:
            authors = [a.get("name", "") for a in entry.get("authors", [])]
            papers.append({
                "title": entry.get("title", "").replace("\n", " ").strip(),
                "authors": authors[:5],
                "summary": entry.get("summary", "").replace("\n", " ").strip()[:300],
                "published": entry.get("published", ""),
                "updated": entry.get("updated", ""),
                "link": entry.get("link", ""),
                "category": _ARXIV_CATEGORIES.get(category, category),
                "arxiv_cat": category,
                "pdf_link": next(
                    (link.get("href", "") for link in entry.get("links", [])
                     if link.get("title") == "pdf"),
                    "",
                ),
            })
        return papers

    @staticmethod
    def _is_actionable(paper: dict) -> bool:
        """判断论文是否可能包含可操作的策略"""
        text = (paper.get("title", "") + " " + paper.get("summary", "")).lower()
        return any(kw.lower() in text for kw in _ACTIONABLE_KEYWORDS)
