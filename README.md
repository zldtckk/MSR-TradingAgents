# MSR-TradingAgents

<div align="center">

**明数投研科技 (MSRTAI) — AI 驱动的全栈量化交易多智能体系统**

62 个模块 · ~13,000 行 Python · 5 大智能部门协同作战

</div>

---

## 这不是回测框架，这是一个 AI 交易公司

MSR-TradingAgents 模拟了一家真实量化对冲基金的完整组织架构。每一个 Agent 不是一个函数调用——它是一个独立决策的部门，拥有自己的数据源、分析逻辑和输出标准。部门之间有信息不对称，主管有独立验证能力，批判者有权挑战任何结论。

```
                         ┌──────────────────┐
                         │   CEO / 风控层    │
                         │  RiskAgent 守护   │
                         └────────┬─────────┘
                                  │
       ┌──────────────────────────┼──────────────────────────┐
       │                          │                          │
       ▼                          ▼                          ▼
┌─────────────┐    ┌──────────────────────┐    ┌──────────────────┐
│  DataAgent  │───▶│     研究部 (5 Agents)  │───▶│   策略猎手        │
│  数据中台    │    │  ManagerAgent 主管    │    │  HunterAgent 主管 │
│             │    │  + CriticAgent 批判者  │    │  4 个 Scavenger   │
│ baostock    │    │                      │    │                  │
│ akshare     │    │ · ReportAgent 研报    │    │ · GitHub搜寻     │
│ 腾讯财经     │    │ · Financial 财报     │    │ · 论文搜寻       │
│ yfinance    │    │ · Peer 同业对比       │    │ · 巨鲸追踪       │
│             │    │ · MoneyFlow 资金流向  │    │ · FMZ策略库      │
└──────┬──────┘    └──────────┬───────────┘    └────────┬─────────┘
       │                      │                        │
       │                      ▼                        │
       │           ┌──────────────────┐                │
       └──────────▶│  Qlib 回测引擎    │◀───────────────┘
                   │  LightGBM+TopK   │
                   │  Alpha158 因子    │
                   │  4655 A股覆盖     │
                   └────────┬─────────┘
                            │
                            ▼
                   ┌──────────────────┐
                   │    交易引擎       │
                   │  HyperLiquid DEX │
                   │                  │
                   │ · Hydra 九头蛇    │
                   │ · RiskManager    │
                   │ · TradeMemory    │
                   └──────────────────┘
```

---

## 五大部门

### 1. DataAgent — 数据中台

> "所有外部数据统一从这里拿，不走后门。"

| 数据源 | 用途 | 状态 |
|--------|------|------|
| **baostock** | A股日线/财务/分钟 | 主力 |
| **akshare** | 实时行情/板块/资金流向 | 辅助 |
| **腾讯财经 HTTP API** | 价格交叉验证 | 独立验证 |
| **yfinance** | 美股数据 | 扩展 |

- **增量更新**：`daily_update.py` + Windows Task Scheduler，每天 8:30 自动运行
- **交叉验证**：DataAgent 内置 `verify_data()` 能力，多源对账，差异超过阈值自动告警
- **Qlib 输出**：数据自动转换为 Qlib 二进制格式，覆盖 4655 只 A 股 + 加密货币

### 2. 研究部 — 5 个分析师 + 1 个批判者

> "主管不盲从下属，每个结论都要经过独立验证和批判审查。"

**研究流程**：

```
4 Agent 并行分析 → CriticAgent 批判挑战 → Manager 独立验证 → 交叉验证 → 综合风控
```

| Agent | 职责 | 数据来源 |
|-------|------|---------|
| **ReportAgent** | 券商研报聚合，评级分布，目标价分析 | 东方财富(CN) + yfinance(US) |
| **FinancialAgent** | 三张表解读，ROE/毛利率/负债率趋势 | baostock 财务 |
| **PeerAgent** | 同业估值对比，PE/PB 分位 | akshare 行业板块 |
| **MoneyFlowAgent** | 主力/小单/中单净流入，北向资金 | 东方财富资金流向 |
| **ManagerAgent** | 调度 + 独立验证 + 交叉验证 + 综合风险 | 腾讯财经 HTTP API |
| **CriticAgent** | 逻辑漏洞检测，数据矛盾发现，羊群效应预警 | 纯规则，不调 LLM |

**关键设计**：
- **独立验证链**：ManagerAgent 直接从腾讯财经查价格，不依赖子 Agent 的数据源
- **标准化 Schema**（P4）：所有数值输出 `float` + `_display` 双字段，消除字符串解析
- **CriticAgent 零 LLM 成本**：纯规则引擎，在子 Agent 输出后立即挑战每个结论

### 3. 策略猎手 — 全球策略搜寻

> "从 GitHub、学术论文、链上巨鲸、FMZ 社区四个维度搜刮一切可盈利策略。"

