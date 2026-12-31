from __future__ import annotations

import threading
import time
from typing import Any

from app.config import PLATFORMS
from app.db import Database
from app.notifier import (
    build_price_alert_message,
    build_smzdm_alert_message,
    build_stock_alert_message,
    send_notifications,
    should_notify_price_change,
    should_notify_stock_change,
)
from app.scrapers.base import ScrapeResult
from app.scrapers.browser_manager import open_persistent_context
from app.scrapers.decathlon import scrape_decathlon
from app.scrapers.jd import scrape_jd
from app.scrapers.smzdm import scrape_smzdm_deals_for_bikes
from app.scrapers.taobao import scrape_taobao

_RUN_LOCK = threading.Lock()
_CHECK_PROGRESS: dict[str, Any] = {
    "running": False,
    "total": 0,
    "completed": 0,
    "current": "",
}


def get_check_progress() -> dict[str, Any]:
    return dict(_CHECK_PROGRESS)


def _scrape_with_context(listing: dict[str, Any], context: Any) -> ScrapeResult:
    platform = listing["platform"]
    url = (listing.get("url") or "").strip()
    if platform == "miniprogram":
        return ScrapeResult(
            status="manual_only",
            message="微信小程序条目不支持后台自动抓取，请使用「记录价格」手动录入券后价。",
        )
    if not url:
        return ScrapeResult(status="error", message="未填写商品链接")
    if platform == "decathlon":
        return scrape_decathlon(url, context)
    if platform == "jd":
        return scrape_jd(url, context)
    if platform == "taobao":
        return scrape_taobao(url, context)
    return ScrapeResult(status="error", message=f"未知平台: {platform}")


def _process_scrape_result(
    db: Database,
    listing: dict[str, Any],
    bike: dict[str, Any],
    result: ScrapeResult,
    settings: dict[str, str],
) -> dict[str, Any]:
    notified = False
    notify_results: list[dict[str, Any]] = []
    prev_status = listing.get("last_status", "")

    if result.status == "ok" and (result.price is not None or result.stock_status):
        obs_price = result.price if result.price is not None else (listing.get("current_price") or 0.0)
        if obs_price > 0:
            obs = db.record_price_observation(
                listing["id"],
                obs_price,
                original_price=result.original_price,
                title=result.title,
                image_url=result.image_url,
                stock_status=result.stock_status,
                size_stocks=result.size_stocks,
                promo_note=result.promo_note,
                source="auto",
                status="ok",
                message=result.message,
            )
            updated_listing = obs["listing"]
        else:
            updated_listing = db.record_check_failure(listing["id"], "ok", result.message) or listing
            obs = {
                "listing": updated_listing,
                "old_price": listing.get("current_price"),
                "new_price": None,
                "changed": False,
                "old_stock": listing.get("stock_status") or "",
                "new_stock": result.stock_status or "",
                "stock_changed": bool(
                    listing.get("stock_status")
                    and result.stock_status
                    and listing.get("stock_status") != result.stock_status
                ),
            }

        min_change = float(settings.get("min_change_yuan") or "1")
        # 京东监控或包含 EDR AF Claris 时，任何涨跌调价和库存变化都立即提醒
        notify_mode = settings.get("notify_mode") or "drop_or_target"
        if listing["platform"] == "jd":
            notify_mode = "any_change"

        price_should_send, price_reason = (
            should_notify_price_change(
                notify_mode=notify_mode,
                min_change_yuan=min_change,
                old_price=obs["old_price"],
                new_price=obs["new_price"],
                target_price=bike.get("target_price"),
            )
            if obs["new_price"] is not None
            else (False, "")
        )
        stock_should_send, stock_reason = should_notify_stock_change(
            obs.get("old_stock"), obs.get("new_stock")
        )

        reasons = [r for r in (price_reason, stock_reason) if r]
        should_send = price_should_send or stock_should_send
        if should_send:
            if stock_should_send and not price_should_send:
                title, body = build_stock_alert_message(
                    bike_name=bike["name"],
                    platform_key=listing["platform"],
                    listing_title=updated_listing.get("title") or "",
                    old_stock=obs.get("old_stock") or "",
                    new_stock=obs.get("new_stock") or "",
                    current_price=obs["new_price"],
                    old_price=obs["old_price"],
                    url=updated_listing.get("url") or "",
                )
            else:
                title, body = build_price_alert_message(
                    bike_name=bike["name"],
                    platform_key=listing["platform"],
                    listing_title=updated_listing.get("title") or "",
                    old_price=obs["old_price"],
                    new_price=obs["new_price"],
                    target_price=bike.get("target_price"),
                    lowest_price=updated_listing.get("lowest_price"),
                    stock_status=updated_listing.get("stock_status") or "",
                    promo_note=updated_listing.get("promo_note") or "",
                    url=updated_listing.get("url") or "",
                    reason=" + ".join(reasons),
                )
            notify_results = send_notifications(settings, title, body)
            notified = any(r.get("ok") for r in notify_results)

        db.add_check_log(
            listing_id=listing["id"],
            bike_name=bike["name"],
            platform=listing["platform"],
            status="ok",
            price=result.price,
            message=result.message + (f"（{' + '.join(reasons)}，已触发推送）" if should_send else ""),
            notified=notified,
        )
        return {
            "listing_id": listing["id"],
            "bike_name": bike["name"],
            "platform": listing["platform"],
            "status": "ok",
            "price": result.price,
            "old_price": obs["old_price"],
            "changed": obs["changed"],
            "stock_status": obs.get("new_stock"),
            "stock_changed": obs.get("stock_changed", False),
            "notified": notified,
            "notify_results": notify_results,
            "message": result.message,
        }

    # 非 ok 状态（manual_only / login_required / captcha_required / error）
    if result.status != "manual_only":
        db.record_check_failure(listing["id"], result.status, result.message)
        # 仅在首次进入 login_required / captcha_required 时提醒，避免反复刷屏
        notify_auth = (settings.get("notify_on_auth_needed") or "true").lower() == "true"
        if (
            notify_auth
            and result.status in ("login_required", "captcha_required")
            and prev_status != result.status
        ):
            platform_label = PLATFORMS.get(listing["platform"], listing["platform"])
            title = f"⚠️ {platform_label}需要手动处理验证/登录"
            body = (
                f"- **受影响车型**：{bike['name']}\n"
                f"- **状态**：{result.status}\n"
                f"- **说明**：{result.message}\n"
                f"- **建议**：打开本地比价看板，点击「京东/淘宝登录助手」完成登录或验证即可恢复。"
            )
            notify_results = send_notifications(settings, title, body)
            notified = any(r.get("ok") for r in notify_results)

        db.add_check_log(
            listing_id=listing["id"],
            bike_name=bike["name"],
            platform=listing["platform"],
            status=result.status,
            price=None,
            message=result.message,
            notified=notified,
        )

    return {
        "listing_id": listing["id"],
        "bike_name": bike["name"],
        "platform": listing["platform"],
        "status": result.status,
        "price": None,
        "notified": notified,
        "message": result.message,
    }


