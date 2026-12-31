from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.db import Database
from app.main import create_app
from app.notifier import build_price_alert_message, build_smzdm_alert_message, should_notify_price_change
from app.scrapers.base import detect_platform_from_url, parse_price_value
from app.scrapers.smzdm import is_deal_relevant_to_bike


def test_parse_price_and_platform_detection():
    assert parse_price_value("¥2,999.00") == 2999.0
    assert parse_price_value("￥ 3599") == 3599.0
    assert parse_price_value(5499) == 5499.0
    assert parse_price_value("无价格") is None

    assert detect_platform_from_url("https://www.decathlon.com.cn/product-detail?dsm_code=313167") == "decathlon"
    assert detect_platform_from_url("https://item.jd.com/1000123456.html") == "jd"
    assert detect_platform_from_url("https://detail.tmall.com/item.htm?id=123456") == "taobao"
    assert detect_platform_from_url("https://item.taobao.com/item.htm?id=999") == "taobao"


def test_notify_rules():
    # 降价超过阈值
    ok, reason = should_notify_price_change(
        notify_mode="drop_or_target",
        min_change_yuan=10,
        old_price=2999.0,
        new_price=2799.0,
        target_price=2500.0,
    )
    assert ok and "降价" in reason

    # 涨价在 drop_or_target 下不触发
    ok, _ = should_notify_price_change(
        notify_mode="drop_or_target",
        min_change_yuan=10,
        old_price=2799.0,
        new_price=2999.0,
        target_price=2500.0,
    )
    assert not ok

    # any_change 涨价也触发
    ok, reason = should_notify_price_change(
        notify_mode="any_change",
        min_change_yuan=10,
        old_price=2799.0,
        new_price=2999.0,
        target_price=2500.0,
    )
    assert ok and "涨价" in reason

    # 首次达到目标价触发
    ok, reason = should_notify_price_change(
        notify_mode="target_only",
        min_change_yuan=10,
        old_price=None,
        new_price=2499.0,
        target_price=2499.0,
    )
    assert ok and "目标价" in reason

    title, body = build_price_alert_message(
        bike_name="RC120",
        platform_key="decathlon",
        listing_title="RC 120 银灰色",
        old_price=2999.0,
        new_price=2499.0,
        target_price=2500.0,
        lowest_price=2499.0,
        stock_status="有货 (S/M/L)",
        promo_note="大促直降",
        url="https://www.decathlon.com.cn/product-detail?dsm_code=313167",
        reason="降价 ¥500.00",
    )
    assert "RC120" in title
    assert "2499.00" in body


def test_api_end_to_end(tmp_path: Path):
    db = Database(db_path=tmp_path / "test.db")
    app = create_app(db=db, enable_scheduler=False)
    client = TestClient(app)

    # 默认应初始化 4 款用户关注车型
    resp = client.get("/api/dashboard")
    assert resp.status_code == 200
    data = resp.json()
    names = [b["name"] for b in data["bikes"]]
    assert names == ["RC120", "NCR AF", "EDR AF CUES", "EDR AF Claris"]
    assert data["summary"]["bike_count"] == 4
    assert data["summary"]["total_listings"] == 4  # 3 个官网预设 + 1 个 EDR AF Claris 京东预设

    # 给 RC120 手动记一笔价格，再通过书签采集京东价格，验证比价和历史曲线
    rc120 = data["bikes"][0]
    rc120_dcn_id = rc120["listings"][0]["id"]

    r1 = client.post(
        f"/api/listings/{rc120_dcn_id}/manual-price",
        json={"price": 2999, "note": "官网原价", "stock_status": "有货"},
    )
    assert r1.status_code == 200
    assert r1.json()["new_price"] == 2999.0

    r2 = client.post(
        "/api/bookmarklet/ingest",
        json={
            "url": "https://item.jd.com/1000888888.html",
            "title": "迪卡侬 RC120 弯把公路车 银灰",
            "price": 2599.0,
            "note": "京东满减券后",
        },
    )
    assert r2.status_code == 200
    assert r2.json()["bike_name"] == "RC120"

    # 验证跨平台最低价自动选出京东 ¥2599
    dash2 = client.get("/api/dashboard").json()
    rc120_after = dash2["bikes"][0]
    assert rc120_after["best_price"] == 2599.0
    assert rc120_after["best_platform"] == "jd"

    # 验证历史曲线接口
    hist = client.get(f"/api/bikes/{rc120['id']}/history").json()
    assert len(hist["series"]) == 2
    assert sum(len(s["points"]) for s in hist["series"]) == 2

    # 验证首页静态文件可访问
    home = client.get("/")
    assert home.status_code == 200
    assert "迪卡侬公路车跨平台比价监控" in home.text

    # 验证设置读写（含 bark_url 与 smzdm_enabled）
    upd = client.put(
        "/api/settings",
        json={
            "check_interval_minutes": 60,
            "notify_mode": "any_change",
            "bark_url": "https://api.day.app/demo/",
            "smzdm_enabled": True,
            "macos_notify_enabled": False,
        },
    )
    assert upd.status_code == 200
    assert upd.json()["settings"]["check_interval_minutes"] == "60"
    assert upd.json()["settings"]["bark_url"] == "https://api.day.app/demo/"


