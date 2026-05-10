"""
投研 Agent 系统

5个 Agent 分工:
  1. ManagerAgent     — 主管，调度其余4个 Agent，汇总报告
  2. ReportAgent      — 研报解读 (机构观点、目标价、盈利预测)
  3. FinancialAgent   — 财报解读 (营收、利润、现金流、ROE)
  4. PeerAgent        — 同业对比 (毛利率、市占率、增速)
  5. MoneyFlowAgent   — 资金流向分析 (主力/散户、北向、行业)

用法:
  from research import ManagerAgent
  mgr = ManagerAgent()
  result = mgr.research("300476")   # 全量分析
  print(mgr.report("300476"))       # 文本报告
"""
__version__ = "0.1.0"

from .manager import ManagerAgent
