from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Optional
from urllib.parse import quote

from app.scrapers.base import parse_price_value

# 常见过滤词：避免抓到水壶架、坐垫、车灯、手机支架、外胎、头盔等配件
ACCESSORY_BLACKLIST = (
    "头盔", "水壶", "码表", "车灯", "尾灯", "前灯", "坐垫", "车座", "打气筒",
    "气筒", "骑行服", "骑行裤", "手套", "锁鞋", "脚踏", "内胎", "外胎",
    "车包", "尾包", "链条油", "支架", "车锁", "防盗锁", "眼镜", "把带",
    "护链贴", "童车", "儿童", "平衡车", "滑板车",
)


MALL_ID_MAP = {
    "183": "京东",
    "247": "天猫精选",
    "249": "淘宝精选",
    "253": "天猫",
    "5431": "拼多多",
    "5481": "唯品会",
    "6121": "抖音电商",
    "6025": "迪卡侬官网",
}


def _extract_mall(row: dict[str, Any]) -> str:
    for key in ("article_mall", "mall_name", "mall", "article_mall_name"):
        val = row.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    # 从 negative_feedback 中兜底解析商城名称
    nf = row.get("negative_feedback")
    if isinstance(nf, dict):
        for r in nf.get("reason") or []:
            for item in r.get("not_interest") or []:
                if isinstance(item, dict) and item.get("type") == "mall":
                    disp = (item.get("display") or "").strip()
                    if disp:
                        return disp
    mall_id = str(row.get("mall_id") or "").strip()
    if mall_id in MALL_ID_MAP:
        return MALL_ID_MAP[mall_id]
    return "全网电商"


def _normalize_match_tokens(bike_name: str) -> list[str]:
    """根据车型名生成用于精确匹配 SMZDM 标题的核心 token。"""
    cleaned = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", " ", bike_name).strip().lower()
    raw_tokens = [t for t in cleaned.split() if len(t) >= 2]
    return raw_tokens


def is_deal_relevant_to_bike(
    bike_name: str, title: str, price: Optional[float], min_price: float = 800.0
) -> bool:
    """判断一条 SMZDM 好价是否真的对应目标公路车整车（排除配件和无关车型）。"""
    if price is None or price < min_price:
        return False
    low_title = (title or "").lower()
    if any(bad in low_title for bad in ACCESSORY_BLACKLIST):
        return False

    compact_title = re.sub(r"\s+", "", low_title)
    compact_name = re.sub(r"\s+", "", bike_name.lower())

    # 精确短语命中（如 rc120 / ncraf / edrafcues / edrafclaris）
    if compact_name in compact_title:
        return True

    # 拆词全部命中（如 ["edr", "af", "claris"] 或 ["ncr", "af"]）
    tokens = _normalize_match_tokens(bike_name)
    if tokens and all(tok in compact_title for tok in tokens):
        return True

    # 针对 EDR AF Claris，有时电商标题写成 "迪卡侬 禧玛诺 Claris 公路车" 或 "EDR Claris"
    if "claris" in compact_name and "claris" in compact_title and (
        "迪卡侬" in compact_title or "vanrysel" in compact_title or "edr" in compact_title
    ):
        return True

    return False


def scrape_smzdm_deals_for_bikes(
    bikes: list[dict[str, Any]],
    context: Any,
    *,
    limit_per_bike: int = 8,
    min_bike_price: float = 800.0,
) -> list[dict[str, Any]]:
    """
    通过本机浏览器访问什么值得买搜索页，按每个车型抓取最新全网好价（京东/天猫/淘宝/拼多多/迪卡侬等）。
    """
    if not bikes:
        return []

    page = context.new_page()
    all_deals: list[dict[str, Any]] = []

    try:
        # 先打开搜索主页以建立正常页面上下文与同源 Cookie（自动重试，避免跨境网络抖动导致整轮任务失败）
        loaded = False
        last_err: Exception | None = None
        for attempt in range(2):
            try:
                page.goto(
                    "https://search.smzdm.com/?s=%E8%BF%AA%E5%8D%A1%E4%BE%AC&channel_id=all",
                    wait_until="domcontentloaded",
                    timeout=45000,
                )
                loaded = True
                break
            except Exception as exc:
                last_err = exc
                if attempt == 0:
                    page.wait_for_timeout(2000)

        if not loaded:
            print(f"[WARN] SMZDM 页面打开超时，已跳过本轮 SMZDM 抓取（不影响迪卡侬官网监控）: {last_err}")
            return []

        page.wait_for_timeout(2500)

        for bike in bikes:
            bike_id = bike.get("id")
            bike_name = bike["name"]
            # 关键词尽量简洁精准，避免词太长导致无结果
            kw = f"迪卡侬 {bike_name}".strip()
            api_url = (
                f"/search_v4/search_data?f=web&type=faxian"
                f"&keyword={quote(kw)}&order=time&limit=20&page=1"
            )
            try:
                payload = page.evaluate(
                    """async (url) => {
                        const r = await fetch(url, { credentials: 'include' });
                        return await r.json();
                    }""",
                    api_url,
                )
            except Exception:
                continue

            rows = ((payload or {}).get("data") or {}).get("rows") or []
            matched_for_bike = 0
            seen_ids: set[str] = set()

            for row in rows:
                if not isinstance(row, dict):
                    continue
                ch_type = str(row.get("article_channel_type") or "")
                if ch_type in ("yuanchuang", "zhuanlan", "shaiwu"):
                    continue

                article_id = str(row.get("article_id") or "").strip()
                if not article_id or article_id in seen_ids:
                    continue

                title = str(row.get("article_title") or "").strip()
                price_raw = row.get("article_price") or row.get("article_subtitle") or ""
                price = parse_price_value(price_raw)
                if price is None:
                    price = parse_price_value(row.get("article_subtitle"))

                if not is_deal_relevant_to_bike(bike_name, title, price, min_price=min_bike_price):
                    continue

                seen_ids.add(article_id)
                pub_ts_raw = row.get("publish_date_lt") or "0"
                try:
                    pub_ts = int(str(pub_ts_raw))
                except ValueError:
                    pub_ts = 0

                if pub_ts > 0:
                    pub_str = datetime.fromtimestamp(pub_ts).strftime("%Y-%m-%d %H:%M")
                else:
                    pub_str = str(row.get("article_format_date") or row.get("article_date") or "")

                url = str(row.get("article_url") or "").strip()
                if url.startswith("http://"):
                    url = "https://" + url[len("http://"):]
                if not url:
                    url = f"https://www.smzdm.com/p/{article_id}/"

                all_deals.append(
                    {
                        "article_id": article_id,
                        "bike_id": bike_id,
                        "bike_name": bike_name,
                        "title": title,
                        "price": price,
                        "price_text": str(row.get("article_subtitle") or row.get("article_price") or f"¥{price:.0f}").strip(),
                        "mall": _extract_mall(row),
                        "url": url,
                        "image_url": str(row.get("article_pic") or "").strip(),
                        "published_at": pub_str,
                        "publish_ts": pub_ts,
                    }
                )
                matched_for_bike += 1
                if matched_for_bike >= limit_per_bike:
                    break

            page.wait_for_timeout(500)
    finally:
        try:
            page.close()
        except Exception:
            pass

    all_deals.sort(key=lambda d: d.get("publish_ts", 0), reverse=True)
    return all_deals