def check_single_listing(db: Database, listing_id: int) -> dict[str, Any]:
    listing = db.get_listing(listing_id)
    if not listing:
        raise ValueError(f"监控条目 {listing_id} 不存在")
    bike = db.get_bike(listing["bike_id"])
    if not bike:
        raise ValueError(f"关联车型 {listing['bike_id']} 不存在")
    settings = db.get_settings()

    if listing["platform"] == "miniprogram":
        return _process_scrape_result(
            db,
            listing,
            bike,
            ScrapeResult(status="manual_only", message="微信小程序条目请手动记录券后价"),
            settings,
        )

    if not _RUN_LOCK.acquire(blocking=False):
        return {
            "listing_id": listing_id,
            "status": "busy",
            "message": "当前已有巡检任务正在执行，请稍候再试。",
        }

    headless = (settings.get("headless_browser") or "true").lower() == "true"
    try:
        _CHECK_PROGRESS.update(
            {"running": True, "total": 1, "completed": 0, "current": f"{bike['name']} ({listing['platform']})"}
        )
        with open_persistent_context(headless=headless) as context:
            res = _scrape_with_context(listing, context)
        out = _process_scrape_result(db, listing, bike, res, settings)
        _CHECK_PROGRESS["completed"] = 1
        return out
    finally:
        _CHECK_PROGRESS.update({"running": False, "current": ""})
        _RUN_LOCK.release()


