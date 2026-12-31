#!/usr/bin/env python3
"""
GitHub Actions 云端免费定时监控入口（电脑关机也能推送到手机）。

功能：
1. 定时抓取迪卡侬中国官网（与微信小程序同源标价）关注车型的实时价格与尺码库存；
2. 若配置了 JD_COOKIE，定时抓取京东自营关注车型（如 EDR AF Claris）的实时价格与剩余库存；
3. 定时抓取什么值得买（SMZDM）关于目标车型的全网好价（覆盖京东 / 天猫 / 淘宝 / 拼多多等）；
4. 对比 cloud_state.json 中的历史价格、库存与已推 ID，发生调价、达到目标价、库存变动或出现新好价时，
   立即通过 PushPlus / Server酱 / 企业微信 / Bark 推送到手机。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from app.notifier import (
    build_price_alert_message,
    build_smzdm_alert_message,
    build_stock_alert_message,
    send_notifications,
    should_notify_price_change,
    should_notify_stock_change,
)
from app.scrapers.decathlon import scrape_decathlon
from app.scrapers.jd import scrape_jd
from app.scrapers.smzdm import scrape_smzdm_deals_for_bikes

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "cloud_config.json"
STATE_PATH = BASE_DIR / "cloud_state.json"


def _load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    if not path.exists():
        return dict(default)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return dict(default)


def _save_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _get_notify_settings() -> dict[str, str]:
    return {
        "pushplus_token": os.environ.get("PUSHPLUS_TOKEN", "").strip(),
        "serverchan_key": os.environ.get("SERVERCHAN_KEY", "").strip(),
        "wecom_webhook": os.environ.get("WECOM_WEBHOOK", "").strip(),
        "bark_url": os.environ.get("BARK_URL", "").strip(),
        "macos_notify_enabled": "false",
    }


def parse_jd_cookie_string(cookie_str: str) -> list[dict[str, Any]]:
    """将浏览器复制的京东 Cookie 字符串（兼容多行、Cookie: 前缀、中文值、引号）解析为 Playwright Cookie 列表。"""
    text = (cookie_str or "").strip()
    if not text:
        return []
    # 如果用户直接粘贴了整条 cURL 命令，自动提取 -H 'Cookie: ...' / -b '...' / --cookie '...' 里的 Cookie 内容
    if "curl " in text.lower() or "-H" in text or " -b " in text or "--cookie" in text:
        for pat in (
            r"-H\s+'cookie\s*:\s*([^']+)'",
            r'-H\s+"cookie\s*:\s*([^"]+)"',
            r"(?:-b|--cookie)\s+'([^']+)'",
            r'(?:-b|--cookie)\s+"([^"]+)"',
        ):
            m_curl = re.search(pat, text, re.IGNORECASE)
            if m_curl:
                text = m_curl.group(1).strip()
                break
    else:
        text = re.sub(r"^cookie\s*:\s*", "", text, flags=re.IGNORECASE)
    text = text.strip().strip("'\"")

    cookies: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    # 同时支持分号与换行分隔
    for part in re.split(r"[;\r\n]+", text):
        chunk = part.strip()
        if not chunk or "=" not in chunk:
            continue
        name, value = chunk.split("=", 1)
        name = name.strip()
        value = value.strip().strip('"')
        # RFC 6265 cookie-name 仅允许可见 ASCII token 字符
        if not name or not re.match(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$", name):
            continue
        if name.lower() in ("path", "domain", "expires", "max-age", "samesite", "secure", "httponly"):
            continue
        # 移除控制字符，若含中文等非 ASCII 字符则进行 URL 编码，防止 Chromium CDP 报 Invalid cookie fields
        value = re.sub(r"[\x00-\x1f\x7f]", "", value)
        try:
            value.encode("ascii")
        except UnicodeEncodeError:
            value = quote(value, safe="=+/.,:@-_~!*()%")
        if name in seen_names:
            continue
        seen_names.add(name)
        cookies.append(
            {
                "name": name,
                "value": value,
                "domain": ".jd.com",
                "path": "/",
            }
        )
    return cookies


def _launch_cloud_browser(jd_cookie: str = ""):
    from playwright.sync_api import sync_playwright

    pw = sync_playwright().start()
    launch_kwargs: dict[str, Any] = {
        "headless": True,
        "args": ["--no-sandbox", "--disable-blink-features=AutomationControlled"],
    }
    # 在 macOS 本地直接复用系统 Chrome，在 Linux GitHub Actions 上用 Playwright Chromium
    mac_chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if os.path.exists(mac_chrome):
        launch_kwargs["executable_path"] = mac_chrome

    browser = pw.chromium.launch(**launch_kwargs)
    context = browser.new_context(
        viewport={"width": 1366, "height": 860},
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        user_agent=(
            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        ),
    )
    if jd_cookie:
        parsed_cookies = parse_jd_cookie_string(jd_cookie)
        added = 0
        skipped = 0
        for c in parsed_cookies:
            try:
                context.add_cookies([c])
                added += 1
            except Exception:
                skipped += 1
        print(f"[INFO] JD_COOKIE 已载入 {added} 项（跳过 {skipped} 项无效字段）")
    return pw, browser, context


def run_cloud_monitor(dry_run: bool = False, force_summary: bool = False) -> dict[str, Any]:
    config = _load_json(CONFIG_PATH, {"bikes": []})
    state = _load_json(
        STATE_PATH,
        {
            "initialized": False,
            "last_run_at": None,
            "decathlon_prices": {},
            "jd_prices": {},
            "seen_smzdm_ids": [],
        },
    )
    notify_settings = _get_notify_settings()
    jd_cookie = os.environ.get("JD_COOKIE", "").strip()
    bikes = config.get("bikes") or []
    global_notify_mode = config.get("notify_mode", "drop_or_target")
    min_change = float(config.get("min_change_yuan", 1))
    smzdm_enabled = bool(config.get("smzdm_enabled", True))
    smzdm_max_age_days = int(config.get("smzdm_max_age_days", 14))
    smzdm_notify_mode = config.get("smzdm_notify_mode", "all_new")  # all_new | target_only

    first_run = not bool(state.get("initialized", False))
    decathlon_state: dict[str, Any] = state.setdefault("decathlon_prices", {})
    jd_state: dict[str, Any] = state.setdefault("jd_prices", {})
    seen_smzdm_ids: list[str] = list(state.get("seen_smzdm_ids") or [])
    seen_set = set(seen_smzdm_ids)

    alerts_to_send: list[tuple[str, str]] = []
    summary_lines: list[str] = []

    pw, browser, context = _launch_cloud_browser(jd_cookie=jd_cookie)
    try:
        # 1. 抓取迪卡侬官网价格与库存
        for bike in bikes:
            name = bike["name"]
            target_price = bike.get("target_price")
            watch_stock = bool(bike.get("watch_stock", False))
            bike_notify_mode = "any_change" if bike.get("watch_any_price_change") else global_notify_mode
            url = (bike.get("decathlon_url") or "").strip()
            if not url:
                continue

            res = scrape_decathlon(url, context)
            if res.status == "ok" and res.price is not None:
                prev_rec = decathlon_state.get(name) or {}
                old_price = prev_rec.get("price")
                old_stock = prev_rec.get("stock_status")
                prev_low = prev_rec.get("lowest_price")
                new_low = min(prev_low, res.price) if prev_low is not None else res.price

                decathlon_state[name] = {
                    "price": res.price,
                    "lowest_price": new_low,
                    "stock_status": res.stock_status,
                    "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }

                target_str = f" / 目标 ≤ ¥{target_price}" if target_price else ""
                summary_lines.append(
                    f"- **{name}**（迪卡侬官方）：**¥{res.price:.0f}**（{res.stock_status or '有货'}{target_str}）"
                )

                if not first_run:
                    p_send, p_reason = should_notify_price_change(
                        notify_mode=bike_notify_mode,
                        min_change_yuan=min_change,
                        old_price=old_price,
                        new_price=res.price,
                        target_price=target_price,
                    )
                    s_send, s_reason = (
                        should_notify_stock_change(old_stock, res.stock_status)
                        if watch_stock
                        else (False, "")
                    )
                    if p_send or s_send:
                        if s_send and not p_send:
                            alerts_to_send.append(
                                build_stock_alert_message(
                                    bike_name=name,
                                    platform_key="decathlon",
                                    listing_title=res.title or name,
                                    old_stock=old_stock or "",
                                    new_stock=res.stock_status or "",
                                    current_price=res.price,
                                    old_price=old_price,
                                    url=url,
                                )
                            )
                        else:
                            reason = " + ".join(r for r in (p_reason, s_reason) if r)
                            alerts_to_send.append(
                                build_price_alert_message(
                                    bike_name=name,
                                    platform_key="decathlon",
                                    listing_title=res.title or name,
                                    old_price=old_price,
                                    new_price=res.price,
                                    target_price=target_price,
                                    lowest_price=new_low,
                                    stock_status=res.stock_status,
                                    promo_note=res.promo_note,
                                    url=url,
                                    reason=reason,
                                )
                            )
            else:
                summary_lines.append(f"- **{name}**（迪卡侬官方）：抓取失败（{res.message}）")

        # 2. 抓取京东自营价格与库存（如配置了 jd_url）
        for bike in bikes:
            name = bike["name"]
            jd_url = (bike.get("jd_url") or bike.get("jd_reference_url") or "").strip()
            if not jd_url:
                continue
            target_price = bike.get("target_price")
            watch_stock = bool(bike.get("watch_stock", True))
            bike_notify_mode = "any_change" if bike.get("watch_any_price_change", True) else global_notify_mode
            prev_rec = jd_state.get(name) or {}

            if not jd_cookie:
                last_p = prev_rec.get("price")
                last_s = prev_rec.get("stock_status") or "未抓取"
                price_hint = f"上次记录 ¥{last_p:g} / {last_s}" if last_p else "未配置 JD_COOKIE"
                print(
                    f"[INFO] {name} 京东直抓已跳过（未在 GitHub Secrets 配置 JD_COOKIE），当前靠 SMZDM 监控。"
                )
                summary_lines.append(
                    f"- **{name}**（京东自营）：{price_hint}（云端直抓需配置 Secrets `JD_COOKIE`，或使用本机看板）"
                )
                continue

            res = scrape_jd(jd_url, context)
            if res.status == "ok" and (res.price is not None or res.stock_status):
                old_price = prev_rec.get("price")
                old_stock = prev_rec.get("stock_status")
                new_price = res.price if res.price is not None else old_price
                new_stock = res.stock_status or old_stock or ""
                prev_low = prev_rec.get("lowest_price")
                new_low = (
                    min(prev_low, new_price)
                    if (prev_low is not None and new_price is not None)
                    else new_price
                )

                jd_state[name] = {
                    "price": new_price,
                    "lowest_price": new_low,
                    "stock_status": new_stock,
                    "last_status": "ok",
                    "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }

                p_text = f"**¥{new_price:g}**" if new_price is not None else "价格未知"
                summary_lines.append(f"- **{name}**（京东自营）：{p_text}（{new_stock}）")

                p_send, p_reason = (
                    should_notify_price_change(
                        notify_mode=bike_notify_mode,
                        min_change_yuan=0.01 if bike_notify_mode == "any_change" else min_change,
                        old_price=old_price,
                        new_price=new_price,
                        target_price=target_price,
                    )
                    if new_price is not None
                    else (False, "")
                )
                s_send, s_reason = (
                    should_notify_stock_change(old_stock, new_stock)
                    if watch_stock
                    else (False, "")
                )

                if p_send or s_send:
                    if s_send and not p_send:
                        alerts_to_send.append(
                            build_stock_alert_message(
                                bike_name=name,
                                platform_key="jd",
                                listing_title=res.title or name,
                                old_stock=old_stock or "",
                                new_stock=new_stock,
                                current_price=new_price,
                                old_price=old_price,
                                url=jd_url,
                            )
                        )
                    else:
                        reason = " + ".join(r for r in (p_reason, s_reason) if r)
                        alerts_to_send.append(
                            build_price_alert_message(
                                bike_name=name,
                                platform_key="jd",
                                listing_title=res.title or name,
                                old_price=old_price,
                                new_price=new_price,
                                target_price=target_price,
                                lowest_price=new_low,
                                stock_status=new_stock,
                                promo_note="",
                                url=jd_url,
                                reason=reason,
                            )
                        )
            elif res.status in ("login_required", "captcha_required"):
                prev_status = prev_rec.get("last_status")
                jd_state[name] = {
                    **prev_rec,
                    "last_status": res.status,
                    "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }
                summary_lines.append(f"- **{name}**（京东自营）：需更新登录态（{res.status}）")
                # 仅在首次失效时提醒一次，避免每 2 小时刷屏
                if prev_status != res.status:
                    alerts_to_send.append(
                        (
                            f"⚠️ {name} 京东云端监控登录态已失效",
                            f"- **车型**：{name}\n- **状态**：{res.status}\n- **说明**：{res.message}\n"
                            f"- **处理方式**：重新复制浏览器京东 Cookie 更新 GitHub Secret `JD_COOKIE`，或在本机看板监测。\n"
                            f"- **商品链接**：[点击查看京东商品页]({jd_url})",
                        )
                    )
            else:
                print(f"[WARN] {name} 京东抓取失败: {res.message}")
                summary_lines.append(f"- **{name}**（京东自营）：本次抓取异常（{res.message}）")

        # 3. 抓取什么值得买（SMZDM）全网好价（覆盖京东/淘宝/天猫/拼多多等）
        smzdm_deals: list[dict[str, Any]] = []
        new_smzdm_deals: list[dict[str, Any]] = []
        if smzdm_enabled and bikes:
            try:
                smzdm_deals = scrape_smzdm_deals_for_bikes(
                    [{"id": idx + 1, "name": b["name"]} for idx, b in enumerate(bikes)],
                    context,
                    limit_per_bike=6,
                )
            except Exception as exc:
                print(f"[WARN] SMZDM 抓取异常，已跳过本轮 SMZDM 检查: {exc}")
                smzdm_deals = []
            now_ts = int(time.time())
            cutoff_ts = now_ts - smzdm_max_age_days * 86400
            target_map = {b["name"]: b.get("target_price") for b in bikes}

            for deal in smzdm_deals:
                aid = str(deal["article_id"])
                if aid in seen_set:
                    continue
                seen_set.add(aid)
                seen_smzdm_ids.append(aid)
                new_smzdm_deals.append(deal)

                if first_run:
                    continue
                if deal.get("publish_ts", 0) and deal["publish_ts"] < cutoff_ts:
                    continue
                tp = target_map.get(deal["bike_name"])
                if smzdm_notify_mode == "target_only" and (tp is None or deal["price"] > tp):
                    continue
                alerts_to_send.append(
                    build_smzdm_alert_message(
                        bike_name=deal["bike_name"],
                        title_text=deal["title"],
                        price=deal["price"],
                        price_text=deal["price_text"],
                        mall=deal["mall"],
                        published_at=deal["published_at"],
                        url=deal["url"],
                        target_price=tp,
                    )
                )

            if smzdm_deals:
                summary_lines.append("")
                summary_lines.append("**🔥 近期 SMZDM 全网好价参考（京东/淘宝/天猫等）**：")
                picked: list[dict[str, Any]] = []
                for b in bikes:
                    bn = b["name"]
                    match = next((x for x in smzdm_deals if x["bike_name"] == bn), None)
                    if match:
                        picked.append(match)
                for d in picked:
                    summary_lines.append(
                        f"- [{d['bike_name']}] {d['mall']} **¥{d['price']:.0f}**（{d['published_at']}）· [{d['title'][:30]}]({d['url']})"
                    )
    finally:
        try:
            context.close()
            browser.close()
            pw.stop()
        except Exception:
            pass

    if (first_run and config.get("first_run_summary", True)) or force_summary:
        title = (
            "🚲 迪卡侬云端比价监控已上线（当前报价汇总）"
            if first_run
            else "🚲 迪卡侬公路车当前跨平台报价汇总"
        )
        alerts_to_send.insert(0, (title, "\n".join(summary_lines)))

    sent_report = []
    if dry_run:
        print("=== DRY RUN (不发送通知，不写回 cloud_state.json) ===")
        print("\n".join(summary_lines))
        print(f"待推送告警数: {len(alerts_to_send)}")
        for t, b in alerts_to_send:
            print(f"\n[ALERT] {t}\n{b}")
    else:
        for t, b in alerts_to_send:
            res = send_notifications(notify_settings, t, b)
            sent_report.append({"title": t, "results": res})
            print(f"[NOTIFY] {t} -> {res}")

        state["initialized"] = True
        state["last_run_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        state["seen_smzdm_ids"] = seen_smzdm_ids[-500:]
        _save_json(STATE_PATH, state)

    return {
        "first_run": first_run,
        "summary_lines": summary_lines,
        "smzdm_count": len(smzdm_deals),
        "new_smzdm_count": len(new_smzdm_deals),
        "alerts_count": len(alerts_to_send),
        "sent_report": sent_report,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="迪卡侬公路车云端免费定时比价监控")
    parser.add_argument("--dry-run", action="store_true", help="仅测试抓取与输出，不发推送、不更新状态文件")
    parser.add_argument("--force-summary", action="store_true", help="强制推送一次当前报价汇总到手机")
    args = parser.parse_args()
    run_cloud_monitor(dry_run=args.dry_run, force_summary=args.force_summary)


if __name__ == "__main__":
    main()
