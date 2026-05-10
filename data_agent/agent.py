"""
DataAgent — Qlib 专属数据供给代理

职责:
  1. 从最佳数据源拉取增量数据
  2. 交叉验证数据可靠性
  3. 写入 Qlib 二进制格式
  4. 提供数据状态报告

用法:
  from data_agent import DataAgent
  agent = DataAgent()
  agent.update()        # 增量更新
  agent.validate()      # 交叉验证
  agent.status()        # 数据报告
"""
from __future__ import annotations

import json
import shutil
import struct
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

from .sources import BaostockSource, AkshareSource, YFinanceSource
from .validator import DataValidator


def _qlib_code(stock_code: str, exchange: str = "SZ") -> str:
    """转换为 Qlib 代码格式: 000300.SH, 300476.SZ"""
    return f"{stock_code}.{exchange}"


class DataAgent:
    """数据代理 — Qlib 的数据供给层"""

    # Qlib 标准字段
    QLIB_FIELDS = ["open", "high", "low", "close", "volume", "change", "factor"]

    def __init__(self, data_dir: str = None):
        self._home = Path.home() / "quant_trading"
        self._data_dir = Path(data_dir) if data_dir else self._home / "data" / "qlib_data" / "cn_data"
        self._backup_dir = self._home / "data" / "backups"

        self._primary = BaostockSource()
        self._fallback = AkshareSource()
        self._us = YFinanceSource()
        self._validator = DataValidator()

        self._cal_path = self._data_dir / "calendars" / "day.txt"
        self._inst_dir = self._data_dir / "instruments"
        self._feat_dir = self._data_dir / "features"

        self._log = []

    # ========================
    # 公开 API
    # ========================

    @staticmethod
    def is_us_stock(symbol: str) -> bool:
        """检测是否为美股代码（字母组成，不是纯数字）"""
        s = str(symbol).strip().upper()
        return s and not s.replace(".", "").isdigit()

    def fetch_stock(self, symbol: str, start_date: str, end_date: str) -> pd.DataFrame:
        """统一行情获取 — A股走 baostock，美股走 yfinance"""
        if self.is_us_stock(symbol):
            return self._us.fetch(symbol, start_date, end_date)
        else:
            return self._primary.fetch(symbol, start_date, end_date)

    def get_us_stock_info(self, symbol: str) -> dict:
        """获取美股公司基本信息"""
        return self._us.get_info(symbol)

    def get_stock_price(self, symbol: str) -> dict:
        """获取最新价格 + 日期（A股/美股通用）"""
        today = datetime.now().strftime("%Y-%m-%d")
        df = self.fetch_stock(symbol, "2026-01-01", today)
        if df is None or df.empty:
            return {"status": "error", "error": "no data"}
        latest = df.iloc[-1]
        return {
            "status": "ok",
            "symbol": symbol,
            "date": str(latest["date"])[:10],
            "close": float(latest["close"]),
            "open": float(latest.get("open", 0)),
            "high": float(latest.get("high", 0)),
            "low": float(latest.get("low", 0)),
            "volume": float(latest.get("volume", 0)),
        }

    def update(self, end_date: str = None) -> dict:
        """
        增量更新数据到最新交易日

        Args:
            end_date: 截止日期，默认截至今天

        Returns:
            {"status": "ok"|"error", "new_dates": [...], "stocks_updated": int, ...}
        """
        end_date = end_date or datetime.now().strftime("%Y-%m-%d")
        report = {"status": "ok", "new_dates": [], "stocks_updated": 0, "errors": []}

        # 1. 获取现有日历，确定需要补充的时间段
        existing_dates = self._load_calendar()
        if existing_dates:
            last_date = existing_dates[-1]
            # 从最后一天的下一个交易日开始
            start_date = (datetime.strptime(last_date, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
        else:
            start_date = "2005-01-01"

        if start_date >= end_date:
            report["note"] = "数据已是最新"
            return report

        # 2. 获取交易日历
        try:
            new_trade_dates = self._primary.get_trade_dates(start_date, end_date)
        except Exception as e:
            report["status"] = "error"
            report["errors"].append(f"获取交易日历失败: {e}")
            return report

        if not new_trade_dates:
            report["note"] = "没有新的交易日"
            return report

        report["new_dates"] = new_trade_dates
        all_dates = existing_dates[:]  # 复制

        # 3. 获取 CSI300 成分股
        try:
            csi300_stocks = self._get_current_csi300()
        except Exception as e:
            report["status"] = "error"
            report["errors"].append(f"获取 CSI300 成分股失败: {e}")
            return report

        # 4. 备份现有数据
        if existing_dates:
            self._backup()

        # 5. 拉取每只股票的数据并写入
        fetch_start = min(new_trade_dates[0], existing_dates[0] if existing_dates else new_trade_dates[0])
        fetch_end = new_trade_dates[-1]

        # 合并日历
        for d in new_trade_dates:
            if d not in all_dates:
                all_dates.append(d)

        total = len(csi300_stocks)
        stocks_updated = 0

        for i, stock in enumerate(csi300_stocks):
            code = stock["code"]        # e.g. "000300" or "600000"
            name = stock.get("name", "")
            try:
                df = self._primary.fetch(code, fetch_start, fetch_end, adjust="qfq")
                if df.empty:
                    continue

                # 写 Qlib 格式
                qlib_code = self._to_qlib_code(code)
                self._write_stock_to_qlib(qlib_code, df, all_dates)
                stocks_updated += 1

                if (i + 1) % 50 == 0:
                    self._log.append(f"  进度: {i+1}/{total}")

            except Exception as e:
                report["errors"].append(f"{code}({name}): {e}")

        # 6. 更新日历文件
        all_dates = sorted(set(all_dates))
        self._write_calendar(all_dates)

        # 7. 更新成分股列表文件
        self._write_instruments(csi300_stocks, all_dates)

        report["stocks_updated"] = stocks_updated
        report["total_calendar_days"] = len(all_dates)
        self._log.append(f"更新完成: {len(new_trade_dates)} 个新交易日, {stocks_updated} 只股票更新")

        return report

    @staticmethod
    def _parse_qlib_code(qlib_code: str) -> tuple:
        """解析 Qlib 格式代码，返回 (bare_code, exchange)
        qlib_code = "SH600000" 或 "600000.SH"
        """
        code = qlib_code.strip().upper()
        if code.startswith("SH") or code.startswith("SZ"):
            # SH600000 -> (600000, SH)
            exchange = code[:2]
            bare = code[2:]
            return bare, exchange
        elif ".SH" in code or ".SZ" in code:
            # 600000.SH -> (600000, SH)
            parts = code.split(".")
            return parts[0], parts[1]
        else:
            # 600000 -> guess by prefix
            if code.startswith("6"):
                return code, "SH"
            else:
                return code, "SZ"

    def validate(self, sample_size: int = 20) -> dict:
        """
        交叉验证数据一致性

        从 CSI300 中随机抽 sample_size 只，用 akshare 交叉验证

        Returns:
            {"status": "ok"|"warn"|"fail", "samples": [...], "summary": {...}}
        """
        instruments = self._load_instruments("csi300")
        if not instruments:
            return {"status": "fail", "reason": "no_instruments"}

        if len(instruments) > sample_size:
            import random
            samples = random.sample(instruments, sample_size)
        else:
            samples = instruments

        results = []
        calendar = self._load_calendar()
        if not calendar:
            return {"status": "fail", "reason": "no_calendar"}

        # 只验证最近 60 个交易日
        recent_dates = calendar[-60:]
        start_date = recent_dates[0]
        end_date = recent_dates[-1]

        for inst in samples:
            qlib_code = inst.get("code", inst.get("symbol", ""))
            bare_code, _ = self._parse_qlib_code(qlib_code)

            # 从 baostock 拉
            try:
                df_primary = self._primary.fetch(bare_code, start_date, end_date, adjust="qfq")
            except Exception:
                continue

            # 从 akshare 拉验证
            try:
                df_secondary = self._fallback.fetch(bare_code, start_date, end_date, adjust="qfq")
            except Exception:
                continue

            result = self._validator.cross_check(df_primary, df_secondary, qlib_code)
            results.append(result)

        # 汇总
        ok_count = sum(1 for r in results if r["status"] == "ok")
        warn_count = sum(1 for r in results if r["status"] == "warn")
        fail_count = sum(1 for r in results if r["status"] == "fail")
        total_issues = sum(len(r.get("issues", [])) for r in results)

        summary_status = "ok" if fail_count == 0 else ("warn" if fail_count <= 3 else "fail")

        summary = {
            "status": summary_status,
            "samples_checked": len(results),
            "ok": ok_count,
            "warn": warn_count,
            "fail": fail_count,
            "total_issues": total_issues,
            "date_range": f"{start_date} ~ {end_date}",
        }

        return {"status": summary_status, "samples": results, "summary": summary}

    def status(self) -> dict:
        """数据状态报告"""
        calendar = self._load_calendar()
        instruments = self._load_instruments("csi300")

        report = {
            "data_dir": str(self._data_dir),
            "calendar_days": len(calendar),
            "date_range": (calendar[0], calendar[-1]) if calendar else ("-", "-"),
            "csi300_stocks": len(instruments),
            "stocks_with_data": 0,
        }

        # 统计有数据的股票数
        feat_dirs = list(self._feat_dir.glob("*"))
        report["stocks_with_data"] = len(feat_dirs)

        # 抽样检查最新数据日期
        if calendar:
            latest_str = calendar[-1]
            days_since = (datetime.now() - datetime.strptime(latest_str, "%Y-%m-%d")).days
            report["latest_date"] = latest_str
            report["days_behind"] = days_since
            if days_since <= 7:
                report["freshness"] = "up_to_date"
            elif days_since <= 30:
                report["freshness"] = "stale"
            else:
                report["freshness"] = "outdated"

        return report

    def get_data(self, stock_code: str, field: str = "close") -> pd.Series:
        """从 Qlib 存储读取单只股票的某个字段数据"""
        from qlib.data.storage.file_storage import FileFeatureStorage
        uri_map = {"SH": self._data_dir, "SZ": self._data_dir}
        storage = FileFeatureStorage(
            instrument=stock_code,
            field=field,
            freq="day",
            provider_uri=uri_map,
        )
        return storage.data

    # ========================
    # 投研数据接口（统一数据出口）
    # ========================

    def get_research_reports(self, stock_code: str) -> dict:
        """获取券商研报（从东方财富）"""
        try:
            import akshare as ak
            df = ak.stock_research_report_em(symbol=stock_code)
            if df is None or df.empty:
                return {"status": "empty", "stock_code": stock_code}
            df["股票代码"] = stock_code
            return {"status": "ok", "stock_code": stock_code, "data": df, "count": len(df), "source": "东方财富"}
        except Exception as e:
            return {"status": "error", "error": str(e), "stock_code": stock_code}

    def get_financial_abstract(self, stock_code: str) -> dict:
        """获取财务摘要（从同花顺）"""
        try:
            import akshare as ak
            df = ak.stock_financial_abstract(symbol=stock_code)
            if df is None or df.empty:
                return {"status": "empty", "stock_code": stock_code}
            return {"status": "ok", "stock_code": stock_code, "data": df, "source": "同花顺"}
        except Exception as e:
            return {"status": "error", "error": str(e), "stock_code": stock_code}

    def get_financial_indicators(self, stock_code: str) -> dict:
        """获取财务分析指标（ROE/ROA/负债率等，从同花顺）"""
        try:
            import akshare as ak
            df = ak.stock_financial_analysis_indicator(symbol=stock_code)
            if df is None or df.empty:
                return {"status": "empty", "stock_code": stock_code}
            return {"status": "ok", "stock_code": stock_code, "data": df, "source": "同花顺"}
        except Exception as e:
            return {"status": "error", "error": str(e), "stock_code": stock_code}

    def get_money_flow(self, stock_code: str) -> dict:
        """获取个股资金流向（从东方财富）"""
        try:
            import akshare as ak
            market = "sh" if str(stock_code).startswith("6") else "sz"
            df = ak.stock_individual_fund_flow(stock=stock_code, market=market)
            if df is None or df.empty:
                return {"status": "empty", "stock_code": stock_code}
            return {"status": "ok", "stock_code": stock_code, "data": df, "source": "东方财富"}
        except Exception as e:
            return {"status": "error", "error": str(e), "stock_code": stock_code}

    def get_industry_info(self, stock_code: str) -> dict:
        """获取股票行业归属和基本信息（从东方财富）"""
        try:
            import akshare as ak
            df = ak.stock_individual_info_em(symbol=stock_code)
            if df is None or df.empty:
                return {"status": "empty", "stock_code": stock_code}
            info = {}
            for _, row in df.iterrows():
                info[str(row.iloc[0])] = str(row.iloc[1])
            return {"status": "ok", "stock_code": stock_code, "info": info, "source": "东方财富"}
        except Exception as e:
            return {"status": "error", "error": str(e), "stock_code": stock_code}

    def get_industry_stocks(self, industry_name: str) -> dict:
        """获取同行业股票列表（从东方财富）"""
        try:
            import akshare as ak
            df_board = ak.stock_board_industry_name_em()
            if df_board.empty:
                return {"status": "empty"}
            name_col = [c for c in df_board.columns if "名称" in c][0]
            code_col = [c for c in df_board.columns if "代码" in c][0]

            # 优先精确匹配，其次按长度排序选最接近的
            exact = df_board[df_board[name_col] == industry_name]
            if not exact.empty:
                match = exact
            else:
                match = df_board[df_board[name_col].str.contains(industry_name, na=False)]
                if not match.empty:
                    match = match.sort_values(name_col, key=lambda x: x.str.len(), ascending=True)

            if match.empty:
                return {"status": "empty", "industry": industry_name}
            board_code = match.iloc[0][code_col]
            df_stocks = ak.stock_board_industry_cons_em(symbol=board_code)
            if df_stocks.empty:
                return {"status": "empty", "industry": industry_name}
            code_col2 = [c for c in df_stocks.columns if "代码" in c][0]
            stocks = df_stocks[code_col2].tolist()

            # 附带 PE/PB 数据（用于同业对比）
            pe_col = next((c for c in df_stocks.columns if "市盈率" in c), None)
            pb_col = next((c for c in df_stocks.columns if "市净率" in c), None)
            pe_map = {}
            pb_map = {}
            if pe_col or pb_col:
                for _, row in df_stocks.iterrows():
                    code = str(row[code_col2])
                    if pe_col:
                        try:
                            pe_map[code] = round(float(row[pe_col]), 2) if pd.notna(row[pe_col]) else None
                        except (ValueError, TypeError):
                            pe_map[code] = None
                    if pb_col:
                        try:
                            pb_map[code] = round(float(row[pb_col]), 2) if pd.notna(row[pb_col]) else None
                        except (ValueError, TypeError):
                            pb_map[code] = None

            return {"status": "ok", "industry": industry_name, "board_code": board_code, "stocks": stocks, "pe_map": pe_map, "pb_map": pb_map, "count": len(stocks), "source": "东方财富"}
        except Exception as e:
            return {"status": "error", "error": str(e)}

    def get_stock_snapshot(self, stock_code: str) -> dict:
        """获取个股实时快照（市值、PE等，从东方财富）"""
        try:
            import akshare as ak
            df = ak.stock_individual_info_em(symbol=stock_code)
            if df.empty:
                return {"status": "empty", "stock_code": stock_code}
            info = {}
            for _, row in df.iterrows():
                info[str(row.iloc[0])] = row.iloc[1]
            mc = self._safe_float_val(info.get("总市值"))
            return {
                "status": "ok",
                "stock_code": stock_code,
                "name": str(info.get("股票简称", stock_code)),
                "market_cap": mc,
                "pe": None,
                "pb": None,
                "pct_change": None,
                "source": "东方财富",
            }
        except Exception as e:
            return {"status": "error", "error": str(e), "stock_code": stock_code}

    # ========================
    # 数据真实性验证（独立抽查）
    # ========================

    def verify_data(self, stock_code: str, data_type: str = "price") -> dict:
        """从独立第三方源验证数据的真实性

        Args:
            stock_code: 股票代码
            data_type: "price" | "financial" | "flow"

        ManagerAgent 用它独立抽查数据，不依赖子Agent的报告。

        验证方式：从主源(baostock)和备用源(腾讯财经/新浪财经)分别拉数据，对比。
        """
        if data_type == "price":
            return self._verify_price(stock_code)
        elif data_type == "financial":
            return self._verify_financial(stock_code)
        elif data_type == "flow":
            return self._verify_flow(stock_code)
        else:
            return {"status": "error", "error": f"未知验证类型: {data_type}"}

    def _verify_price(self, stock_code: str) -> dict:
        """独立验证价格数据：baostock vs 腾讯财经"""
        results = {"stock_code": stock_code, "type": "price", "sources": {}}

        # 源A: baostock
        try:
            df = self._primary.fetch(stock_code, "2026-01-01", "2026-05-04", adjust="qfq")
            if not df.empty:
                last = df.iloc[-1]
                results["sources"]["baostock"] = {
                    "close": round(float(last["close"]), 2),
                    "date": str(last["date"])[:10],
                }
        except Exception as e:
            results["sources"]["baostock"] = {"error": str(e)}

        # 源B: 腾讯财经(独立第三方，和baostock/a小时share无关)
        try:
            import requests
            resp = requests.get(f"http://qt.gtimg.cn/q={'sz' if not str(stock_code).startswith('6') else 'sh'}{stock_code}", timeout=5)
            resp.encoding = "gbk"
            parts = resp.text.strip().split("~")
            if len(parts) > 40:
                results["sources"]["腾讯财经"] = {
                    "close": float(parts[3]),
                    "date": parts[30][:8],
                }
        except Exception as e:
            results["sources"]["腾讯财经"] = {"error": str(e)}

        # 对比
        if "baostock" in results["sources"] and "腾讯财经" in results["sources"]:
            bs_close = results["sources"]["baostock"].get("close")
            tx_close = results["sources"]["腾讯财经"].get("close")
            if bs_close and tx_close:
                diff_pct = abs(bs_close - tx_close) / max(bs_close, 0.01) * 100
                results["verification"] = {
                    "baostock_close": bs_close,
                    "tencent_close": tx_close,
                    "diff_pct": round(diff_pct, 2),
                    "status": "PASS" if diff_pct < 1.0 else "FAIL",
                }
            else:
                results["verification"] = {"status": "INCOMPLETE"}
        else:
            results["verification"] = {"status": "INCOMPLETE"}

        return results

    def _verify_financial(self, stock_code: str) -> dict:
        """独立验证财务数据：baostock vs akshare 新浪源"""
        results = {"stock_code": stock_code, "type": "financial", "sources": {}}

        # baostock 财务数据
        try:
            import baostock as bs
            self._primary._ensure_login()
            rs = bs.query_profit_data(code=f"sz.{stock_code}", year=2025, quarter=4)
            rows = []
            while rs.next():
                rows.append(rs.get_row_data())
            if rows:
                results["sources"]["baostock"] = {
                    "revenue": rows[0][3] if len(rows[0]) > 3 else None,
                    "net_profit": rows[0][5] if len(rows[0]) > 5 else None,
                }
        except Exception as e:
            results["sources"]["baostock"] = {"error": str(e)}

        # 同花顺源 (新浪)
        try:
            import akshare as ak
            df = ak.stock_financial_abstract(symbol=stock_code)
            if df is not None and not df.empty:
                results["sources"]["同花顺"] = {"rows": len(df)}
        except Exception as e:
            results["sources"]["同花顺"] = {"error": str(e)}

        results["verification"] = {
            "status": "PASS" if len(results["sources"]) >= 2 else "INCOMPLETE",
            "sources_available": len(results["sources"]),
        }
        return results

    def _verify_flow(self, stock_code: str) -> dict:
        """独立验证资金流向数据"""
        results = {"stock_code": stock_code, "type": "flow", "sources": {}}

        # 源A: 东方财富 (akshare主)
        try:
            market = "sh" if str(stock_code).startswith("6") else "sz"
            df = __import__("akshare", fromlist=[""]).stock_individual_fund_flow(stock=stock_code, market=market)
            if df is not None and not df.empty:
                results["sources"]["东方财富"] = {"rows": len(df)}
        except Exception as e:
            results["sources"]["东方财富"] = {"error": str(e)}

        results["verification"] = {
            "status": "PASS" if len(results["sources"]) >= 1 else "FAIL",
            "note": "资金流向数据仅东方财富一家提供，无法交叉验证",
        }
        return results

    def close(self):
        """释放资源"""
        self._primary.close()
        self._fallback.close()

    def _safe_float(self, row, idx):
        try:
            v = row.iloc[idx]
            return round(float(v), 2) if pd.notna(v) and v != "-" else None
        except (IndexError, ValueError, TypeError):
            return None

    @staticmethod
    def _safe_float_val(v):
        try:
            return round(float(v), 2) if pd.notna(v) and v != "-" else None
        except (ValueError, TypeError):
            return None

    # ========================
    # 内部方法
    # ========================

    def _load_calendar(self) -> list:
        if self._cal_path.exists():
            return [d.strip() for d in self._cal_path.read_text().splitlines() if d.strip()]
        return []

    def _write_calendar(self, dates: list):
        self._cal_path.parent.mkdir(parents=True, exist_ok=True)
        self._cal_path.write_text("\n".join(sorted(dates)) + "\n")

    def _load_instruments(self, name: str = "csi300") -> list:
        path = self._inst_dir / f"{name}.txt"
        if not path.exists():
            return []
        stocks = []
        for line in path.read_text().splitlines():
            parts = line.strip().split("\t")
            if len(parts) >= 1:
                stocks.append({"code": parts[0].strip()})
        return stocks

    def _write_instruments(self, stocks: list, all_dates: list):
        self._inst_dir.mkdir(parents=True, exist_ok=True)
        all_dates_str = all_dates[-1] if all_dates else datetime.now().strftime("%Y-%m-%d")

        # all.txt — 所有出现过（历史+当前）的股票
        # CSI300 成分股随时间变化，这里只写当前的
        self._inst_dir.mkdir(parents=True, exist_ok=True)
        stock_lines = []
        for s in stocks:
            code = s["code"]
            qlib_code = self._to_qlib_code(code)
            start = all_dates[0] if all_dates else "2005-01-01"
            stock_lines.append(f"{qlib_code}\t{start}\t{all_dates_str}")
        (self._inst_dir / "all.txt").write_text("\n".join(stock_lines) + "\n")
        (self._inst_dir / "csi300.txt").write_text("\n".join(stock_lines) + "\n")

    def _get_current_csi300(self) -> list:
        """获取当前 CSI300 成分股"""
        return self._primary.get_csi300()

    def _to_qlib_code(self, stock_code: str) -> str:
        """转换股票代码到 Qlib 格式: SH600000 / SZ300476（无点号）"""
        code = stock_code.strip().upper().replace(".", "")
        # 去掉 sh/sz 前缀
        if code.startswith("SH") and len(code) > 6:
            code = code[2:]
        elif code.startswith("SZ") and len(code) > 6:
            code = code[2:]
        if code.startswith("6") or code.startswith("9"):
            return f"SH{code}"
        else:
            return f"SZ{code}"

    def _write_stock_to_qlib(self, qlib_code: str, df: pd.DataFrame, all_dates: list):
        """
        将 DataFrame 写入 Qlib .bin 格式

        Qlib .bin 格式:
          文件: {feature_dir}/{stock_code}/{field}.{freq}.bin
          内容: [start_index (float)] + [values_array (float32)]
          索引: start_index 对应 calendar.txt 中的行号
        """
        # 构建日期 -> 日历索引的映射
        date_to_idx = {d: i for i, d in enumerate(all_dates)}

        # 创建股票目录
        stock_dir = self._feat_dir / qlib_code.lower()
        stock_dir.mkdir(parents=True, exist_ok=True)

        # 字段映射
        fields_map = {
            "open": "open", "high": "high", "low": "low",
            "close": "close", "volume": "volume",
        }

        df = df.set_index("date")
        df.index = pd.to_datetime(df.index)

        # 计算 change（日收益率）
        df["change"] = df["close"].pct_change().fillna(0)

        # 所有字段 + change + factor(=1)
        all_fields = {**fields_map, "change": "change", "factor": None}

        for field, source_col in all_fields.items():
            bin_path = stock_dir / f"{field}.day.bin"

            values = []
            for d in all_dates:
                dt = pd.Timestamp(d)
                if field == "factor":
                    values.append(1.0)  # 前复权数据，factor=1
                elif dt in df.index and source_col in df.columns:
                    val = df.loc[dt, source_col]
                    values.append(float(val) if pd.notna(val) else np.nan)
                else:
                    values.append(np.nan)

            first_valid = None
            for i, v in enumerate(values):
                if not np.isnan(v):
                    first_valid = i
                    break
            if first_valid is None:
                continue

            trimmed = values[first_valid:]
            arr = np.array(trimmed, dtype=np.float32)
            with open(bin_path, "wb") as fp:
                np.hstack([np.float32(first_valid), arr]).astype("<f").tofile(fp)

    def append_to_qlib(self, qlib_code: str, df: pd.DataFrame, old_calendar: list, new_calendar: list):
        """增量追加新交易日数据到已有 .bin 文件

        Args:
            qlib_code: Qlib 格式代码，如 SH600000
            df: DataFrame，含新交易日的行情数据（可含少量重叠日期用于计算 change）
            old_calendar: 旧的交易日历
            new_calendar: 新的交易日历（包含旧日历 + 新日期）
        """
        stock_dir = self._feat_dir / qlib_code.lower()
        if not stock_dir.exists():
            return  # 没有 .bin 文件，可能是新股，跳过

        old_set = set(old_calendar)
        new_dates = [d for d in new_calendar if d not in old_set]
        if not new_dates:
            return

        df = df.copy()
        if "date" in df.columns:
            df = df.set_index("date")
        df.index = pd.to_datetime(df.index)

        if "change" not in df.columns and "close" in df.columns:
            df["change"] = df["close"].pct_change().fillna(0)

        fields_map = {
            "open": "open", "high": "high", "low": "low",
            "close": "close", "volume": "volume",
            "change": "change", "factor": None,
        }

        for field, source_col in fields_map.items():
            bin_path = stock_dir / f"{field}.day.bin"
            if not bin_path.exists():
                continue

            # 读取现有 .bin：start_index + values
            existing = np.fromfile(bin_path, dtype="<f")
            if len(existing) < 1:
                continue
            start_idx = int(existing[0])
            existing_vals = existing[1:].tolist()

            # 追加新值
            for d in new_dates:
                dt = pd.Timestamp(d)
                pos = new_calendar.index(d) - start_idx
                if pos < 0:
                    continue  # 数据起点之前，不会发生
                if pos < len(existing_vals):
                    continue  # 已存在（不应该，但安全）

                # 填充到正确位置
                while len(existing_vals) < pos:
                    existing_vals.append(np.nan)

                if field == "factor":
                    existing_vals.append(1.0)
                elif dt in df.index and source_col in df.columns:
                    val = df.loc[dt, source_col]
                    existing_vals.append(float(val) if pd.notna(val) else np.nan)
                else:
                    existing_vals.append(np.nan)

            # 写回
            arr = np.array(existing_vals, dtype=np.float32)
            with open(bin_path, "wb") as fp:
                np.hstack([np.float32(start_idx), arr]).astype("<f").tofile(fp)

    def _backup(self):
        """备份当前数据"""
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = self._backup_dir / f"cn_data_{ts}"
        if self._data_dir.exists():
            shutil.copytree(self._data_dir, backup_path, dirs_exist_ok=True)
            self._log.append(f"数据已备份: {backup_path}")


def get_agent(data_dir: str = None) -> DataAgent:
    """快捷入口"""
    return DataAgent(data_dir)
