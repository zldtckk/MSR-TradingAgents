"""
策略猎手 — 命令行入口

一键跑四个 scavenger 并输出报告。

用法:
  python hunt_strategies.py              # 完整扫荡
  python hunt_strategies.py --quick      # 快速扫荡
  python hunt_strategies.py --github     # 只扫 GitHub
  python hunt_strategies.py --papers     # 只扫论文
  python hunt_strategies.py --whales     # 只扫政要交易
  python hunt_strategies.py --fmz        # 只扫发明者量化
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path.home() / "quant_trading"))

from strategy_hunter import HunterAgent


def main():
    import argparse
    parser = argparse.ArgumentParser(description="策略猎手 --- 扫荡外部量化策略")
    parser.add_argument("--quick", action="store_true", help="快速模式")
    parser.add_argument("--github", action="store_true", help="只扫 GitHub")
    parser.add_argument("--papers", action="store_true", help="只扫 arXiv 论文")
    parser.add_argument("--whales", action="store_true", help="只扫政要交易")
    parser.add_argument("--fmz", action="store_true", help="只扫发明者量化")
    parser.add_argument("--json", action="store_true", help="输出 JSON 格式")

    args = parser.parse_args()

    hunter = HunterAgent()

    t0 = time.time()

    if args.github:
        result = {"github": hunter._scavengers["开源策略"].hunt(max_results=10)}
    elif args.papers:
        result = {"papers": hunter._scavengers["学术论文"].hunt(max_results=10)}
    elif args.whales:
        result = {"whale_trades": hunter._scavengers["政要交易"].hunt(max_trades=15)}
    elif args.fmz:
        result = {"fmz": hunter._scavengers["发明者量化"].hunt(max_results=10)}
    else:
        timeout = 30 if args.quick else 120
        result = hunter.hunt(timeout=timeout)

    elapsed = time.time() - t0
    result["_elapsed"] = f"{elapsed:.1f}s"

    if args.json:
        import json
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        single = args.github or args.papers or args.whales or args.fmz
        print(hunter.report(data=result) if not single else _single_report(result))


def _single_report(result: dict) -> str:
    lines = ["=" * 48, "快速扫荡结果", "=" * 48]
    for k, v in result.items():
        if k.startswith("_"):
            continue
        if isinstance(v, dict):
            lines.append(f"\n{k}: {v.get('status', '?')}")
            if v.get("status") == "ok":
                lines.append(f"  数量: {v.get('count', 0)}")
                if "repos" in v:
                    for r in v["repos"][:5]:
                        lines.append(f"  [*] {r['stars']} {r['name']}")
                elif "papers" in v:
                    for p in v["papers"][:5]:
                        lines.append(f"  [P] {p['title'][:70]}")
                elif "trades" in v:
                    for t in v["trades"][:5]:
                        lines.append(f"  {t['politician']} {t['stock']} {t['transaction']}")
                elif "strategies" in v:
                    for s in v["strategies"][:5]:
                        lines.append(f"  [S] {s.get('name', '')[:60]}")
        if v.get("_elapsed"):
            lines.append(f"  耗时: {result.get('_elapsed', '?')}")
    return "\n".join(lines)


if __name__ == "__main__":
    main()
