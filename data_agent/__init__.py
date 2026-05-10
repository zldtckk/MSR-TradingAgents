"""
数据代理 (Data Agent) — Qlib 的专属数据供给层

职责:
  1. 从最准确的数据源拉取 A 股行情数据
  2. 交叉验证数据一致性
  3. 写入 Qlib 二进制格式 (.bin)
  4. 增量更新（只拉新的交易日）
  5. 提供数据新鲜度报告

使用:
  from data_agent import DataAgent
  agent = DataAgent()
  agent.update()            # 增量更新到最新交易日
  agent.validate()          # 交叉验证
  agent.status()            # 数据状态报告
"""
__version__ = "0.1.0"

from .agent import DataAgent, get_agent
