from __future__ import annotations

import threading
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from app.config import HOST, PLATFORMS, PORT, STATIC_DIR
from app.db import Database
from app.models import (
    BikeCreate,
    BikeUpdate,
    BookmarkletIngestInput,
    ListingCreate,
    ListingUpdate,
    LoginLaunchRequest,
    ManualPriceInput,
    SettingsUpdate,
)
from app.notifier import build_price_alert_message, send_notifications, should_notify_price_change
from app.scheduler import MonitorScheduler
from app.scrapers.base import detect_platform_from_url
from app.scrapers.browser_manager import get_login_session_status, start_interactive_login
from app.scrapers.dispatcher import (
    check_all_listings,
    check_single_listing,
    check_smzdm_deals,
    get_check_progress,
)


def create_app(db: Database | None = None, enable_scheduler: bool = True) -> FastAPI:
    database = db or Database()
    monitor_scheduler = MonitorScheduler(database)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if enable_scheduler:
            monitor_scheduler.start()
        try:
            yield
        finally:
            if enable_scheduler:
                monitor_scheduler.shutdown()

    app = FastAPI(
        title="迪卡侬公路车跨平台比价监控",
        version="0.1.0",
        lifespan=lifespan,
    )

    # 允许在京东/淘宝/迪卡侬页面通过浏览器书签小工具直接向本地看板回传价格
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.state.db = database
    app.state.scheduler = monitor_scheduler

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/dashboard")
    def get_dashboard() -> dict[str, Any]:
        return {
            "summary": database.get_dashboard_summary(),
            "bikes": database.list_bikes_with_listings(),
            "smzdm_deals": database.list_smzdm_deals(limit=30),
            "platforms": PLATFORMS,
            "scheduler": monitor_scheduler.status(),
            "progress": get_check_progress(),
            "login_session": get_login_session_status(),
            "server_origin": f"http://{HOST}:{PORT}",
        }

    @app.get("/api/smzdm")
    def get_smzdm_deals(bike_id: int | None = None, limit: int = 30) -> list[dict[str, Any]]:
        return database.list_smzdm_deals(bike_id=bike_id, limit=min(max(limit, 1), 100))

    @app.post("/api/check/smzdm")
    def trigger_check_smzdm() -> dict[str, Any]:
        return check_smzdm_deals(database)

    # ---------- Bikes ----------
    @app.post("/api/bikes")
    def create_bike(payload: BikeCreate) -> dict[str, Any]:
        return database.create_bike(
            name=payload.name,
            subtitle=payload.subtitle,
            search_keyword=payload.search_keyword,
            target_price=payload.target_price,
        )

    @app.patch("/api/bikes/{bike_id}")
    def update_bike(bike_id: int, payload: BikeUpdate) -> dict[str, Any]:
        data = payload.model_dump(exclude_unset=True)
        updated = database.update_bike(bike_id, data)
        if not updated:
            raise HTTPException(status_code=404, detail="车型不存在")
        return updated

    @app.delete("/api/bikes/{bike_id}")
    def delete_bike(bike_id: int) -> dict[str, Any]:
        if not database.delete_bike(bike_id):
            raise HTTPException(status_code=404, detail="车型不存在")
        return {"deleted": True}

    @app.get("/api/bikes/{bike_id}/history")
    def get_bike_history(bike_id: int) -> dict[str, Any]:
        if not database.get_bike(bike_id):
            raise HTTPException(status_code=404, detail="车型不存在")
        return database.get_bike_price_history(bike_id)

    # ---------- Listings ----------
    @app.post("/api/listings")
    def create_listing(payload: ListingCreate) -> dict[str, Any]:
        if not database.get_bike(payload.bike_id):
            raise HTTPException(status_code=404, detail="关联车型不存在")
        return database.create_listing(
            bike_id=payload.bike_id,
            platform=payload.platform,
            title=payload.title,
            url=payload.url,
            sku_hint=payload.sku_hint,
            enabled=payload.enabled,
        )

    @app.patch("/api/listings/{listing_id}")
    def update_listing(listing_id: int, payload: ListingUpdate) -> dict[str, Any]:
        updated = database.update_listing(listing_id, payload.model_dump(exclude_unset=True))
        if not updated:
            raise HTTPException(status_code=404, detail="监控条目不存在")
        return updated

    @app.delete("/api/listings/{listing_id}")
    def delete_listing(listing_id: int) -> dict[str, Any]:
        if not database.delete_listing(listing_id):
            raise HTTPException(status_code=404, detail="监控条目不存在")
        return {"deleted": True}

    def _notify_manual_if_needed(
        listing: dict[str, Any], obs: dict[str, Any], note: str
    ) -> tuple[bool, list[dict[str, Any]]]:
        bike = database.get_bike(listing["bike_id"])
        if not bike:
            return False, []
        settings = database.get_settings()
        should_send, reason = should_notify_price_change(
            notify_mode=settings.get("notify_mode") or "drop_or_target",
            min_change_yuan=float(settings.get("min_change_yuan") or "1"),
            old_price=obs["old_price"],
            new_price=obs["new_price"],
            target_price=bike.get("target_price"),
        )
        if not should_send:
            return False, []
        updated = obs["listing"]
        title, body = build_price_alert_message(
            bike_name=bike["name"],
            platform_key=updated["platform"],
            listing_title=updated.get("title") or "",
            old_price=obs["old_price"],
            new_price=obs["new_price"],
            target_price=bike.get("target_price"),
            lowest_price=updated.get("lowest_price"),
            stock_status=updated.get("stock_status") or "",
            promo_note=note,
            url=updated.get("url") or "",
            reason=reason,
        )
        res = send_notifications(settings, title, body)
        return any(r.get("ok") for r in res), res

    @app.post("/api/listings/{listing_id}/manual-price")
    def record_manual_price(listing_id: int, payload: ManualPriceInput) -> dict[str, Any]:
        listing = database.get_listing(listing_id)
        if not listing:
            raise HTTPException(status_code=404, detail="监控条目不存在")
        bike = database.get_bike(listing["bike_id"])
        obs = database.record_price_observation(
            listing_id,
            payload.price,
            original_price=payload.original_price,
            stock_status=payload.stock_status,
            promo_note=payload.note,
            source="manual",
            note=payload.note,
            status="ok",
            message=f"手动记录价格（{payload.note or '人工录入'}）",
        )
        notified, notify_results = _notify_manual_if_needed(listing, obs, payload.note)
        database.add_check_log(
            listing_id=listing_id,
            bike_name=bike["name"] if bike else "",
            platform=listing["platform"],
            status="ok",
            price=payload.price,
            message=f"手动录入 ¥{payload.price:.2f}" + (f" · {payload.note}" if payload.note else ""),
            notified=notified,
        )
        return {**obs, "notified": notified, "notify_results": notify_results}

    @app.post("/api/bookmarklet/ingest")
    def bookmarklet_ingest(payload: BookmarkletIngestInput) -> dict[str, Any]:
        """接收浏览器书签小工具一键回传的页面价格（支持自动匹配现有链接或新建到指定车型）。"""
        existing = database.find_listing_by_url(payload.url)
        if existing:
            listing = existing
        else:
            bikes = database.list_bikes_with_listings()
            bike_id = payload.bike_id
            if bike_id is None:
                # 尝试根据商品标题关键词匹配车型
                low_title = (payload.title + " " + payload.url).lower()
                for b in bikes:
                    if b["name"].lower().replace(" ", "") in low_title.replace(" ", ""):
                        bike_id = b["id"]
                        break
            if bike_id is None and bikes:
                bike_id = bikes[0]["id"]
            if bike_id is None:
                raise HTTPException(status_code=400, detail="请先在看板创建车型")
            platform_key = payload.platform or detect_platform_from_url(payload.url)
            listing = database.create_listing(
                bike_id=bike_id,
                platform=platform_key,
                title=payload.title or f"{PLATFORMS.get(platform_key, platform_key)} 商品",
                url=payload.url,
            )

        bike = database.get_bike(listing["bike_id"])
        obs = database.record_price_observation(
            listing["id"],
            payload.price,
            original_price=payload.original_price,
            title=payload.title or None,
            stock_status="有货",
            promo_note=payload.note,
            source="bookmarklet",
            note=payload.note,
            status="ok",
            message=f"书签采集成功（{payload.note}）",
        )
        notified, notify_results = _notify_manual_if_needed(listing, obs, payload.note)
        database.add_check_log(
            listing_id=listing["id"],
            bike_name=bike["name"] if bike else "",
            platform=listing["platform"],
            status="ok",
            price=payload.price,
            message=f"书签采集 ¥{payload.price:.2f} · {payload.note}",
            notified=notified,
        )
        return {
            "ok": True,
            "bike_name": bike["name"] if bike else "",
            "listing_id": listing["id"],
            "price": obs["new_price"],
            "old_price": obs["old_price"],
            "notified": notified,
            "notify_results": notify_results,
        }

    # ---------- Checks & Auth ----------
    @app.post("/api/check/all")
    def trigger_check_all() -> dict[str, Any]:
        prog = get_check_progress()
        if prog.get("running"):
            return {"started": False, "busy": True, "message": "已有检测任务在运行中"}

        def _bg() -> None:
            check_all_listings(database)

        threading.Thread(target=_bg, daemon=True).start()
        return {"started": True, "busy": False, "message": "已启动全平台巡检，请稍候查看实时进度"}

    @app.post("/api/check/listing/{listing_id}")
    def trigger_check_listing(listing_id: int) -> dict[str, Any]:
        if not database.get_listing(listing_id):
            raise HTTPException(status_code=404, detail="监控条目不存在")
        return check_single_listing(database, listing_id)

    @app.get("/api/check/progress")
    def check_progress() -> dict[str, Any]:
        return {
            "progress": get_check_progress(),
            "login_session": get_login_session_status(),
            "scheduler": monitor_scheduler.status(),
        }

    @app.post("/api/auth/login")
    def launch_login(payload: LoginLaunchRequest) -> dict[str, Any]:
        return start_interactive_login(payload.platform)

    # ---------- Settings, Logs & Test Notification ----------
    @app.get("/api/settings")
    def get_settings() -> dict[str, Any]:
        return {
            "settings": database.get_settings(),
            "scheduler": monitor_scheduler.status(),
        }

    @app.put("/api/settings")
    def update_settings(payload: SettingsUpdate) -> dict[str, Any]:
        settings = database.update_settings(payload.model_dump(exclude_unset=True))
        sched = monitor_scheduler.apply_settings()
        return {"settings": settings, "scheduler": sched}

    @app.post("/api/notifications/test")
    def test_notification() -> dict[str, Any]:
        settings = database.get_settings()
        results = send_notifications(
            settings,
            "🚲 迪卡侬比价监控 · 微信推送测试成功",
            "- **状态**：推送通道连接正常\n- **关注车型**：RC120 / NCR AF / EDR AF CUES / EDR AF Claris\n- 当监测到降价或达到你设定的目标价时，将第一时间发消息提醒你。",
        )
        if not results:
            return {
                "ok": False,
                "results": [],
                "message": "未配置任何推送通道（请至少填写 PushPlus Token、Server酱 Key、企业微信 Webhook 或开启 macOS 通知）。",
            }
        return {
            "ok": any(r.get("ok") for r in results),
            "results": results,
            "message": "测试消息已发送，请查看微信或系统通知。",
        }

    @app.get("/api/logs")
    def get_logs(limit: int = 40) -> list[dict[str, Any]]:
        return database.get_recent_logs(limit=min(max(limit, 1), 200))

    return app


app = create_app()

if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host=HOST, port=PORT, reload=False)
