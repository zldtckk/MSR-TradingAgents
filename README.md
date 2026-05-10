# MSR-TradingAgents

明数投研科技 (MSRTAI) — AI 驱动的量化交易多 Agent 系统。

## 架构

```
DataAgent → 回测层(Qlib) → 研究层(5 Agents) → 策略猎手 → 交易引擎(HyperLiquid)
```

### 数据层
- `data_agent/` — 统一数据入口，baostock + akshare + 腾讯财经

### 研究层
- `research/` — ManagerAgent 主管 + 4 研究 Agents + CriticAgent 批判者

### 策略猎手
- `strategy_hunter/` — GitHub/论文/巨鲸/FMZ 策略搜寻

### 交易层
- `trading_agent/` — HyperLiquid DEX 交易 + RiskAgent 风控 + TradeMemory 复盘

## 快速开始

```bash
# 设置环境变量
cp .env.example .env
# 编辑 .env 填入你的 HYPERLIQUID_PRIVATE_KEY

# 运行 Hydra 策略
python hydra_live.py
```

## 安全

- **绝不提交 `.env` 或私钥到 Git**
- 所有策略在 HyperLiquid testnet 运行
- 主网只读模式

## License

Proprietary — 明数投研科技 (MSRTAI) © 2026
