"""
Agent 输出 Schema — 标准化数值字段

所有 Agent 的 analyze() 在涉及金额、比例、数量等数值时：
  - 存一份干净的 float/int 到数值字段
  - 存一份格式化字符串到 _display 后缀字段

下游 Manager/Critic 直接读数值字段，不需要再做解析。
"""
from __future__ import annotations


def as_number(val, unit: str = "") -> float | None:
    """将各种格式的金融数值转为 float。不抛异常，失败返回 None。

    支持: "15.23亿", "$1.5B", "$150M", "12345.67万", "3.14", 3.14
    """
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)

    import re
    s = str(val).strip().replace("$", "").replace("¥", "").replace("￥", "").replace(",", "")

    try:
        return float(s)
    except ValueError:
        pass

    m = re.match(r"([\d.]+)\s*亿", s)
    if m:
        return float(m.group(1))

    m = re.match(r"([\d.]+)\s*[Bb]", s)
    if m:
        return float(m.group(1)) * 10

    m = re.match(r"([\d.]+)\s*[Mm]", s)
    if m:
        return float(m.group(1)) / 10

    m = re.match(r"([\d.]+)\s*万", s)
    if m:
        return float(m.group(1)) / 10000

    return None


def format_amount(val, market: str = "CN") -> str:
    """格式化金额为显示字符串。"""
    if val is None:
        return "N/A"
    v = float(val)
    if market == "US":
        if abs(v) >= 1e9:
            return f"${v / 1e9:.2f}B"
        elif abs(v) >= 1e6:
            return f"${v / 1e6:.1f}M"
        return f"${v:.0f}"
    else:
        if abs(v) >= 1e8:
            return f"{v / 1e8:.2f}亿"
        elif abs(v) >= 1e4:
            return f"{v / 1e4:.2f}万"
        return f"{v:.2f}"


def format_pct(val) -> str:
    """格式化百分比为显示字符串。"""
    if val is None:
        return "N/A"
    return f"{float(val):.2f}%"
