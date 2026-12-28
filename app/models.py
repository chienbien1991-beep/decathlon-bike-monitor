from __future__ import annotations

from typing import Optional
from pydantic import BaseModel, Field


class BikeCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    subtitle: str = ""
    search_keyword: str = ""
    target_price: Optional[float] = Field(default=None, ge=0)


class BikeUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=100)
    subtitle: Optional[str] = None
    search_keyword: Optional[str] = None
    target_price: Optional[float] = Field(default=None, ge=0)


class ListingCreate(BaseModel):
    bike_id: int
    platform: str = Field(..., pattern="^(decathlon|jd|taobao|miniprogram)$")
    title: str = ""
    url: str = ""
    sku_hint: str = ""
    enabled: bool = True


class ListingUpdate(BaseModel):
    platform: Optional[str] = Field(default=None, pattern="^(decathlon|jd|taobao|miniprogram)$")
    title: Optional[str] = None
    url: Optional[str] = None
    sku_hint: Optional[str] = None
    enabled: Optional[bool] = None


class ManualPriceInput(BaseModel):
    price: float = Field(..., gt=0)
    original_price: Optional[float] = Field(default=None, ge=0)
    note: str = ""
    stock_status: str = "有货"


class BookmarkletIngestInput(BaseModel):
    url: str
    title: str = ""
    price: float = Field(..., gt=0)
    original_price: Optional[float] = Field(default=None, ge=0)
    bike_id: Optional[int] = None
    platform: Optional[str] = None
    note: str = "浏览器书签一键采集"


class SettingsUpdate(BaseModel):
    check_interval_minutes: Optional[int] = Field(default=None, ge=5, le=1440)
    scheduler_enabled: Optional[bool] = None
    notify_mode: Optional[str] = Field(
        default=None, pattern="^(drop_or_target|any_change|target_only|drop_only)$"
    )
    notify_on_auth_needed: Optional[bool] = None
    min_change_yuan: Optional[float] = Field(default=None, ge=0)
    pushplus_token: Optional[str] = None
    serverchan_key: Optional[str] = None
    wecom_webhook: Optional[str] = None
    bark_url: Optional[str] = None
    smzdm_enabled: Optional[bool] = None
    macos_notify_enabled: Optional[bool] = None
    headless_browser: Optional[bool] = None


class LoginLaunchRequest(BaseModel):
    platform: str = Field(..., pattern="^(jd|taobao|decathlon)$")
