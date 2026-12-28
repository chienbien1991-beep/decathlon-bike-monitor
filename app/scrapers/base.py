from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class ScrapeResult:
    status: str  # ok | login_required | captcha_required | manual_only | error
    price: Optional[float] = None
    original_price: Optional[float] = None
    title: str = ""
    image_url: str = ""
    stock_status: str = ""
    size_stocks: list[dict[str, Any]] = field(default_factory=list)
    promo_note: str = ""
    message: str = ""


def parse_price_value(raw: Any) -> Optional[float]:
    """从字符串或数字中安全解析合理的价格（元）。"""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return round(val, 2) if 10 <= val <= 200000 else None
    text = str(raw).replace(",", "").replace("¥", "").replace("￥", "").strip()
    m = re.search(r"(\d+(?:\.\d{1,2})?)", text)
    if not m:
        return None
    val = float(m.group(1))
    return round(val, 2) if 10 <= val <= 200000 else None


def detect_platform_from_url(url: str) -> str:
    lower = (url or "").lower()
    if "decathlon.com.cn" in lower:
        return "decathlon"
    if "jd.com" in lower or "3.cn" in lower:
        return "jd"
    if "taobao.com" in lower or "tmall.com" in lower or "tb.cn" in lower:
        return "taobao"
    return "miniprogram"