| Scavenger | 搜寻范围 | 产出 |
|-----------|---------|------|
| **GitHubScavenger** | GitHub 开源量化项目 | 可复现策略代码 |
| **PaperScavenger** | arXiv / SSRN 量化论文 | 策略逻辑摘要 |
| **WhaleTracker** | 链上巨鲸地址行为 | 聪明钱动向 |
| **FMZScavenger** | FMZ 社区 350+ 策略 | 实战策略库 |

- `hunt_strategies.py --quick`：快速扫荡模式
- `hunt_strategies.py --json`：JSON 结构输出，接后续回测

### 4. 回测引擎 — Qlib + LightGBM

> "4655 只 A 股，Alpha158 因子库，先跑通再优化。"

| 组件 | 配置 |
|------|------|
| **框架** | Qlib 0.9.7 |
| **模型** | LightGBM + TopkDropoutStrategy (topk=50, n_drop=5) |
| **因子** | Alpha158 |
| **覆盖** | 4655 A股 + 加密货币 + 美股 |
| **数据更新** | 每日增量，Windows Task Scheduler |

### 5. 交易引擎 — HyperLiquid DEX

> "测试网先行，主网只读。真实资金，真实风控。"

**运行中策略**：

| 策略 | 状态 | 描述 |
|------|------|------|
| **Hydra 九头蛇** | 🟢 运行中 | 5头 ETH 多头马丁格尔，3层×2倍，3%止盈/5%硬止损 |

**风控体系（双层）**：

| 层级 | 组件 | 职责 |
|------|------|------|
| **规则层** | RiskManager | 仓位上限、杠杆检查、保证金率、滑点、止损止盈 |
| **智能层** | RiskAgent | 日亏损 $25 上限、日交易 50 笔上限、总回撤 15% 红线、紧急止损 10% |

**复盘系统**：

TradeMemory 记录每笔交易的完整生命周期（开仓→加层→平仓→盈亏），持久化到 `~/.tradingagents/memory/trades.json`，自动生成周度 Markdown 复盘报告。

---

## 安全 & 风控红线

| 规则 | 说明 |
|------|------|
| **测试网优先** | 所有实盘操作在 HyperLiquid testnet 执行，主网只读 |
| **私钥保护** | 使用环境变量管理，`.env` 已加入 `.gitignore` |
| **同币种单策略** | 同一币种绝不运行两个策略（避免对冲互损） |
| **自主交易权限** | 测试网日常操作无需确认，触及 6 种红线才汇报 |
| **交易所权威** | 交易核实以交易所 fill history 为唯一真相 |

---

## 快速开始

```bash
git clone https://github.com/zldtckk/MSR-TradingAgents.git
cd MSR-TradingAgents

# 配置环境
cp .env.example .env
# 编辑 .env 填入 HYPERLIQUID_PRIVATE_KEY

# 运行 Hydra 策略
python hydra_live.py

# 每日数据更新
python daily_update.py

# 策略狩猎
python hunt_strategies.py --quick

# 投研分析
python -c "from research import ManagerAgent; m = ManagerAgent(); print(m.report('300476'))"

# 策略巡检
python health_check.py --patrol
```

---

## 项目结构

```
quant_trading/
├── data_agent/          # 数据中台 (DataAgent + 多源适配)
├── research/            # 研究部 (Manager + 4子Agent + Critic)
│   └── agents/          # Report / Financial / Peer / MoneyFlow / Critic
├── strategy_hunter/     # 策略猎手 (Hunter + 4 Scavenger)
│   └── agents/          # GitHub / Paper / Whale / FMZ
├── trading_agent/       # 交易引擎 (Agent + RiskManager + RiskAgent + TradeMemory)
│   └── clients/         # HyperLiquid 客户端
├── strategies/          # 策略库 (Grid / Momentum / MeanRev / Keltner / Funding)
├── backtest_*.py        # 回测入口 (A股 / Crypto / Hydra / HL)
├── hydra_live.py        # 实盘 Hydra 九头蛇
├── health_check.py      # 零 API 策略巡检
├── daily_update.py      # 每日数据增量
├── hunt_strategies.py   # 策略狩猎入口
└── trade.py             # 交易启动入口
```

---

## 设计哲学

> "让 AI 独立决策，用数据验证逻辑。"

- **收敛胜于发散**：所有外部数据走 DataAgent 统一入口，不设后门
- **质疑是义务**：ManagerAgent 必须独立验证下属结论，CriticAgent 必须找出漏洞
- **先跑通再优化**：新策略先跑 baseline，不要过早优化
- **规则优先于模型**：风控用确定性规则，不依赖 LLM 判断
- **交易所是唯一真相**：交易状态以链上 fill history 为准，本地日志仅供参考

---

## License

Proprietary — 明数投研科技 (MSRTAI) © 2026
