"""
Critic Agent — 批判者

在 Manager 汇总之前，逐一挑战每个子 Agent 的核心结论。
只做逻辑质疑和数据一致性检查，不给自己的结论。
"""
from __future__ import annotations


class CriticAgent:
    """批判者 — 挑战研究结论，发现逻辑漏洞和数据矛盾"""

    def __init__(self, data_agent=None):
        self._data_agent = data_agent

    def challenge(self, agent_name: str, agent_result: dict, other_results: dict) -> dict:
        """挑战某个 Agent 的结论。

        Args:
            agent_name: 被挑战的 Agent 名称
            agent_result: 该 Agent 的分析结果
            other_results: 其他 Agent 的结果，用于交叉检查

        Returns:
            {"critique": str, "severity": "high"|"medium"|"low"|"none", "issues": [...]}
        """
        if agent_result.get("status") not in ("ok", "empty"):
            return {
                "critique": f"{agent_name} 数据获取失败，结论不可用",
                "severity": "high",
                "issues": [f"{agent_name} 返回状态: {agent_result.get('status', 'unknown')}"],
            }

        issues = []
        critiques = []

        # --- 研报解读 ---
        if agent_name == "研报解读":
            issues.extend(self._critique_report(agent_result))
        # --- 财报解读 ---
        elif agent_name == "财报解读":
            issues.extend(self._critique_financial(agent_result))
        # --- 同业对比 ---
        elif agent_name == "同业对比":
            issues.extend(self._critique_peer(agent_result))
        # --- 资金流向 ---
        elif agent_name == "资金流向":
            issues.extend(self._critique_moneyflow(agent_result, other_results))

        # 交叉检查：与其他 Agent 的结论是否矛盾
        issues.extend(self._cross_check(agent_name, agent_result, other_results))

        if not issues:
            return {
                "critique": f"{agent_name}: 未发现明显逻辑漏洞或数据矛盾",
                "severity": "none",
                "issues": [],
            }

        severity = self._assess_severity(issues)
        critique = f"{agent_name} 存在 {len(issues)} 个疑点:\n" + "\n".join(
            f"  · {i}" for i in issues
        )

        return {"critique": critique, "severity": severity, "issues": issues}

    # ── 各 Agent 特定检查 ──

    def _critique_report(self, result: dict) -> list:
        issues = []
        ratings = result.get("rating_distribution", {})
        if isinstance(ratings, dict):
            for k, v in ratings.items():
                if not isinstance(v, (int, float)):
                    issues.append(f"研报评级计数不是数字: {k} -> {v}")
            # 如果所有评级都指向同一方向，可能是选择性偏差
            if len(ratings) > 3:
                buy = sum(v for k, v in ratings.items() if str(k) in ("1", "2", "买入", "增持"))
                total = sum(v for v in ratings.values() if isinstance(v, (int, float)))
                if total > 5 and buy / total > 0.9:
                    issues.append(f"研报评级过度集中 (买入比例 {buy}/{total})，可能忽略负面观点")
        return issues

    def _critique_financial(self, result: dict) -> list:
        issues = []
        abstract = result.get("abstract", {})
        indicators = result.get("indicators", {}).get("latest", {})

        # 检查是否有关键数据缺失
        ly = abstract.get("latest_year", {})
        if ly and not ly.get("net_profit"):
            issues.append("缺少年报净利润数据")
        if ly and not ly.get("revenue"):
            issues.append("缺少年报营收数据")

        # 指标合理性：ROE 和负债率不能同时异常高
        roe = indicators.get("roe")
        debt = indicators.get("debt_ratio")
        if roe is not None and debt is not None and roe > 30 and debt > 80:
            issues.append(f"ROE({roe}%)和负债率({debt}%)同时偏高，高ROE可能来自高杠杆而非经营能力")
        if roe is not None and roe < -50:
            issues.append(f"ROE {roe}% 严重为负，公司盈利能力堪忧")

        return issues

    def _critique_peer(self, result: dict) -> list:
        issues = []
        peers = result.get("peers", [])
        if isinstance(peers, list) and len(peers) == 0:
            issues.append("同业对比未找到可比公司")
        # 检查估值指标的合理性
        metrics = result.get("metrics", {})
        if isinstance(metrics, dict) and not metrics:
            issues.append("同业对比缺少核心估值指标")
        return issues

    def _critique_moneyflow(self, result: dict, other_results: dict) -> list:
        issues = []
        flow = result.get("individual_flow", {}).get("latest", {})
        if not flow:
            issues.append("资金流向数据为空")
            return issues

        main_net = flow.get("main_net", "0")
        # 检查资金流向与研报方向是否一致（这个在 _cross_check 里做）
        return issues

    # ── 交叉检查 ──

    def _cross_check(self, agent_name: str, result: dict, others: dict) -> list:
        issues = []

        # 研报 vs 资金流向：方向一致性
        if agent_name == "研报解读":
            money = others.get("资金流向", {})
            money_flow = money.get("individual_flow", {}).get("latest", {})
            main_net = money_flow.get("main_net", 0)
            if isinstance(main_net, (int, float)):
                ratings = result.get("rating_distribution", {})
                if isinstance(ratings, dict):
                    total = sum(v for v in ratings.values() if isinstance(v, (int, float)))
                    buy = sum(v for k, v in ratings.items() if str(k) in ("1", "2", "买入", "增持"))
                    if total > 3 and buy / total > 0.7 and main_net < -1:
                        display = money_flow.get("main_net_display", f"{main_net}亿")
                        issues.append(f"与资金流向矛盾：研报看多但主力净流出 {display}")

        # 财报 vs 同业：如果财报显示亏损但同业估值正常，可能是选择性对比
        if agent_name == "财报解读":
            abstract = result.get("abstract", {})
            np_val = abstract.get("latest_year", {}).get("net_profit", 0)
            peer = others.get("同业对比", {})
            peer_pe = peer.get("target", {}).get("pe", "")
            if isinstance(np_val, (int, float)) and isinstance(peer_pe, (int, float)) and np_val < 0 and peer_pe > 0:
                issues.append(f"财报亏损但同业PE为正({peer_pe})，同业对比可能未考虑盈利差异")

        return issues

    def _assess_severity(self, issues: list) -> str:
        # 简单规则：包含"矛盾"或"缺失"关键词 → high
        for i in issues:
            if any(w in i for w in ("矛盾", "缺失", "严重", "亏损")):
                return "high"
        return "medium"
