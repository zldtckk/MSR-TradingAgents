"""
HunterAgent — 策略猎手主管

编排四个 scavenger 并行搜集策略信息，聚合结果，输出报告。
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from .agents.github_scavenger import GitHubScavenger
from .agents.paper_scavenger import PaperScavenger
from .agents.whale_tracker import WhaleTracker
from .agents.fmz_scavenger import FMZScavenger


class HunterAgent:
    """策略猎手主管"""

    def __init__(self, github_token: str = None, max_workers: int = 4):
        self._scavengers = {
            "开源策略": GitHubScavenger(token=github_token),
            "学术论文": PaperScavenger(),
            "政要交易": WhaleTracker(),
            "发明者量化": FMZScavenger(),
        }
        self._max_workers = max_workers

    def hunt(self, timeout: int = 120) -> dict:
        """全量扫荡 — 并行执行四个 scavenger

        Args:
            timeout: 超时秒数

        Returns:
            {"github": {...}, "papers": {...}, "whale_trades": {...},
             "fmz": {...}, "summary": {...}, "timing": {...}, "errors": {...}}
        """
        result = {
            "github": {"status": "error", "error": "not_run"},
            "papers": {"status": "error", "error": "not_run"},
            "whale_trades": {"status": "error", "error": "not_run"},
            "fmz": {"status": "error", "error": "not_run"},
            "summary": {},
            "timing": {},
            "errors": {},
        }

        with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
            futures = {}
            for name, scavenger in self._scavengers.items():
                futures[pool.submit(self._safe_hunt, name, scavenger)] = name

            for future in as_completed(futures, timeout=timeout):
                name = futures[future]
                try:
                    name, data, elapsed = future.result()
                    if name == "开源策略":
                        result["github"] = data
                    elif name == "学术论文":
                        result["papers"] = data
                    elif name == "政要交易":
                        result["whale_trades"] = data
                    elif name == "发明者量化":
                        result["fmz"] = data
                    result["timing"][name] = f"{elapsed:.1f}s"
                except Exception as e:
                    result["errors"][name] = str(e)
                    result["timing"][name] = "error"

        result["summary"] = self._summarize(result)
        return result

    def report(self, timeout: int = 120, data: dict = None) -> str:
        """格式化扫荡报告

        Args:
            timeout: 超时秒数（仅在未提供 data 时重新扫荡）
            data: 已有的扫荡结果，传入则跳过重新扫荡
        """
        if data is None:
            data = self.hunt(timeout=timeout)

        lines = []
        lines.append("=" * 64)
        lines.append("  策略猎手部门 --- 扫荡报告")
        lines.append(f"  时间: {time.strftime('%Y-%m-%d %H:%M:%S')}")
        lines.append("=" * 64)

        # ===== GitHub 开源策略 =====
        lines.append(f"\n{'─' * 64}")
        lines.append("  [GitHub] 开源策略")
        lines.append(f"{'─' * 64}")
        gh = data.get("github", {})
        if gh.get("status") == "ok":
            repos = gh.get("repos", [])
            lines.append(f"  找到 {gh.get('count', 0)} 个仓库")
            for r in repos[:10]:
                types = ", ".join(r.get("strategy_types", []))
                lines.append(f"  [*] {r['stars']:>4}  {r['name']}")
                lines.append(f"      {r.get('description', '')[:100]}")
                lines.append(f"      {r['url']}  [{types}]")
        else:
            lines.append(f"  [!] 不可用: {gh.get('error', '未知错误')}")

        # ===== 学术论文 =====
        lines.append(f"\n{'─' * 64}")
        lines.append("  [arXiv] 学术论文")
        lines.append(f"{'─' * 64}")
        papers_data = data.get("papers", {})
        if papers_data.get("status") == "ok":
            papers = papers_data.get("papers", [])
            lines.append(f"  找到 {papers_data.get('count', 0)} 篇论文")
            for p in papers[:8]:
                flag = "[A]" if p.get("actionable") else "   "
                authors = ", ".join(p.get("authors", [])[:3])
                lines.append(f"  {flag} {p.get('title', '')[:80]}")
                lines.append(f"      {authors} | {p.get('category', '')}")
        else:
            lines.append(f"  [!] 不可用: {papers_data.get('error', '未知错误')}")

        # ===== FMZ 发明者量化 =====
        lines.append(f"\n{'─' * 64}")
        lines.append("  [FMZ] 发明者量化策略")
        lines.append(f"{'─' * 64}")
        fmz = data.get("fmz", {})
        if fmz.get("status") == "ok":
            strategies = fmz.get("strategies", [])
            sources = fmz.get("sources_used", [])
            lines.append(f"  找到 {fmz.get('count', 0)} 个策略 (来源: {', '.join(sources)})")
            for s in strategies[:8]:
                types = ", ".join(s.get("type", []))
                lines.append(f"  [S] {s.get('name', '')[:60]}")
                if s.get("description"):
                    lines.append(f"      {s.get('description', '')[:100]}")
                lines.append(f"      {s.get('url', '')}  [{types}]")
        else:
            lines.append(f"  [!] 不可用: {fmz.get('error', '未知错误')}")

        # ===== 政要交易 =====
        lines.append(f"\n{'─' * 64}")
        lines.append("  [Capitol Trades] 政要交易")
        lines.append(f"{'─' * 64}")
        wt = data.get("whale_trades", {})
        if wt.get("status") == "ok":
            trades = wt.get("trades", [])
            signals = wt.get("signals", [])
            lines.append(f"  找到 {wt.get('count', 0)} 条交易")

            if signals:
                lines.append(f"\n  [Signal] 聚合信号:")
                for s in signals[:5]:
                    icon = "[B]" if s["direction"] == "strong_buy" else "[S]"
                    lines.append(f"  {icon} {s['stock']}: {s['reason']}")

            lines.append(f"\n  最新交易:")
            for t in trades[:8]:
                icon = "[B]" if t.get("transaction") == "buy" else "[S]"
                pol = t.get("politician", "?")[:20]
                amt = t.get("amount_range", "")
                lines.append(f"  {icon} {pol:20s} {t.get('stock',''):6s} {t.get('transaction',''):4s} {amt:15s} {t.get('date','')}")
        else:
            lines.append(f"  [!] 不可用: {wt.get('error', '未知错误')}")

        # ===== 耗时 =====
        lines.append(f"\n{'─' * 64}")
        lines.append("  耗时")
        lines.append(f"{'─' * 64}")
        for name, t in data.get("timing", {}).items():
            lines.append(f"  . {name}: {t}")

        lines.append(f"\n{'═' * 64}")
        return "\n".join(lines)

    def _safe_hunt(self, name: str, scavenger):
        t0 = time.time()
        try:
            result = scavenger.hunt()
        except Exception as e:
            result = {"status": "error", "error": str(e)}
        elapsed = time.time() - t0
        return name, result, elapsed

    @staticmethod
    def _summarize(data: dict) -> dict:
        summary = {}

        gh = data.get("github", {})
        if gh.get("status") == "ok":
            repos = gh.get("repos", [])
            summary["github_repos_found"] = gh.get("count", 0)
            if repos:
                summary["github_top_repo"] = repos[0]["name"]
                summary["github_top_stars"] = repos[0]["stars"]

        papers = data.get("papers", {})
        if papers.get("status") == "ok":
            summary["papers_found"] = papers.get("count", 0)
            actionable = sum(1 for p in papers.get("papers", []) if p.get("actionable"))
            summary["papers_actionable"] = actionable

        wt = data.get("whale_trades", {})
        if wt.get("status") == "ok":
            summary["whale_trades_found"] = wt.get("count", 0)
            summary["whale_signals"] = len(wt.get("signals", []))

        fmz = data.get("fmz", {})
        if fmz.get("status") == "ok":
            summary["fmz_strategies_found"] = fmz.get("count", 0)
            summary["fmz_sources"] = fmz.get("sources_used", [])

        return summary