def _run_smzdm_with_context(
    db: Database, bikes: list[dict[str, Any]], context: Any, settings: dict[str, str]
) -> dict[str, Any]:
    had_existing = len(db.list_smzdm_deals(limit=1)) > 0
    deals = scrape_smzdm_deals_for_bikes(bikes, context, limit_per_bike=6)
    new_deals = db.upsert_smzdm_deals(deals)
    target_map = {b["name"]: b.get("target_price") for b in bikes}
    cutoff_ts = int(time.time()) - 14 * 86400
    notified_count = 0

    # 首次初始化仅收录不刷屏，之后出现最近14天的新好价自动推送
    if had_existing:
        for d in new_deals:
            if d.get("publish_ts", 0) and d["publish_ts"] < cutoff_ts:
                continue
            tp = target_map.get(d["bike_name"])
            title, body = build_smzdm_alert_message(
                bike_name=d["bike_name"],
                title_text=d["title"],
                price=d["price"],
                price_text=d["price_text"],
                mall=d["mall"],
                published_at=d["published_at"],
                url=d["url"],
                target_price=tp,
            )
            res = send_notifications(settings, title, body)
            if any(r.get("ok") for r in res):
                db.mark_smzdm_notified(d["article_id"])
                notified_count += 1

    db.add_check_log(
        listing_id=None,
        bike_name="全部车型",
        platform="smzdm",
        status="ok",
        price=None,
        message=f"SMZDM 抓取 {len(deals)} 条好价（新增 {len(new_deals)} 条）",
        notified=notified_count > 0,
    )
    return {
        "total": len(deals),
        "new_count": len(new_deals),
        "notified_count": notified_count,
        "deals": deals,
    }


def check_smzdm_deals(db: Database) -> dict[str, Any]:
    if not _RUN_LOCK.acquire(blocking=False):
        return {"started": False, "busy": True, "message": "已有检测任务正在运行中"}
    settings = db.get_settings()
    headless = (settings.get("headless_browser") or "true").lower() == "true"
    bikes = db.list_bikes_with_listings()
    try:
        _CHECK_PROGRESS.update({"running": True, "total": 1, "completed": 0, "current": "什么值得买（SMZDM）全网好价"})
        with open_persistent_context(headless=headless) as context:
            out = _run_smzdm_with_context(db, bikes, context, settings)
        _CHECK_PROGRESS["completed"] = 1
        return {"started": True, "busy": False, "message": f"SMZDM 更新完成，共 {out['total']} 条好价（新增 {out['new_count']} 条）", **out}
    finally:
        _CHECK_PROGRESS.update({"running": False, "current": ""})
        _RUN_LOCK.release()


def check_all_listings(db: Database) -> dict[str, Any]:
    if not _RUN_LOCK.acquire(blocking=False):
        return {"started": False, "busy": True, "message": "已有检测任务正在运行中", "results": []}

    settings = db.get_settings()
    headless = (settings.get("headless_browser") or "true").lower() == "true"
    smzdm_enabled = (settings.get("smzdm_enabled") or "true").lower() == "true"
    listings = [
        l for l in db.list_enabled_listings() if l["platform"] != "miniprogram" and (l.get("url") or "").strip()
    ]
    bikes_list = db.list_bikes_with_listings()
    bikes_map = {b["id"]: b for b in bikes_list}
    results: list[dict[str, Any]] = []
    smzdm_summary: dict[str, Any] | None = None
    total_steps = len(listings) + (1 if smzdm_enabled else 0)

    try:
        _CHECK_PROGRESS.update({"running": True, "total": total_steps, "completed": 0, "current": ""})
        if total_steps == 0:
            return {"started": True, "busy": False, "message": "暂无可自动检测的链接", "results": []}

        with open_persistent_context(headless=headless) as context:
            for idx, listing in enumerate(listings):
                bike = bikes_map.get(listing["bike_id"])
                if not bike:
                    continue
                _CHECK_PROGRESS["current"] = f"{bike['name']} · {PLATFORMS.get(listing['platform'], listing['platform'])}"
                res = _scrape_with_context(listing, context)
                results.append(_process_scrape_result(db, listing, bike, res, settings))
                _CHECK_PROGRESS["completed"] = idx + 1

            if smzdm_enabled and bikes_list:
                _CHECK_PROGRESS["current"] = "什么值得买（SMZDM）全网好价"
                smzdm_summary = _run_smzdm_with_context(db, bikes_list, context, settings)
                _CHECK_PROGRESS["completed"] = total_steps

        return {
            "started": True,
            "busy": False,
            "message": f"完成 {len(results)} 个渠道检测" + (f" + SMZDM {smzdm_summary['total']} 条好价" if smzdm_summary else ""),
            "results": results,
            "smzdm": smzdm_summary,
        }
    finally:
        _CHECK_PROGRESS.update({"running": False, "current": ""})
        _RUN_LOCK.release()
