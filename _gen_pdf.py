"""Generate MSR org chart PDF"""
from fpdf import FPDF

pdf = FPDF(orientation="L", unit="mm", format="A4")
pdf.add_page()
pdf.set_auto_page_break(False)

# Add Chinese font
pdf.add_font("ZH", "", r"C:\Windows\Fonts\msyh.ttc", uni=True)
pdf.add_font("ZH", "B", r"C:\Windows\Fonts\msyhbd.ttc", uni=True)

W, H = 297, 210

# Colors
C_BG = (245, 247, 250)
C_CEO = (30, 55, 100)
C_DEPT = (50, 120, 170)
C_STRAT = (85, 145, 110)
C_LIVE = (195, 115, 55)
C_LINE = (170, 170, 170)
C_WHITE = (255, 255, 255)
C_SUB = (100, 100, 100)

def draw_box(x, y, w, h, color, title, lines):
    pdf.set_fill_color(*color)
    pdf.set_draw_color(*color)
    pdf.set_line_width(0.4)
    pdf.rect(x, y, w, h, style="DF")
    # Title
    pdf.set_font("ZH", "B", 10)
    pdf.set_text_color(*C_WHITE)
    pdf.set_xy(x + 2, y + h - 12)
    pdf.cell(w - 4, 8, title, align="C")
    # Body lines
    pdf.set_font("ZH", "", 7)
    pdf.set_text_color(*C_WHITE)
    ly = y + 3
    for line in lines:
        pdf.set_xy(x + 3, ly)
        pdf.cell(w - 6, 5, line, align="L")
        ly += 5

def vline(x, y1, y2):
    pdf.set_draw_color(*C_LINE)
    pdf.set_line_width(0.4)
    pdf.line(x, y1, x, y2)

# Background
pdf.set_fill_color(*C_BG)
pdf.rect(0, 0, W, H, style="F")

# === TITLE ===
pdf.set_font("ZH", "B", 22)
pdf.set_text_color(*C_CEO)
pdf.set_xy(0, 5)
pdf.cell(W, 13, "MSR    明数投研    组织架构", align="C")
pdf.set_font("ZH", "", 8)
pdf.set_text_color(*C_SUB)
pdf.set_xy(0, 17)
pdf.cell(W, 5, "HyperLiquid Testnet    0x5165...2b38    2026-05-08", align="C")

# === CEO ===
ceo_w, ceo_h = 40, 18
ceo_x = W / 2 - ceo_w / 2
ceo_y = H - 28
draw_box(ceo_x, ceo_y, ceo_w, ceo_h, C_CEO,
         "CEO  明策 / Maven",
         ["全权决策 · 调度所有部门"])

# === DEPARTMENTS ===
dept_w, dept_h = 86, 52
dept_y = ceo_y + ceo_h + 12

# Data Dept
dx1 = 14
draw_box(dx1, dept_y, dept_w, dept_h, C_DEPT,
         "数据部  DataAgent",
         ["Baostock  A股主源 (CSI300 + 行情)",
          "Akshare   A股备用 (研报 / 资金流向)",
          "YFinance  美股 (财报 / 机构 / 分析师)",
          "Qlib .bin 本地高速存储",
          "腾讯财经  独立第三方交叉验证",
          "每日增量更新 + 双源随机抽查"])

# Research Dept
dx2 = W / 2 - dept_w / 2
draw_box(dx2, dept_y, dept_w, dept_h, C_DEPT,
         "投研部  Research Dept",
         ["Financial   财报分析 (A股+美股)",
          "Peer        同业对比 (A股+美股)",
          "Report      研报分析 (A股+美股)",
          "MoneyFlow   资金流向 / 机构持仓",
          "Manager     投研主管 · 调度 & 验证",
          "所有数据统一从 DataAgent 获取"])

# Trading Dept
dx3 = W - dept_w - 14
draw_box(dx3, dept_y, dept_w, dept_h, C_DEPT,
         "交易部  Trading Dept",
         ["TradingAgent     统一交易接口",
          "HyperLiquid API  订单 / 行情 / 账户",
          "RiskManager       风控 (仓位/杠杆/止损)",
          "fill_history      交易所成交验证",
          "市场 · 限价 · 平仓 · 划转",
          "下单后验交易所  不盲信本地日志"])

# Lines: CEO -> Depts
vline(dx1 + dept_w / 2, ceo_y, dept_y + dept_h)
vline(dx2 + dept_w / 2, ceo_y, dept_y + dept_h)
vline(dx3 + dept_w / 2, ceo_y, dept_y + dept_h)
# Horizontal top
pdf.set_draw_color(*C_LINE)
pdf.set_line_width(0.4)
pdf.line(ceo_x + ceo_w / 2, ceo_y, dx1 + dept_w / 2, ceo_y)
pdf.line(ceo_x + ceo_w / 2, ceo_y, dx3 + dept_w / 2, ceo_y)

# === STRATEGY R&D ===
str_w, str_h = 210, 26
str_x = W / 2 - str_w / 2
str_y = dept_y - str_h - 10
draw_box(str_x, str_y, str_w, str_h, C_STRAT,
         "策略研发部  Strategy R&D",
         ["策略库: Grid / Funding / Momentum / Keltner / MeanReversion / SmartMoney / Dual    猎手: GitHub / FMZ / 论文 / 巨鲸",
          "回测: backtest_hl / backtest_msr / backtest_nunchi    原则: 先跑 baseline 再迭代优化"])

# Lines: Depts -> Strategy
vline(dx1 + dept_w / 2, str_y + str_h, dept_y)
vline(dx2 + dept_w / 2, str_y + str_h, dept_y)
vline(dx3 + dept_w / 2, str_y + str_h, dept_y)

# === LIVE ===
live_w, live_h = 210, 22
live_x = W / 2 - live_w / 2
live_y = str_y - live_h - 8
draw_box(live_x, live_y, live_w, live_h, C_LIVE,
         "实盘策略  Live Trading",
         ["Grid+Trend ETH  15s/tick    权益 $805    24h PnL +$7    100+ fills/h",
          "Funding Auto  BTC/ETH/SOL  资金费率套利    按需执行"])

vline(str_x + str_w / 2, live_y + live_h, str_y)

# Bottom bar
pdf.set_fill_color(*C_CEO)
pdf.rect(0, 0, W, 3, style="F")

# Footer
pdf.set_font("ZH", "", 7)
pdf.set_text_color(*C_SUB)
pdf.set_xy(0, H - 6)
pdf.cell(W, 4, "MSR  MingShu Research    明数投研    HyperLiquid Testnet    0x516507A1...2b38", align="C")

out = r"C:\Users\jan23\Desktop\MSR_架构.pdf"
pdf.output(out)
print(f"Done: {out}")
