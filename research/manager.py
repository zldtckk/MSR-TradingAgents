"""
Manager Agent — 投研主管

职责:
  1. 调度 4 个子 Agent 并行搜集信息（全部走 DataAgent 统一数据出口）
  2. 独立验证 → 自己从第三方源抽查数据真实性，不依赖下属
  3. 交叉验证 → 找出子 Agent 之间的矛盾点
  4. 质疑 → 不盲从，给出独立判断和风险提示
  5. 汇总 → 输出完整投研报告
"""
from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

from data_agent import DataAgent
from .agents.report_agent import ReportAgent
from .agents.financial_agent import FinancialAgent
from .agents.peer_agent import PeerAgent
from .agents.moneyflow_agent import MoneyFlowAgent
from .agents.critic_agent import CriticAgent


class ManagerAgent:
    """投研主管 Agent"""

    def __init__(self, max_workers: int = 4, data_agent=None):
        """初始化

        Args:
            data_agent: 外部传入 DataAgent 实例。不传则自动创建。
        """
        self._da = data_agent or DataAgent()

        self._agents = {
            "研报解读": ReportAgent(data_agent=self._da),
            "财报解读": FinancialAgent(data_agent=self._da),
            "同业对比": PeerAgent(data_agent=self._da),
            "资金流向": MoneyFlowAgent(data_agent=self._da),
        }
        self._critic = CriticAgent(data_agent=self._da)
        self._max_workers = max_workers

    # ========================
    # 公开 API
    # ========================

    def research(self, stock_code: str, timeout: int = 60) -> dict:
        """全量分析 → 调度 + 验证 + 质疑

        Args:
            stock_code: 股票代码，如 "300476"
            timeout: 超时秒数

        Returns:
            {
                "stock_code": str,
                "results": {子Agent名: data},
                "critiques": {子Agent名: {critique, severity, issues}},
                "independent_verification": {主管独立验证结果},
                "cross_validation": [交叉验证发现],
                "risks": [风险提示],
                "data_quality": {数据质量},
                "timing": {耗时},
            }
        """
        result = {
            "stock_code": stock_code,
            "results": {},
            "errors": {},
            "critiques": {},
            "independent_verification": {},
            "cross_validation": [],
            "risks": [],
            "data_quality": {},
            "timing": {},
        }

        # 1. 并行调度子 Agent
        with ThreadPoolExecutor(max_workers=self._max_workers) as pool:
            futures = {}
            for name, agent in self._agents.items():
                futures[pool.submit(self._safe_analyze, name, agent, stock_code)] = name

            for future in as_completed(futures, timeout=timeout):
                name = futures[future]
                try:
                    name, data, elapsed = future.result()
                    result["results"][name] = data
                    result["timing"][name] = f"{elapsed:.1f}s"
                except Exception as e:
                    result["errors"][name] = str(e)
                    result["timing"][name] = "error"

        # 2. Critic 批判 — 挑战每个 Agent 的结论
        t0 = time.time()
        for name, data in result["results"].items():
            other_results = {k: v for k, v in result["results"].items() if k != name}
            result["critiques"][name] = self._critic.challenge(name, data, other_results)
        result["timing"]["critic"] = f"{time.time() - t0:.1f}s"

        # 3. 主管独立验证 — 自己从第三方源抽查
        result["independent_verification"] = self._independent_verify(stock_code)

        # 4. 交叉验证
        result["cross_validation"] = self._cross_validate(result["results"], stock_code)

        # 5. 数据质量
        result["data_quality"] = self._assess_data_quality(result["results"], result["independent_verification"])

        # 6. 风险
        result["risks"] = self._assess_risks(result["results"], result["cross_validation"], result["independent_verification"], result["critiques"])

        return result

    def report(self, stock_code: str) -> str:
        """完整投研报告"""
        data = self.research(stock_code)

        lines = []
        lines.append("=" * 64)
        lines.append("  投研报告")
        lines.append(f"  标的: {stock_code}")
        lines.append(f"  时间: {time.strftime('%Y-%m-%d %H:%M')}")
        lines.append("=" * 64)

        # 子报告
        for agent_name in ["研报解读", "财报解读", "同业对比", "资金流向"]:
            lines.append(f"\n{'─' * 64}")
            lines.append(f"  【{agent_name}】")
            lines.append(f"{'─' * 64}")
            agent_result = data["results"].get(agent_name, {})
            if agent_result and agent_result.get("status") == "ok":
                summary_fn = getattr(self._agents[agent_name], "summary", None)
                if summary_fn:
                    try:
                        lines.append(summary_fn(stock_code))
                    except Exception:
                        lines.append("  (摘要生成失败)")
            else:
                lines.append(f"  ⚠ 不可用: {data['errors'].get(agent_name, '无数据')}")

        # Critic 批判结果
        critiques = data.get("critiques", {})
        if critiques:
            lines.append(f"\n{'─' * 64}")
            lines.append("  批判者审查（逻辑漏洞 & 数据矛盾检测）")
            lines.append(f"{'─' * 64}")
            for agent_name, c in critiques.items():
                severity = c.get("severity", "none")
                tag = {"high": "[严重]", "medium": "[注意]", "low": "[轻]", "none": "[✓]"}.get(severity, "[?]")
                lines.append(f"  {tag} {agent_name}: {c.get('critique', '无')}")

        # 独立验证结果
        iv = data.get("independent_verification", {})
        if iv:
            lines.append(f"\n{'─' * 64}")
            lines.append("  主管独立验证（数据真实性抽查）")
            lines.append(f"{'─' * 64}")
            for src_name, src_data in iv.get("sources", {}).items():
                close_val = src_data.get("close", "N/A")
                date_val = src_data.get("date", "N/A")
                lines.append(f"  · {src_name}: 收盘 {close_val} (日期: {date_val})")
            ver = iv.get("verification", {})
            if ver:
                status = ver.get("status", "UNKNOWN")
                diff = ver.get("diff_pct", "N/A")
                lines.append(f"  -> 验证结果: {status} (差异 {diff}%)")

        # 交叉验证
        lines.append(f"\n{'─' * 64}")
        lines.append("  主管交叉验证")
        lines.append(f"{'─' * 64}")
        for cv in data.get("cross_validation", []):
            tag = {"contradiction": "[矛盾]", "warning": "[警告]", "consistency": "[一致]", "info": "[信息]"}.get(
                cv["type"], "[?]"
            )
            lines.append(f"  {tag} {cv.get('message', '')}")

        # 风险
        lines.append(f"\n{'─' * 64}")
        lines.append("  主管风险提示")
        lines.append(f"{'─' * 64}")
        for r in data.get("risks", []):
            lines.append(f"  ! {r}")

        lines.append(f"\n{'═' * 64}")
        lines.append(f"  END  耗时: {', '.join(f'{k}: {v}' for k, v in data['timing'].items())}")

        return "\n".join(lines)

    # ========================
    # 独立验证（主管亲自查）
    # ========================

    def _independent_verify(self, stock_code: str) -> dict:
        """主管独立抽查 — 从 DataAgent 的 verify 能力拿结果

        不依赖任何子Agent，主管自己调 DataAgent 的第三方源验证。
        模拟真实投研主管自己查一遍原始数据。
        """
        result = {
            "verified_at": datetime.now().strftime("%H:%M:%S"),
            "sources": {},
            "verification": {},
        }

        # 1. 验证价格数据
        price_check = self._da.verify_data(stock_code, "price")
        if price_check:
            result["sources"].update(price_check.get("sources", {}))
            pv = price_check.get("verification", {})
            if pv:
                result["verification"]["price"] = pv

        # 2. 验证财务数据
        fin_check = self._da.verify_data(stock_code, "financial")
        if fin_check:
            fv = fin_check.get("verification", {})
            if fv:
                result["verification"]["financial"] = fv

        return result

    # ========================
    # 交叉验证
    # ========================

    def _cross_validate(self, results: dict, stock_code: str) -> list:
        findings = []

        r_report = results.get("研报解读", {})
        r_fin = results.get("财报解读", {})
        r_money = results.get("资金流向", {})

        # 1. 评级 vs 资金
        ratings = r_report.get("rating_distribution", {})
        if ratings and isinstance(ratings, dict):
            total = sum(ratings.values()) if all(isinstance(v, (int, float)) for v in ratings.values()) else 0
            positive = sum(v for k, v in ratings.items() if isinstance(k, (int, float)) and k <= 3)
            if total > 0 and positive / total > 0.6:
                flow = r_money.get("individual_flow", {}).get("latest", {})
                main_net = flow.get("main_net", 0)
                if isinstance(main_net, (int, float)) and main_net < -0.5:
                    display = flow.get("main_net_display", f"{main_net}亿")
                    findings.append({"type": "contradiction", "message": f"研报{positive}/{total}看多，但主力净流出{display}"})

        # 2. 研报预测 vs 财报实际
        fin_abs = r_fin.get("abstract", {})
        np_row = fin_abs.get("latest_year", {}).get("net_profit")
        np_q = fin_abs.get("latest_quarter", {}).get("net_profit")
        if isinstance(np_row, (int, float)) and isinstance(np_q, (int, float)) and np_row != 0:
            annualized = np_q * 4
            diff = (annualized - np_row) / np_row * 100
            if abs(diff) > 20:
                findings.append({"type": "warning", "message": f"Q1年化净利润({annualized:.1f}亿) vs 上年({np_row:.1f}亿)，变动{diff:+.1f}%"})

        return findings

    def _assess_data_quality(self, results: dict, iv: dict) -> dict:
        quality = {"stale_data": [], "missing_fields": [], "data_source_notes": []}

        for name, data in results.items():
            if data.get("status") not in ("ok", "empty"):
                quality["missing_fields"].append(f"{name}: {data.get('error', '失败')}")
            else:
                quality["data_source_notes"].append(f"{name}: {data.get('source', '?')}")

        # 引用独立验证结果
        pv = iv.get("verification", {}).get("price", {})
        if pv.get("status") == "FAIL":
            quality["stale_data"].append(f"价格数据验证失败, 差异 {pv.get('diff_pct', '?')}%")

        return quality

    def _assess_risks(self, results: dict, cross_validation: list, iv: dict, critiques: dict = None) -> list:
        risks = []

        # 研报集中
        r_report = results.get("研报解读", {})
        ratings = r_report.get("rating_distribution", {})
        if isinstance(ratings, dict):
            total = sum(v for v in ratings.values() if isinstance(v, (int, float)))
            positive = sum(v for k, v in ratings.items() if isinstance(k, (int, float)) and k <= 3)
            if total > 5 and positive / total > 0.9:
                risks.append(f"研报评级过于集中 ({positive}/{total})，羊群效应风险")

        # 验证失败
        pv = iv.get("verification", {}).get("price", {})
        if pv.get("status") == "FAIL":
            risks.append(f"价格数据交叉验证失败 (差异{pv.get('diff_pct','?')}%)")

        # Critic 发现的严重问题
        if critiques:
            for name, c in critiques.items():
                if c.get("severity") == "high":
                    for issue in c.get("issues", []):
                        risks.append(f"[Critic/{name}] {issue}")

        return risks

    def _safe_analyze(self, name: str, agent, stock_code: str):
        t0 = time.time()
        try:
            result = agent.analyze(stock_code)
        except Exception as e:
            result = {"status": "error", "error": str(e)}
        elapsed = time.time() - t0
        return name, result, elapsed
