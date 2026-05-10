"""
HyperLiquidClient — HyperLiquid API 封装

包装官方 hyperliquid-python-sdk，提供统一的交易/查询接口。

用法:
    client = HyperLiquidClient(private_key="0x...", is_testnet=True)
    client.connect()
    mids = client.get_all_mids()
    result = client.market_order(Order(coin="BTC", side=OrderSide.BUY, size=0.01))
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from eth_account import Account

from ..models import (
    AccountSummary,
    Candle,
    MarketData,
    Order,
    OrderResult,
    OrderSide,
    OrderType,
    Position,
    TimeInForce,
)

_HAS_SDK = False
try:
    from hyperliquid.info import Info
    from hyperliquid.exchange import Exchange
    from hyperliquid.utils import constants
    from hyperliquid.utils.signing import OrderRequest, OrderType as HLOrderType

    _HAS_SDK = True
except ImportError:
    pass


class HyperLiquidClient:
    """HyperLiquid API 统一封装"""

    def __init__(
        self,
        private_key: Optional[str] = None,
        is_testnet: bool = False,
        account_address: Optional[str] = None,
    ):
        if not _HAS_SDK:
            raise ImportError("hyperliquid-python-sdk not installed. Run: pip install hyperliquid-python-sdk")

        # 从 .env 文件加载私钥（如果有的话）
        env_path = Path(__file__).resolve().parents[2] / ".env"
        load_dotenv(dotenv_path=env_path)

        self._private_key = private_key or os.environ.get("HYPERLIQUID_PRIVATE_KEY", "")
        self._is_testnet = is_testnet
        self._account_address = account_address

        self._api_url = constants.TESTNET_API_URL if is_testnet else constants.MAINNET_API_URL
        self._info: Optional[Info] = None
        self._exchange: Optional[Exchange] = None
        self._connected = False
        self._meta: Optional[dict] = None
        self._sz_decimals: dict[str, int] = {}

    # ---- 连接 ----

    def connect(self) -> bool:
        """连接 HyperLiquid API（公开信息无需私钥，交易需要）"""
        self._info = Info(self._api_url, skip_ws=True)

        # 加载市场元数据
        self._meta = self._info.meta()
        print(f"[HL] 已连接 {self._api_url}")
        print(f"[HL] 永续合约: {len(self._meta['universe'])} 个市场")

        # 缓存每个币种的 szDecimals
        for asset in self._meta.get("universe", []):
            name = asset.get("name", "")
            sz_dec = asset.get("szDecimals")
            if name and sz_dec is not None:
                self._sz_decimals[name] = int(sz_dec)

        try:
            self._info.spot_meta()
            print(f"[HL] 现货市场可用")
        except Exception:
            print(f"[HL] 现货市场不可用（可能仅在主网可用）")

        # 加载 DEX 信息（HIP-3: 股票/商品/指数等传统金融）
        self._dexes = {}
        try:
            dex_list = self._info.perp_dexs()
            for d in dex_list:
                if d is None:
                    continue
                dex_name = d["name"]
                assets = []
                for pair in d.get("assetToStreamingOiCap", []):
                    asset_name = pair[0]
                    oi_cap = pair[1]
                    display = asset_name.split(":")[1] if ":" in asset_name else asset_name
                    assets.append({"name": asset_name, "display": display, "oi_cap": float(oi_cap)})
                if assets:
                    self._dexes[dex_name] = {
                        "full_name": d.get("fullName", dex_name),
                        "assets": assets,
                    }
            if self._dexes:
                total_assets = sum(len(v["assets"]) for v in self._dexes.values())
                print(f"[HL] HIP-3 DEX: {len(self._dexes)} 个, 共 {total_assets} 个传统金融品种")
                for dn, dv in self._dexes.items():
                    print(f"[HL]   {dn:6s} ({dv['full_name']}) — {len(dv['assets'])} 品种")
        except Exception:
            pass

        if self._private_key:
            wallet = Account.from_key(self._private_key)
            self._exchange = Exchange(
                wallet, self._api_url, account_address=self._account_address
            )
            addr = wallet.address
            print(f"[HL] 交易账户: {addr}")
            self._connected = True
        else:
            print("[HL] 只读模式（未设置私钥）")
            self._connected = False

        return True

    def is_connected(self) -> bool:
        return self._connected

    @property
    def info(self) -> Info:
        if self._info is None:
            raise RuntimeError("not connected, call connect() first")
        return self._info

    @property
    def exchange(self) -> Exchange:
        if self._exchange is None:
            raise RuntimeError("private key not configured, trading not available")
        return self._exchange

    # ---- 行情数据 ----

    def get_all_mids(self) -> dict[str, str]:
        """获取所有永续合约的最新中间价"""
        return self.info.all_mids()

    def get_dex_mids(self, dex: str = "xyz") -> dict[str, str]:
        """获取指定 HIP-3 DEX 的所有中间价

        Args:
            dex: DEX 名称 (xyz, flx, km, cash, vntl, hyna, para)

        Returns:
            {"xyz:AAPL": "277.06", "xyz:NVDA": "198.35", ...}
        """
        return self.info.all_mids(dex=dex)

    def list_dexes(self) -> dict:
        """列出所有 HIP-3 DEX 及其交易品种"""
        return dict(self._dexes)

    def get_dex_assets(self, dex: str = "xyz") -> list[dict]:
        """获取指定 DEX 的品种列表"""
        dex_info = self._dexes.get(dex)
        if not dex_info:
            return []
        return dex_info["assets"]

    def get_l2_snapshot(self, coin: str) -> list:
        """获取订单簿快照"""
        return self.info.l2_snapshot(coin)

    def get_candles(
        self, coin: str, interval: str = "1h", limit: int = 100
    ) -> list[Candle]:
        """获取 K 线数据

        interval: 1m, 5m, 15m, 30m, 1h, 2h, 4h, 12h, 1d, 3d, 1w, 1M
        """
        end_time = int(time.time() * 1000)
        interval_ms = {
            "1m": 60000,
            "5m": 300000,
            "15m": 900000,
            "1h": 3600000,
            "4h": 14400000,
            "1d": 86400000,
        }
        span = interval_ms.get(interval, 3600000) * limit
        start_time = end_time - span

        raw = self.info.candles_snapshot(coin, interval, start_time, end_time)
        candles = []
        for r in raw:
            candles.append(
                Candle(
                    coin=coin,
                    timestamp=r["t"],
                    open=float(r["o"]),
                    high=float(r["h"]),
                    low=float(r["l"]),
                    close=float(r["c"]),
                    volume=float(r["v"]),
                )
            )
        return candles

    def get_market_data(self, coin: str) -> Optional[MarketData]:
        """获取单个市场的综合行情"""
        mids = self.get_all_mids()
        if coin not in mids:
            return None

        try:
            l2 = self.get_l2_snapshot(coin)
            bids = l2.get("levels", [[], []])[0]
            asks = l2.get("levels", [[], []])[1]
            bid_px = float(bids[0]["px"]) if bids else 0
            ask_px = float(asks[0]["px"]) if asks else 0
        except Exception:
            bid_px = ask_px = 0.0

        mid_px = float(mids[coin])

        # 资金费率从 meta_and_asset_ctxs 获取
        funding = 0.0
        try:
            ctxs = self.info.meta_and_asset_ctxs()
            for ctx in ctxs[1] if isinstance(ctxs, tuple) and len(ctxs) > 1 else []:
                if ctx.get("coin") == coin or ctxs[0]["universe"][ctxs[1].index(ctx)]["name"] == coin:
                    funding = float(ctx.get("funding", 0))
                    break
        except Exception:
            pass

        return MarketData(
            coin=coin,
            mid_px=mid_px,
            bid_px=bid_px,
            ask_px=ask_px,
            funding_rate=funding,
            open_interest=0.0,
            volume_24h=0.0,
        )

    # ---- 交易 ----

    def market_order(self, order: Order) -> OrderResult:
        """市价单"""
        self._ensure_trading()
        is_buy = order.side == OrderSide.BUY

        try:
            if order.reduce_only:
                resp = self.exchange.market_close(
                    coin=order.coin,
                    sz=order.size,
                    slippage=order.slippage,
                )
            elif is_buy:
                resp = self.exchange.market_open(
                    name=order.coin,
                    is_buy=True,
                    sz=order.size,
                    slippage=order.slippage,
                )
            else:
                resp = self.exchange.market_open(
                    name=order.coin,
                    is_buy=False,
                    sz=order.size,
                    slippage=order.slippage,
                )

            return self._parse_response(resp)
        except Exception as e:
            return OrderResult(success=False, error=str(e))

    def limit_order(self, order: Order) -> OrderResult:
        """限价单"""
        self._ensure_trading()

        tif_map = {
            TimeInForce.GTC: "Gtc",
            TimeInForce.IOC: "Ioc",
            TimeInForce.ALO: "Alo",
        }
        hl_order_type: HLOrderType = {"limit": {"tif": tif_map.get(order.time_in_force, "Gtc")}}

        try:
            resp = self.exchange.order(
                name=order.coin,
                is_buy=order.side == OrderSide.BUY,
                sz=order.size,
                limit_px=order.limit_price or 0,
                order_type=hl_order_type,
                reduce_only=order.reduce_only,
            )
            return self._parse_response(resp)
        except Exception as e:
            return OrderResult(success=False, error=str(e))

    def cancel_order(self, coin: str, oid: int) -> OrderResult:
        """取消订单"""
        self._ensure_trading()
        try:
            resp = self.exchange.cancel(coin, oid)
            return OrderResult(success=True, oid=oid, response=resp)
        except Exception as e:
            return OrderResult(success=False, error=str(e))

    def cancel_all_orders(self, coin: Optional[str] = None) -> list[OrderResult]:
        """取消所有订单（或指定币种）"""
        self._ensure_trading()
        addr = self.exchange.wallet.address
        orders = self.info.open_orders(addr)

        results = []
        for o in orders:
            if coin and o["coin"] != coin:
                continue
            r = self.cancel_order(o["coin"], int(o["oid"]))
            results.append(r)
        return results

    # ---- 账户 ----

    def get_account_summary(self) -> AccountSummary:
        """获取账户概览"""
        self._ensure_trading()
        addr = self.exchange.wallet.address
        state = self.info.user_state(addr)

        pos_list = []
        for p in state.get("assetPositions", []):
            pos = p.get("position", p)
            size = float(pos.get("szi", 0))
            lev = pos.get("leverage", {})
            pos_list.append(
                Position(
                    coin=pos.get("coin", ""),
                    size=size,
                    entry_px=float(pos.get("entryPx", 0)),
                    leverage=int(float(lev.get("value", 1))) if isinstance(lev, dict) else int(float(lev)),
                    liquidation_px=float(pos.get("liquidationPx") or 0),
                    unrealized_pnl=float(pos.get("unrealizedPnl", 0)),
                    realized_pnl=float(pos.get("realizedPnl", 0)),
                    margin=float(pos.get("marginUsed", 0)),
                    is_cross=lev.get("type", "cross") == "cross" if isinstance(lev, dict) else True,
                )
            )

        cross = state.get("crossMarginSummary", {})
        return AccountSummary(
            address=addr,
            total_usd=float(cross.get("accountValue", cross.get("totalValue", 0))),
            margin_used=float(cross.get("totalMarginUsed", 0)),
            margin_free=float(cross.get("totalRawUsd", cross.get("totalNtlPos", 0))),
            positions=pos_list,
            perp_pnl=float(state.get("cumulativePerpPnl", 0)),
            spot_value=float(state.get("spotSummary", {}).get("totalValue", 0))
            if "spotSummary" in state
            else 0.0,
        )

    def get_positions(self) -> list[Position]:
        """获取持仓列表"""
        return self.get_account_summary().positions

    def set_leverage(self, coin: str, leverage: int, is_cross: bool = True) -> OrderResult:
        """设置杠杆"""
        self._ensure_trading()
        try:
            resp = self.exchange.update_leverage(leverage, coin, is_cross)
            return OrderResult(success=True, response=resp)
        except Exception as e:
            return OrderResult(success=False, error=str(e))

    def get_fill_history(self, hours: int = 24) -> list[dict]:
        """查询交易所实际成交记录"""
        import time
        now = int(time.time() * 1000)
        cutoff = now - hours * 3600 * 1000
        try:
            fills = self.info.user_fills(self.wallet.address)
            result = []
            for f in fills or []:
                ftime = f.get("time", 0)
                if ftime < cutoff:
                    continue
                result.append({
                    "time": ftime,
                    "coin": f.get("coin"),
                    "side": "BUY" if f.get("dir") == "B" or f.get("dir") == "Open Long" else (
                        "SELL" if f.get("dir") == "A" or f.get("dir") == "Close Long" else f.get("dir")
                    ),
                    "px": float(f.get("px", 0)),
                    "sz": float(f.get("sz", 0)),
                    "fee": float(f.get("fee", 0)),
                    "closed_pnl": float(f.get("closedPnl", 0)),
                    "hash": f.get("hash", ""),
                    "dir": f.get("dir", ""),
                })
            return sorted(result, key=lambda x: x.get("time", 0))
        except Exception as e:
            print(f"[HL] fill_history error: {e}")
            return []

    @property
    def wallet(self):
        return self.exchange.wallet

    def transfer_to_perp(self, amount: float) -> OrderResult:
        """从现货划转到永续"""
        self._ensure_trading()
        try:
            resp = self.exchange.usd_class_transfer(amount, to_perp=True)
            return OrderResult(success=True, response=resp)
        except Exception as e:
            return OrderResult(success=False, error=str(e))

    def transfer_to_spot(self, amount: float) -> OrderResult:
        """从永续划转到现货"""
        self._ensure_trading()
        try:
            resp = self.exchange.usd_class_transfer(amount, to_perp=False)
            return OrderResult(success=True, response=resp)
        except Exception as e:
            return OrderResult(success=False, error=str(e))

    # ---- 内部 ----

    def get_sz_decimals(self, coin: str) -> int:
        """获取币种的下单精度（小数位数），默认 4"""
        return self._sz_decimals.get(coin, 4)

    def _ensure_trading(self):
        if self._exchange is None:
            raise RuntimeError(
                "Trading not available. Set HYPERLIQUID_PRIVATE_KEY env var "
                "or pass private_key to the constructor."
            )

    @staticmethod
    def _parse_response(resp) -> OrderResult:
        return _parse_response(resp)


def _parse_statuses(statuses: list, resp) -> OrderResult:
    for s in statuses:
        if "resting" in s:
            return OrderResult(success=True, oid=int(s["resting"]["oid"]), response=resp)
        elif "filled" in s:
            return OrderResult(success=True, oid=int(s["filled"]["oid"]), response=resp)
        elif "error" in s:
            return OrderResult(success=False, error=s["error"], response=resp)
        elif "rejected" in s:
            rj = s["rejected"]
            if isinstance(rj, str):
                return OrderResult(success=False, error=rj, response=resp)
            return OrderResult(success=False, error=rj.get("reason", str(rj)), response=resp)
    return OrderResult(success=True, response=resp)


def _safe_get(obj, *keys, default=None):
    """安全链式取值，中途遇到非 dict 类型返回 default"""
    for key in keys:
        if not isinstance(obj, dict):
            return default
        obj = obj.get(key)
        if obj is None:
            return default
    return obj


def _parse_response(resp) -> OrderResult:
        if isinstance(resp, list):
            for item in resp:
                statuses = _safe_get(item, "response", "data", "statuses")
                if statuses:
                    return _parse_statuses(statuses, resp)
            return OrderResult(success=True, response=resp)

        if isinstance(resp, dict):
            if "error" in resp:
                return OrderResult(success=False, error=resp["error"], response=resp)
            if resp.get("status") == "err":
                return OrderResult(success=False, error=resp.get("response", str(resp)), response=resp)
            rtype = _safe_get(resp, "response", "type", default="")
            if rtype in ("ok", "order"):
                statuses = _safe_get(resp, "response", "data", "statuses", default=[])
                if statuses:
                    return _parse_statuses(statuses, resp)
                if rtype == "ok":
                    return OrderResult(success=True, response=resp)
            elif rtype:
                return OrderResult(success=False, error=f"response type={rtype}", response=resp)

        import json
        try:
            print(f"[HL] WARN unhandled response: {json.dumps(resp, default=str)[:500]}")
        except Exception:
            print("[HL] WARN unhandled response (can't serialize)")
        return OrderResult(success=False, error=f"unhandled: {str(resp)[:200]}", response=resp)
