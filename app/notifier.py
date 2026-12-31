from __future__ import annotations

import platform
import subprocess
from typing import Any, Optional

import httpx

from app.config import PLATFORMS


def should_notify_price_change(
    *,
    notify_mode: str,
    min_change_yuan: float,
    old_price: Optional[float],
    new_price: float,
    target_price: Optional[float],
) -> tuple[bool, str]:
    """根据用户配置的通知策略判定是否触发推送，并返回提醒原因标签。"""
    diff = round(new_price - old_price, 2) if old_price is not None else 0.0
    is_drop = old_price is not None and diff <= -max(0.01, min_change_yuan)
    is_rise = old_price is not None and diff >= max(0.01, min_change_yuan)
    hit_target = target_price is not None and new_price <= target_price
    newly_hit_target = hit_target and (old_price is None or old_price > target_price or is_drop)

    if notify_mode == "any_change":
        if is_drop:
            return True, f"降价 ¥{abs(diff):.2f}"
        if is_rise:
            return True, f"涨价 ¥{abs(diff):.2f}"
        if newly_hit_target:
            return True, f"已达目标价 ≤ ¥{target_price:.0f}"
        return False, ""

    if notify_mode == "drop_only":
        if is_drop:
            return True, f"降价 ¥{abs(diff):.2f}"
        return False, ""

    if notify_mode == "target_only":
        if newly_hit_target:
            return True, f"已达目标价 ≤ ¥{target_price:.0f}"
        return False, ""

    # 默认: drop_or_target
    if is_drop and hit_target:
        return True, f"降价 ¥{abs(diff):.2f} 且达到目标价 ≤ ¥{target_price:.0f}"
    if is_drop:
        return True, f"降价 ¥{abs(diff):.2f}"
    if newly_hit_target:
        return True, f"已达目标价 ≤ ¥{target_price:.0f}"
    return False, ""


def should_notify_stock_change(
    old_stock: Optional[str], new_stock: Optional[str]
) -> tuple[bool, str]:
    """判断商品库存状态是否发生有意义的变化（如 仅剩1件 -> 无货 / 仅剩3件 / 有货）。"""
    old_clean = (old_stock or "").strip()
    new_clean = (new_stock or "").strip()
    if not old_clean or not new_clean:
        return False, ""
    if old_clean == new_clean:
        return False, ""
    return True, f"库存变动（{old_clean} → {new_clean}）"


def _send_macos_notification(title: str, body: str) -> dict[str, Any]:
    if platform.system() != "Darwin":
        return {"channel": "macos", "ok": False, "detail": "非 macOS 环境"}
    safe_title = title.replace('"', '\\"')
    safe_body = body.replace("\n", " ").replace('"', '\\"')[:180]
    try:
        subprocess.run(
            ["osascript", "-e", f'display notification "{safe_body}" with title "{safe_title}"'],
            check=True,
            capture_output=True,
            timeout=5,
        )
        return {"channel": "macos", "ok": True, "detail": "已发送系统通知"}
    except Exception as exc:
        return {"channel": "macos", "ok": False, "detail": str(exc)}


def send_notifications(settings: dict[str, str], title: str, markdown_body: str) -> list[dict[str, Any]]:
    """向用户配置的所有微信推送渠道（PushPlus / Server酱 / 企业微信）及 macOS 弹窗发送消息。"""
    results: list[dict[str, Any]] = []

    pushplus_token = (settings.get("pushplus_token") or "").strip()
    serverchan_key = (settings.get("serverchan_key") or "").strip()
    wecom_webhook = (settings.get("wecom_webhook") or "").strip()
    bark_url = (settings.get("bark_url") or "").strip()
    macos_enabled = (settings.get("macos_notify_enabled") or "false").lower() == "true"

    with httpx.Client(timeout=12.0) as client:
        if pushplus_token:
            try:
                resp = client.post(
                    "https://www.pushplus.plus/send",
                    json={
                        "token": pushplus_token,
                        "title": title,
                        "content": markdown_body,
                        "template": "markdown",
                    },
                )
                data = resp.json()
                ok = resp.status_code == 200 and data.get("code") == 200
                results.append(
                    {"channel": "pushplus", "ok": ok, "detail": data.get("msg", resp.text[:120])}
                )
            except Exception as exc:
                results.append({"channel": "pushplus", "ok": False, "detail": str(exc)})

        if serverchan_key:
            try:
                resp = client.post(
                    f"https://sctapi.ftqq.com/{serverchan_key}.send",
                    data={"title": title, "desp": markdown_body},
                )
                data = resp.json()
                ok = resp.status_code == 200 and data.get("code") == 0
                results.append(
                    {"channel": "serverchan", "ok": ok, "detail": data.get("message", resp.text[:120])}
                )
            except Exception as exc:
                results.append({"channel": "serverchan", "ok": False, "detail": str(exc)})

        if wecom_webhook:
            try:
                resp = client.post(
                    wecom_webhook,
                    json={
                        "msgtype": "markdown",
                        "markdown": {"content": f"### {title}\n{markdown_body}"},
                    },
                )
                data = resp.json()
                ok = resp.status_code == 200 and data.get("errcode") == 0
                results.append(
                    {"channel": "wecom", "ok": ok, "detail": data.get("errmsg", resp.text[:120])}
                )
            except Exception as exc:
                results.append({"channel": "wecom", "ok": False, "detail": str(exc)})

        if bark_url:
            try:
                endpoint = bark_url.rstrip("/")
                plain = markdown_body.replace("**", "").replace("- ", "")
                resp = client.post(
                    endpoint,
                    json={
                        "title": title,
                        "body": plain[:800],
                        "group": "迪卡侬比价",
                    },
                )
                data = resp.json() if resp.headers.get("content-type", "").startswith("application/json") else {}
                ok = resp.status_code == 200 and (data.get("code", 200) == 200)
                results.append(
                    {"channel": "bark", "ok": ok, "detail": data.get("message", resp.text[:120])}
                )
            except Exception as exc:
                results.append({"channel": "bark", "ok": False, "detail": str(exc)})

    if macos_enabled:
        plain = markdown_body.replace("**", "").replace("- ", "")
        results.append(_send_macos_notification(title, plain))

    return results