def test_smzdm_matching_and_dedup(tmp_path: Path):
    # 整车应匹配，配件或低价应排除
    assert is_deal_relevant_to_bike("RC120", "迪卡侬 RC120 DISC 公路自行车 8576492", 2379.35)
    assert is_deal_relevant_to_bike("EDR AF CUES", "禧玛诺变速套件：迪卡侬 EDR AF CUES 公路车", 4699.0)
    assert is_deal_relevant_to_bike("EDR AF Claris", "迪卡侬禧玛诺Claris公路车 4871214", 3299.0)
    assert not is_deal_relevant_to_bike("RC120", "迪卡侬 RC120 适用水壶架", 39.9)
    assert not is_deal_relevant_to_bike("RC120", "迪卡侬 RC120 专用碳纤维坐垫", 999.0)

    db = Database(db_path=tmp_path / "smzdm.db")
    deal = {
        "article_id": "186101816",
        "bike_id": 1,
        "bike_name": "RC120",
        "title": "迪卡侬 RC120 DISC 公路自行车",
        "price": 2379.35,
        "price_text": "2379.35元（需用券）",
        "mall": "京东",
        "url": "https://www.smzdm.com/p/186101816/",
        "image_url": "",
        "published_at": "2026-11-13 10:00",
        "publish_ts": 1794581596,
    }
    first = db.upsert_smzdm_deals([deal])
    second = db.upsert_smzdm_deals([deal])
    assert len(first) == 1
    assert len(second) == 0  # 去重成功
    assert len(db.list_smzdm_deals()) == 1

    title, body = build_smzdm_alert_message(
        bike_name="RC120",
        title_text=deal["title"],
        price=deal["price"],
        price_text=deal["price_text"],
        mall="京东",
        published_at=deal["published_at"],
        url=deal["url"],
        target_price=2499.0,
    )
    assert "目标价" in title and "京东" in body


def test_smzdm_timeout_does_not_crash():
    from app.scrapers.smzdm import scrape_smzdm_deals_for_bikes

    class _FailPage:
        def goto(self, *args, **kwargs):
            raise TimeoutError("Page.goto: Timeout 45000ms exceeded")

        def wait_for_timeout(self, ms):
            pass

        def close(self):
            pass

    class _FakeCtx:
        def new_page(self):
            return _FailPage()

    deals = scrape_smzdm_deals_for_bikes([{"id": 1, "name": "RC120"}], _FakeCtx())
    assert deals == []


def test_stock_change_and_jd_cookie_parser():
    from app.notifier import build_stock_alert_message, should_notify_stock_change
    from cloud_monitor import parse_jd_cookie_string

    ok, reason = should_notify_stock_change("仅剩1件", "无货")
    assert ok and "仅剩1件" in reason and "无货" in reason

    ok2, _ = should_notify_stock_change("仅剩1件", "仅剩1件")
    assert not ok2

    ok3, _ = should_notify_stock_change("", "仅剩1件")
    assert not ok3

    title, body = build_stock_alert_message(
        bike_name="EDR AF Claris",
        platform_key="jd",
        listing_title="迪卡侬禧玛诺Claris公路车-4871214",
        old_stock="仅剩1件",
        new_stock="无货",
        current_price=3499.9,
        old_price=3499.9,
        url="https://item.jd.com/100206489143.html",
    )
    assert "EDR AF Claris" in title and "无货" in title
    assert "3499.90" in body

    cookies = parse_jd_cookie_string("pt_key=abc123; pt_pin=jd_user; invalid_chunk")
    assert len(cookies) == 2
    assert cookies[0]["name"] == "pt_key" and cookies[0]["domain"] == ".jd.com"

    # 测试带 Cookie: 前缀、多行、中文值与非法键名的清洗
    messy = "Cookie: thor=ABC123\npin=测试用户; bad key=1; unick=中文昵称;"
    cleaned = parse_jd_cookie_string(messy)
    names = [c["name"] for c in cleaned]
    assert "thor" in names and "pin" in names and "bad key" not in names
    pin_val = next(c["value"] for c in cleaned if c["name"] == "pin")
    assert pin_val.isascii()
