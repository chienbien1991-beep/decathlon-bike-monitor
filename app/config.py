from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("BIKE_MONITOR_DATA_DIR", str(BASE_DIR / "data")))
DB_PATH = Path(os.environ.get("BIKE_MONITOR_DB_PATH", str(DATA_DIR / "bike_prices.db")))
BROWSER_PROFILE_DIR = DATA_DIR / "browser_profile"
STATIC_DIR = Path(__file__).resolve().parent / "static"

HOST = os.environ.get("BIKE_MONITOR_HOST", "127.0.0.1")
PORT = int(os.environ.get("BIKE_MONITOR_PORT", "8000"))

PLATFORMS = {
    "decathlon": "迪卡侬官方(官网/小程序)",
    "jd": "京东",
    "taobao": "淘宝/天猫",
    "miniprogram": "微信小程序(手动/券后)",
}

DEFAULT_SETTINGS: dict[str, str] = {
    "check_interval_minutes": "120",
    "scheduler_enabled": "true",
    "notify_mode": "drop_or_target",  # drop_or_target | any_change | target_only | drop_only
    "notify_on_auth_needed": "true",
    "min_change_yuan": "1",
    "pushplus_token": "",
    "serverchan_key": "",
    "wecom_webhook": "",
    "bark_url": "",
    "smzdm_enabled": "true",
    "macos_notify_enabled": "true",
    "headless_browser": "true",
}

DEFAULT_BIKES = [
    {
        "name": "RC120",
        "subtitle": "Triban RC 120 铝合金弯把公路车 · 银灰色",
        "search_keyword": "迪卡侬 RC120 公路车",
        "target_price": 2099.0,
        "sort_order": 1,
        "listings": [
            {
                "platform": "decathlon",
                "title": "RC 120 铝合金弯把公路车-银灰色",
                "url": "https://www.decathlon.com.cn/product-detail?dsm_code=313167&model_code=8651416&category_id=644b569e40d0d90001d5da09&product_name=RC%20120%E9%93%9D%E5%90%88%E9%87%91%E5%BC%AF%E6%8A%8A%E5%85%AC%E8%B7%AF%E8%BD%A6-%E9%93%B6%E7%81%B0%E8%89%B2",
                "sku_hint": "dsm:313167 / model:8651416",
            }
        ],
    },
    {
        "name": "NCR AF",
        "subtitle": "Van Rysel NCR AF 公路自行车 · 星耀白",
        "search_keyword": "迪卡侬 NCR AF 公路车",
        "target_price": 2999.0,
        "sort_order": 2,
        "listings": [
            {
                "platform": "decathlon",
                "title": "NCR AF 公路自行车—星耀白",
                "url": "https://www.decathlon.com.cn/product-detail?dsm_code=376173&model_code=8977015&category_id=644b569e40d0d90001d5da09&product_name=NCR%20AF%20%E5%85%AC%E8%B7%AF%E8%87%AA%E8%A1%8C%E8%BD%A6%E2%80%94%E6%98%9F%E8%80%80%E7%99%BD",
                "sku_hint": "dsm:376173 / model:8977015",
            }
        ],
    },
    {
        "name": "EDR AF CUES",
        "subtitle": "Van Rysel EDR AF CUES 耐力公路车 · 绿松石色",
        "search_keyword": "迪卡侬 EDR AF CUES 公路车",
        "target_price": 4299.0,
        "sort_order": 3,
        "listings": [
            {
                "platform": "decathlon",
                "title": "EDR AF CUES 公路车-绿松石色",
                "url": "https://www.decathlon.com.cn/product-detail?dsm_code=361330&model_code=8928905&category_id=644b569e40d0d90001d5da09&product_name=EDR%20AF%20CUES%E5%85%AC%E8%B7%AF%E8%BD%A6-%E7%BB%BF%E6%9D%BE%E7%9F%B3%E8%89%B2",
                "sku_hint": "dsm:361330 / model:8928905",
            }
        ],
    },
    {
        "name": "EDR AF Claris",
        "subtitle": "Van Rysel EDR AF Claris 铝合金耐力公路车（禧玛诺 Claris 碟刹碳前叉）",
        "search_keyword": "迪卡侬 EDR AF Claris 公路车",
        "target_price": 3299.0,
        "sort_order": 4,
        "listings": [
            {
                "platform": "jd",
                "title": "迪卡侬禧玛诺Claris公路车自行车骑行竞速碟刹碳前叉-4871214",
                "url": "https://item.jd.com/100206489143.html",
                "sku_hint": "JD SKU:100206489143 / 4871214",
            }
        ],
    },
]
