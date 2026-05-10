"""
MSR Health Check — 每日健康检查 & 交易监控
用法: python health_check.py          # 完整检查
      python health_check.py --brief  # 仅摘要
"""
from __future__ import annotations

import os, sys, json, time
from pathlib import Path
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parent))
from trading_agent import TradingAgent


def fmt_time(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%m-%d %H:%M")


def fmt_pnl(val: float) -> str:
    color = "+" if val >= 0 else ""
    return f"{color}{val:+.2f}"


def patrol_check() -> int:
    """零API巡检：先查文件，正常则静默退出，异常才查账户。

    返回: 0=正常, 1=Hydra挂了, 2=账户异常
    """
    lock = Path.home() / "quant_trading" / ".hydra.lock"

    # 1) Hydra 存活检查（纯文件系统，0 API）
    lock_ok = lock.exists()
    pid_alive = False
    if lock_ok:
        try:
            pid = int(lock.read_text().strip())
            # Windows: 检查PID是否还在运行
            import ctypes
            import ctypes.wintypes
            PROCESS_QUERY_INFORMATION = 0x0400
            handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
            if handle:
                ctypes.windll.kernel32.CloseHandle(handle)
                pid_alive = True
        except Exception:
            pass

    hydra_alive = lock_ok and pid_alive

    if hydra_alive:
        return 0  # 静默，一切正常

    # 2) Hydra 疑似挂了，API 确认账户状态
    print(f"[巡检] Hydra 异常: lock={'OK' if lock_ok else 'MISSING'} pid_alive={pid_alive}")

    try:
        agent = TradingAgent(is_testnet=True)
        if not agent.connect():
            print("[巡检] 无法连接交易所")
            return 1

        acct = agent.get_account()
        if not acct:
            print("[巡检] 无法获取账户")
            return 1

        equity = acct.total_usd

        # 检查持仓集中度
        positions = acct.positions or []
        max_pct = 0
        for p in positions:
            if equity > 0:
                pos_notional = abs(p.size) * (p.entry_px or 0)
                pos_pct = pos_notional / equity
                max_pct = max(max_pct, pos_pct)

        alerts = []
        if equity < 750:
            alerts.append(f"权益过低: ${equity:.2f} < $750")
        if max_pct > 0.5:
            alerts.append(f"单币种仓位超50%: {max_pct*100:.1f}%")

        if alerts:
            for a in alerts:
                print(f"[巡检] !!! {a}")
            return 2

        print(f"[巡检] 账户正常: ${equity:.2f}, {len(positions)}持仓")
        return 1  # Hydra挂了但账户正常

    except Exception as e:
        print(f"[巡检] API检查失败: {e}")
        return 1


def health_check(brief: bool = False) -> dict:
    agent = TradingAgent(is_testnet=True)
    if not agent.connect():
        return {"error": "连接失败"}

    report = {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "account": {},
        "positions": [],
        "fills_24h": [],
        "fills_1h": [],
        "pnl_24h": 0.0,
        "pnl_1h": 0.0,
        "strategies": {},
    }

    # 1) 账户
    acct = agent.get_account()
    if acct:
        report["account"] = {
            "address": acct.address[:10] + "..." + acct.address[-4:],
            "equity": round(acct.total_usd, 2),
            "margin_used": round(acct.margin_used, 2),
            "margin_free": round(acct.margin_free, 2),
        }

    # 2) 持仓
    for p in (acct.positions if acct else []):
        report["positions"].append({
            "coin": p.coin,
            "size": p.size,
            "entry": p.entry_px,
            "leverage": p.leverage,
            "pnl_unrealized": round(p.unrealized_pnl, 2),
            "liq": p.liquidation_px,
        })

    # 3) 成交记录
    fills = agent._hl.get_fill_history(24)
    report["fills_24h"] = fills
    report["pnl_24h"] = round(sum(f["closed_pnl"] for f in fills), 2)

    now_ms = int(time.time() * 1000)
    fills_1h = [f for f in fills if f["time"] > now_ms - 3600 * 1000]
    report["fills_1h"] = fills_1h
    report["pnl_1h"] = round(sum(f["closed_pnl"] for f in fills_1h), 2)

    # 4) 策略进程
    lock = Path.home() / "quant_trading" / ".hydra.lock"
    report["strategies"]["hydra"] = "running" if lock.exists() else "stopped"

    # 输出
    if not brief:
        print(f"\n{'='*55}")
        print(f"  MSR Health Check — {report['time']}")
        print(f"{'='*55}")
        a = report["account"]
        print(f"  Account: {a.get('address')}  |  Equity: ${a.get('equity', 0):.2f}")
        print(f"  Margin: used=${a.get('margin_used', 0):.2f}  free=${a.get('margin_free', 0):.2f}")

        if report["positions"]:
            print(f"\n  -- Positions --")
            for p in report["positions"]:
                print(f"  {p['coin']}: {p['size']:.4f} @ ${p['entry']:.2f}  "
                      f"lev={p['leverage']}x  PnL={fmt_pnl(p['pnl_unrealized'])}  "
                      f"liq=${p['liq']:.2f}")
        else:
            print(f"\n  Positions: 0")

        print(f"\n  -- PnL --")
        print(f"  24h: {fmt_pnl(report['pnl_24h'])}  |  1h: {fmt_pnl(report['pnl_1h'])}")

        fills_1h = report["fills_1h"]
        if fills_1h:
            print(f"\n  -- Recent Fills (1h, {len(fills_1h)} fills) --")
            for f in fills_1h[-10:]:
                print(f"  {fmt_time(f['time'])} {f['coin']:6s} {f['side']:6s} "
                      f"sz={f['sz']:.4f} @ ${f['px']:.2f}  "
                      f"fee=${f['fee']:.4f}  PnL={fmt_pnl(f['closed_pnl'])}")
        else:
            fills_sample = fills[-5:] if fills else []
            if fills_sample:
                print(f"\n  -- Last Fills (oldest in 24h) --")
                for f in fills_sample:
                    print(f"  {fmt_time(f['time'])} {f['coin']:6s} {f['side']:6s} "
                          f"sz={f['sz']:.4f} @ ${f['px']:.2f}  "
                          f"PnL={fmt_pnl(f['closed_pnl'])}")
            else:
                print(f"\n  -- Fills: 0 in last 24h")

        print(f"\n  -- Strategies --")
        for name, status in report["strategies"].items():
            icon = "[OK]" if status == "running" else "[DOWN]"
            print(f"  [{icon}] {name}: {status}")

        print(f"{'='*55}\n")

    return report


if __name__ == "__main__":
    if "--patrol" in sys.argv:
        sys.exit(patrol_check())
    brief = "--brief" in sys.argv
    health_check(brief=brief)
