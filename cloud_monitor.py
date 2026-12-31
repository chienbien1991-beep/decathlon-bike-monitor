#!/usr/bin/env python3
"""
GitHub Actions 云端免费定时监控入口（电脑关机也能推送到手机）。

功能：
1. 定时抓取迪卡侬中国官网（与微信小程序同源标价）关注车型的实时价格与尺码库存；
2. 定时抓取什么值得买（SMZDM）关于目标车型的全网好价（覆盖京东 / 天猫 / 淘宝 / 拼多多等）；
3. 对比 cloud_state.json 中的历史价格与已推 ID，发生降价、达到目标价或出现新好价时，
   立即通过 PushPlus / Server酱 / 企业微信 / Bark 推送到手机。
"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from app.notifier import (
    build_price_alert_message,
    build_smzdm_alert_message,
    send_notifications,
    should_notify_price_change,
)
from app.scrapers.decathlon import scrape_decathlon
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


def _launch_cloud_browser():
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
    return pw, browser, context


def run_cloud_monitor(dry_run: bool = False, force_summary: bool = False) -> dict[str, Any]:
    config = _load_json(CONFIG_PATH, {"bikes": []})
    state = _load_json(
        STATE_PATH,
        {"initialized": False, "last_run_at": None, "decathlon_prices": {}, "seen_smzdm_ids": []},
    )
    notify_settings = _get_notify_settings()
    bikes = config.get("bikes") or []
    notify_mode = config.get("notify_mode", "drop_or_target")
    min_change = float(config.get("min_change_yuan", 1))
    smzdm_enabled = bool(config.get("smzdm_enabled", True))
    smzdm_max_age_days = int(config.get("smzdm_max_age_days", 14))
    smzdm_notify_mode = config.get("smzdm_notify_mode", "all_new")  # all_new | target_only

    first_run = not bool(state.get("initialized", False))
    decathlon_state: dict[str, Any] = state.setdefault("decathlon_prices", {})
    seen_smzdm_ids: list[str] = list(state.get("seen_smzdm_ids") or [])
    seen_set = set(seen_smzdm_ids)

    alerts_to_send: list[tuple[str, str]] = []
    summary_lines: list[str] = []

    pw, browser, context = _launch_cloud_browser()
    try:
        # 1. 抓取迪卡侬官网价格
        for bike in bikes:
            name = bike["name"]
            target_price = bike.get("target_price")
            url = (bike.get("decathlon_url") or "").strip()
            if not url:
                summary_lines.append(
                    f"- **{name}**：迪卡侬官网未上架（已开启 SMZDM 全网好价监控，目标价 ≤ ¥{target_price}）"
                )
                continue

            res = scrape_decathlon(url, context)
            if res.status == "ok" and res.price is not None:
                prev_rec = decathlon_state.get(name) or {}
                old_price = prev_rec.get("price")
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

                # 非首次运行时，触发变价或达目标价告警
                if not first_run:
                    should_send, reason = should_notify_price_change(
                        notify_mode=notify_mode,
                        min_change_yuan=min_change,
                        old_price=old_price,
                        new_price=res.price,
                        target_price=target_price,
                    )
                    if should_send:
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

        # 2. 抓取什么值得买（SMZDM）全网好价（覆盖京东/淘宝/天猫/拼多多等）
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

                # 首次初始化不轰炸旧爆料，只从第二次开始推最新出现的爆料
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
                # 每款关注车型各展示 1 条最新好价，确保 4 款车都一目了然
                picked: list[dict[str, Any]] = []
                seen_bikes: set[str] = set()
                for b in bikes:
                    bn = b["name"]
                    match = next((x for x in smzdm_deals if x["bike_name"] == bn), None)
                    if match:
                        picked.append(match)
                        seen_bikes.add(bn)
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

    # 首次运行或用户手动要求汇总时，发送一条汇总通知确认云端上线正常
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
        # 最多保留最近 500 条已推 SMZDM ID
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
