"""
多种数据源拉取胜宏科技(300476.SZ)上一个交易日数据 + 横向对比
"""
import time, requests, json
from datetime import datetime, timedelta

PY = r"C:\Users\jan23\AppData\Roaming\Accio\pre-install\python\python.exe"
results = {}
errors = {}

# =============================================
# 1. baostock
# =============================================
print("[1] baostock ... ", end="", flush=True)
try:
    import baostock as bs
    lg = bs.login()
    if lg.error_code == '0':
        rs = bs.query_history_k_data_plus(
            "sz.300476",
            "date,open,high,low,close,volume,amount",
            start_date="2026-04-01",
            end_date="2026-05-04",
            frequency="d", adjustflag="2"
        )
        rows = []
        while rs.next():
            rows.append(rs.get_row_data())
        bs.logout()
        if rows:
            last = rows[-1]
            results["baostock"] = {
                "date": last[0],
                "open": float(last[1]), "high": float(last[2]),
                "low": float(last[3]), "close": float(last[4]),
                "volume_gu": int(float(last[5])),  # 股
                "amount": float(last[6]),           # 元
            }
            print(f"OK  date={last[0]} close={last[4]}")
    else:
        errors["baostock"] = f"login: {lg.error_msg}"
        print(f"FAIL {lg.error_msg}")
except Exception as e:
    errors["baostock"] = str(e)
    print(f"FAIL {e}")

# =============================================
# 2. akshare (东方财富源)
# =============================================
print("[2] akshare ... ", end="", flush=True)
try:
    import akshare as ak
    df = ak.stock_zh_a_hist(
        symbol="300476", period="daily",
        start_date="20260401", end_date="20260504",
        adjust="qfq"
    )
    if not df.empty:
        last = df.iloc[-1]
        # akshare 成交量单位是 手 (1手=100股)
        results["akshare"] = {
            "date": str(last["日期"]),
            "open": float(last["开盘"]), "high": float(last["最高"]),
            "low": float(last["最低"]), "close": float(last["收盘"]),
            "volume_shou": int(last["成交量"]),  # 手
            "volume_gu": int(last["成交量"]) * 100,  # 股
            "amount": float(last["成交额"]),
        }
        print(f"OK  date={last['日期']} close={last['收盘']}")
except Exception as e:
    errors["akshare"] = str(e)
    print(f"FAIL {e}")

# =============================================
# 3. 腾讯财经 qt.gtimg.cn
# =============================================
print("[3] 腾讯财经 ... ", end="", flush=True)
try:
    url = "http://qt.gtimg.cn/q=sz300476"
    resp = requests.get(url, timeout=10)
    resp.encoding = "gbk"
    raw = resp.text.strip()
    parts = raw.split("~")
    if len(parts) > 40:
        results["腾讯财经"] = {
            "date": parts[30][:8],       # 20260430
            "name": parts[1],
            "open": float(parts[5]), "high": float(parts[33]),
            "low": float(parts[34]), "close": float(parts[3]),
            "volume_shou": int(parts[6]),  # 手
            "volume_gu": int(parts[6]) * 100,
            "amount": float(parts[37]) * 10000,  # 单位: 万元
        }
        print(f"OK  date={parts[30][:8]} close={parts[3]}")
except Exception as e:
    errors["腾讯财经"] = str(e)
    print(f"FAIL {e}")

# =============================================
# 4. tushare (需要token)
# =============================================
print("[4] tushare ... ", end="", flush=True)
try:
    import tushare as ts
    try:
        with open("C:/Users/jan23/quant_trading/tushare_token.txt", "r") as f:
            token = f.read().strip()
    except:
        token = None
    if token:
        pro = ts.pro_api(token)
        df = pro.daily(ts_code="300476.SZ",
                       start_date="20260401", end_date="20260504")
        if df is not None and not df.empty:
            last = df.iloc[0]
            results["tushare"] = {
                "date": last["trade_date"],
                "open": last["open"], "high": last["high"],
                "low": last["low"], "close": last["close"],
                "volume_gu": int(last["vol"]),
                "amount": last["amount"],
            }
            print(f"OK  date={last['trade_date']} close={last['close']}")
        else:
            print("no data")
    else:
        print("SKIP (需注册token)")
        results["tushare"] = {"note": "需注册token"}
except ImportError:
    print("SKIP (未安装)")
    results["tushare"] = {"note": "未安装"}
except Exception as e:
    errors["tushare"] = str(e)
    print(f"FAIL {e}")

# =============================================
# 5. mootdx (通达信协议)
# =============================================
print("[5] mootdx ... ", end="", flush=True)
try:
    from mootdx.quotes import Quotes
    client = Quotes.factory(market="std")
    # 9 = 日线, 300476 深市
    klines = client.bars(symbol="300476", frequency=9, start=0, count=30)
    if klines is not None and len(klines) > 0:
        last = klines[-1]
        results["mootdx"] = {
            "date": str(last['date'])[:10],
            "open": float(last['open']),
            "high": float(last['high']),
            "low": float(last['low']),
            "close": float(last['close']),
            "volume_gu": int(last['volume']),
            "amount": float(last['amount']),
        }
        print(f"OK  date={str(last['date'])[:10]} close={last['close']}")
    else:
        errors["mootdx"] = "no data"
        print("no data")
except ImportError:
    print("SKIP (未安装)")
    results["mootdx"] = {"note": "未安装"}
except Exception as e:
    errors["mootdx"] = str(e)
    print(f"FAIL {e}")

# =============================================
# 汇总对比
# =============================================
print("\n" + "=" * 80)
print("胜宏科技(300476.SZ) 上一个交易日数据对比")
print("=" * 80)

print(f"\n{'数据源':<12} {'日期':<12} {'收盘价':>8} {'最高':>8} {'最低':>8} {'成交量(股)':>14} {'成交额(元)':>16}")
print("-" * 80)

for name, r in results.items():
    if "close" in r:
        vol = r.get("volume_gu", r.get("volume", 0))
        amt = r.get("amount", 0)
        print(f"{name:<12} {str(r['date']):<12} {r['close']:>8.2f} {r['high']:>8.2f} {r['low']:>8.2f} {vol:>14,} {amt:>16,.0f}")
    else:
        print(f"{name:<12} {r.get('note', 'error')}")

print(f"\n备注:")
print(f"  - baostock: 成交量单位=股, 成交额=元")
print(f"  - akshare:  成交量原始单位=手(已转换为股)")
print(f"  - 腾讯财经:  成交量原始单位=手(已转换), 成交额原始单位=万元(已转换)")
print(f"  - 股票代码: 300476.SZ (深交所创业板)")

if errors:
    print(f"\n错误: {json.dumps(errors, ensure_ascii=False, indent=2)}")