def build_price_alert_message(
    *,
    bike_name: str,
    platform_key: str,
    listing_title: str,
    old_price: Optional[float],
    new_price: float,
    target_price: Optional[float],
    lowest_price: Optional[float],
    stock_status: str,
    promo_note: str,
    url: str,
    reason: str,
) -> tuple[str, str]:
    platform_label = PLATFORMS.get(platform_key, platform_key)
    title = f"🚲 {bike_name} {reason}（现价 ¥{new_price:.0f}）"
    lines = [
        f"- **车型**：{bike_name}",
        f"- **渠道**：{platform_label}",
        f"- **当前价格**：**¥{new_price:.2f}**",
    ]
    if old_price is not None:
        diff = new_price - old_price
        sign = "+" if diff > 0 else ""
        lines.append(f"- **上次价格**：¥{old_price:.2f}（变动 `{sign}{diff:.2f}` 元）")
    if lowest_price is not None:
        lines.append(f"- **历史最低**：¥{lowest_price:.2f}")
    if target_price is not None:
        lines.append(f"- **心理目标价**：¥{target_price:.2f}")
    if stock_status:
        lines.append(f"- **库存状态**：{stock_status}")
    if promo_note:
        lines.append(f"- **促销备注**：{promo_note}")
    if listing_title:
        lines.append(f"- **商品名称**：{listing_title}")
    if url:
        lines.append(f"- **商品链接**：[点击前往查看]({url})")
    return title, "\n".join(lines)


def build_stock_alert_message(
    *,
    bike_name: str,
    platform_key: str,
    listing_title: str,
    old_stock: str,
    new_stock: str,
    current_price: Optional[float],
    old_price: Optional[float],
    url: str,
    extra_reason: str = "",
) -> tuple[str, str]:
    platform_label = PLATFORMS.get(platform_key, platform_key)
    headline = f"📦 {bike_name} 库存变动：{old_stock} → {new_stock}"
    if extra_reason:
        headline += f"（{extra_reason}）"
    lines = [
        f"- **车型**：{bike_name}",
        f"- **渠道**：{platform_label}",
        f"- **库存变化**：`{old_stock}` → **`{new_stock}`**",
    ]
    if current_price is not None:
        price_line = f"- **当前价格**：**¥{current_price:.2f}**"
        if old_price is not None and abs(current_price - old_price) >= 0.01:
            diff = current_price - old_price
            sign = "+" if diff > 0 else ""
            price_line += f"（上次 ¥{old_price:.2f}，变动 `{sign}{diff:.2f}` 元）"
        lines.append(price_line)
    if listing_title:
        lines.append(f"- **商品名称**：{listing_title}")
    if url:
        lines.append(f"- **商品链接**：[点击前往查看]({url})")
    return headline, "\n".join(lines)


def build_smzdm_alert_message(
    *,
    bike_name: str,
    title_text: str,
    price: float,
    price_text: str,
    mall: str,
    published_at: str,
    url: str,
    target_price: Optional[float] = None,
) -> tuple[str, str]:
    hit_tag = "🎯 已达目标价！" if (target_price is not None and price <= target_price) else "🔥 全网好价线索"
    title = f"{hit_tag} {bike_name} · {mall} ¥{price:.0f}"
    lines = [
        f"- **车型**：{bike_name}",
        f"- **来源电商**：{mall}（什么值得买爆料）",
        f"- **好价金额**：**¥{price:.2f}**（{price_text}）",
    ]
    if target_price is not None:
        lines.append(f"- **你的目标价**：¥{target_price:.2f}")
    if published_at:
        lines.append(f"- **爆料时间**：{published_at}")
    lines.append(f"- **爆料标题**：{title_text}")
    lines.append(f"- **直达链接**：[点击查看优惠详情]({url})")
    return title, "\n".join(lines)
