from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Optional

from app.config import DB_PATH, DEFAULT_BIKES, DEFAULT_SETTINGS


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Database:
    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._seed_defaults()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS bikes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    subtitle TEXT NOT NULL DEFAULT '',
                    search_keyword TEXT NOT NULL DEFAULT '',
                    target_price REAL,
                    sort_order INTEGER NOT NULL DEFAULT 100,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS listings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    bike_id INTEGER NOT NULL,
                    platform TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    url TEXT NOT NULL DEFAULT '',
                    sku_hint TEXT NOT NULL DEFAULT '',
                    image_url TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    current_price REAL,
                    original_price REAL,
                    previous_price REAL,
                    lowest_price REAL,
                    highest_price REAL,
                    stock_status TEXT NOT NULL DEFAULT '',
                    size_stocks_json TEXT NOT NULL DEFAULT '[]',
                    promo_note TEXT NOT NULL DEFAULT '',
                    last_status TEXT NOT NULL DEFAULT 'pending',
                    last_message TEXT NOT NULL DEFAULT '',
                    last_checked_at TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (bike_id) REFERENCES bikes(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS price_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    listing_id INTEGER NOT NULL,
                    price REAL NOT NULL,
                    original_price REAL,
                    stock_status TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'auto',
                    note TEXT NOT NULL DEFAULT '',
                    recorded_at TEXT NOT NULL,
                    FOREIGN KEY (listing_id) REFERENCES listings(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_price_history_listing_time
                    ON price_history(listing_id, recorded_at);

                CREATE TABLE IF NOT EXISTS check_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    listing_id INTEGER,
                    bike_name TEXT NOT NULL DEFAULT '',
                    platform TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    price REAL,
                    message TEXT NOT NULL DEFAULT '',
                    notified INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS smzdm_deals (
                    article_id TEXT PRIMARY KEY,
                    bike_id INTEGER,
                    bike_name TEXT NOT NULL,
                    title TEXT NOT NULL,
                    price REAL NOT NULL,
                    price_text TEXT NOT NULL DEFAULT '',
                    mall TEXT NOT NULL DEFAULT '',
                    url TEXT NOT NULL,
                    image_url TEXT NOT NULL DEFAULT '',
                    published_at TEXT NOT NULL DEFAULT '',
                    publish_ts INTEGER NOT NULL DEFAULT 0,
                    notified INTEGER NOT NULL DEFAULT 0,
                    first_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_smzdm_deals_publish
                    ON smzdm_deals(publish_ts DESC);
                """
            )

    def _seed_defaults(self) -> None:
        ts = now_iso()
        with self.connect() as conn:
            for key, value in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (key, value),
                )

            bike_count = conn.execute("SELECT COUNT(*) FROM bikes").fetchone()[0]
            if bike_count == 0:
                for bike in DEFAULT_BIKES:
                    cur = conn.execute(
                        """
                        INSERT INTO bikes (name, subtitle, search_keyword, target_price, sort_order, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            bike["name"],
                            bike["subtitle"],
                            bike["search_keyword"],
                            bike["target_price"],
                            bike["sort_order"],
                            ts,
                            ts,
                        ),
                    )
                    bike_id = cur.lastrowid
                    for listing in bike.get("listings", []):
                        conn.execute(
                            """
                            INSERT INTO listings (
                                bike_id, platform, title, url, sku_hint, enabled,
                                last_status, last_message, created_at, updated_at
                            )
                            VALUES (?, ?, ?, ?, ?, 1, 'pending', '尚未检测', ?, ?)
                            """,
                            (
                                bike_id,
                                listing["platform"],
                                listing["title"],
                                listing["url"],
                                listing.get("sku_hint", ""),
                                ts,
                                ts,
                            ),
                        )

    # ---------- Settings ----------
    def get_settings(self) -> dict[str, str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
            data = dict(DEFAULT_SETTINGS)
            for row in rows:
                data[row["key"]] = row["value"]
            return data

    def update_settings(self, updates: dict[str, Any]) -> dict[str, str]:
        with self.connect() as conn:
            for key, value in updates.items():
                if value is None:
                    continue
                if isinstance(value, bool):
                    str_val = "true" if value else "false"
                else:
                    str_val = str(value).strip()
                conn.execute(
                    "INSERT INTO settings(key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, str_val),
                )
        return self.get_settings()

    # ---------- Bikes ----------
    def list_bikes_with_listings(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            bikes = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM bikes ORDER BY sort_order ASC, id ASC"
                ).fetchall()
            ]
            listings = [
                self._deserialize_listing(dict(r))
                for r in conn.execute(
                    "SELECT * FROM listings ORDER BY id ASC"
                ).fetchall()
            ]
        by_bike: dict[int, list[dict[str, Any]]] = {}
        for item in listings:
            by_bike.setdefault(item["bike_id"], []).append(item)

        for bike in bikes:
            bike_listings = by_bike.get(bike["id"], [])
            bike["listings"] = bike_listings
            priced = [
                x for x in bike_listings if x.get("current_price") is not None
            ]
            if priced:
                best = min(priced, key=lambda x: x["current_price"])
                bike["best_price"] = best["current_price"]
                bike["best_platform"] = best["platform"]
                bike["best_listing_id"] = best["id"]
                all_lows = [
                    x["lowest_price"]
                    for x in bike_listings
                    if x.get("lowest_price") is not None
                ]
                bike["historical_lowest"] = min(all_lows) if all_lows else best["current_price"]
                bike["reached_target"] = (
                    bike["target_price"] is not None
                    and best["current_price"] <= bike["target_price"]
                )
            else:
                bike["best_price"] = None
                bike["best_platform"] = None
                bike["best_listing_id"] = None
                bike["historical_lowest"] = None
                bike["reached_target"] = False
            bike["image_url"] = next(
                (x["image_url"] for x in bike_listings if x.get("image_url")),
                "",
            )
        return bikes

    def get_bike(self, bike_id: int) -> Optional[dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM bikes WHERE id = ?", (bike_id,)).fetchone()
            return dict(row) if row else None

    def create_bike(
        self,
        name: str,
        subtitle: str = "",
        search_keyword: str = "",
        target_price: Optional[float] = None,
    ) -> dict[str, Any]:
        ts = now_iso()
        keyword = search_keyword.strip() or f"迪卡侬 {name.strip()} 公路车"
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO bikes (name, subtitle, search_keyword, target_price, sort_order, created_at, updated_at)
                VALUES (?, ?, ?, ?, 100, ?, ?)
                """,
                (name.strip(), subtitle.strip(), keyword, target_price, ts, ts),
            )
            row = conn.execute("SELECT * FROM bikes WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def update_bike(self, bike_id: int, fields: dict[str, Any]) -> Optional[dict[str, Any]]:
        allowed = {"name", "subtitle", "search_keyword", "target_price"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_bike(bike_id)
        updates["updated_at"] = now_iso()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        values = list(updates.values()) + [bike_id]
        with self.connect() as conn:
            conn.execute(f"UPDATE bikes SET {set_clause} WHERE id = ?", values)
            row = conn.execute("SELECT * FROM bikes WHERE id = ?", (bike_id,)).fetchone()
            return dict(row) if row else None

    def delete_bike(self, bike_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM bikes WHERE id = ?", (bike_id,))
            return cur.rowcount > 0

    # ---------- Listings ----------
    def _deserialize_listing(self, row: dict[str, Any]) -> dict[str, Any]:
        row["enabled"] = bool(row.get("enabled", 1))
        try:
            row["size_stocks"] = json.loads(row.get("size_stocks_json") or "[]")
        except Exception:
            row["size_stocks"] = []
        curr = row.get("current_price")
        prev = row.get("previous_price")
        if curr is not None and prev is not None:
            row["price_diff"] = round(curr - prev, 2)
        else:
            row["price_diff"] = None
        return row

    def get_listing(self, listing_id: int) -> Optional[dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
            return self._deserialize_listing(dict(row)) if row else None

    def list_enabled_listings(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM listings WHERE enabled = 1 ORDER BY id ASC"
            ).fetchall()
            return [self._deserialize_listing(dict(r)) for r in rows]

    def find_listing_by_url(self, url: str) -> Optional[dict[str, Any]]:
        clean = url.strip()
        if not clean:
            return None
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM listings WHERE url = ? ORDER BY id ASC LIMIT 1",
                (clean,),
            ).fetchone()
            if row:
                return self._deserialize_listing(dict(row))
            # Match by base path + main ID for jd / taobao / decathlon
            rows = conn.execute("SELECT * FROM listings WHERE url != ''").fetchall()
            for r in rows:
                existing = r["url"]
                if clean.split("?")[0] == existing.split("?")[0] and (
                    "jd.com" in clean or "taobao.com" in clean or "tmall.com" in clean
                ):
                    if "item.jd.com" in clean:
                        return self._deserialize_listing(dict(r))
                    # For taobao/tmall check id=
                    import re

                    m1 = re.search(r"[?&]id=(\d+)", clean)
                    m2 = re.search(r"[?&]id=(\d+)", existing)
                    if m1 and m2 and m1.group(1) == m2.group(1):
                        return self._deserialize_listing(dict(r))
        return None

    def create_listing(
        self,
        bike_id: int,
        platform: str,
        title: str = "",
        url: str = "",
        sku_hint: str = "",
        enabled: bool = True,
    ) -> dict[str, Any]:
        ts = now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO listings (
                    bike_id, platform, title, url, sku_hint, enabled,
                    last_status, last_message, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, 'pending', '尚未检测', ?, ?)
                """,
                (
                    bike_id,
                    platform,
                    title.strip(),
                    url.strip(),
                    sku_hint.strip(),
                    1 if enabled else 0,
                    ts,
                    ts,
                ),
            )
            row = conn.execute("SELECT * FROM listings WHERE id = ?", (cur.lastrowid,)).fetchone()
            return self._deserialize_listing(dict(row))

    def update_listing(self, listing_id: int, fields: dict[str, Any]) -> Optional[dict[str, Any]]:
        allowed = {"platform", "title", "url", "sku_hint", "enabled"}
        updates: dict[str, Any] = {}
        for k, v in fields.items():
            if k in allowed and v is not None:
                updates[k] = (1 if v else 0) if k == "enabled" else (v.strip() if isinstance(v, str) else v)
        if not updates:
            return self.get_listing(listing_id)
        updates["updated_at"] = now_iso()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        with self.connect() as conn:
            conn.execute(f"UPDATE listings SET {set_clause} WHERE id = ?", list(updates.values()) + [listing_id])
            row = conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
            return self._deserialize_listing(dict(row)) if row else None

    def delete_listing(self, listing_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM listings WHERE id = ?", (listing_id,))
            return cur.rowcount > 0

    def record_price_observation(
        self,
        listing_id: int,
        price: float,
        *,
        original_price: Optional[float] = None,
        title: Optional[str] = None,
        image_url: Optional[str] = None,
        stock_status: str = "",
        size_stocks: Optional[list[dict[str, Any]]] = None,
        promo_note: str = "",
        source: str = "auto",
        note: str = "",
        status: str = "ok",
        message: str = "检测成功",
    ) -> dict[str, Any]:
        ts = now_iso()
        price = round(float(price), 2)
        orig = round(float(original_price), 2) if original_price is not None else None

        with self.connect() as conn:
            row = conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
            if not row:
                raise ValueError(f"Listing {listing_id} not found")
            prev_current = row["current_price"]
            prev_stock = (row["stock_status"] or "").strip()
            new_stock = (stock_status or "").strip() or prev_stock
            previous_price = prev_current if (prev_current is not None and prev_current != price) else row["previous_price"]
            lowest = min(row["lowest_price"], price) if row["lowest_price"] is not None else price
            highest = max(row["highest_price"], price) if row["highest_price"] is not None else price

            new_title = title.strip() if (title and title.strip()) else row["title"]
            new_image = image_url.strip() if (image_url and image_url.strip()) else row["image_url"]
            new_sizes_json = (
                json.dumps(size_stocks, ensure_ascii=False)
                if size_stocks is not None
                else row["size_stocks_json"]
            )

            conn.execute(
                """
                UPDATE listings
                SET title = ?,
                    image_url = ?,
                    current_price = ?,
                    original_price = COALESCE(?, original_price),
                    previous_price = ?,
                    lowest_price = ?,
                    highest_price = ?,
                    stock_status = ?,
                    size_stocks_json = ?,
                    promo_note = ?,
                    last_status = ?,
                    last_message = ?,
                    last_checked_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    new_title,
                    new_image,
                    price,
                    orig,
                    previous_price,
                    lowest,
                    highest,
                    stock_status or row["stock_status"],
                    new_sizes_json,
                    promo_note if promo_note is not None else row["promo_note"],
                    status,
                    message,
                    ts,
                    ts,
                    listing_id,
                ),
            )

            conn.execute(
                """
                INSERT INTO price_history (listing_id, price, original_price, stock_status, source, note, recorded_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (listing_id, price, orig, stock_status, source, note or promo_note, ts),
            )

            updated = conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
            return {
                "listing": self._deserialize_listing(dict(updated)),
                "old_price": prev_current,
                "new_price": price,
                "changed": prev_current is not None and abs(price - prev_current) >= 0.01,
                "diff": round(price - prev_current, 2) if prev_current is not None else 0.0,
                "old_stock": prev_stock,
                "new_stock": new_stock,
                "stock_changed": bool(prev_stock and new_stock and prev_stock != new_stock),
            }

    def record_check_failure(
        self, listing_id: int, status: str, message: str
    ) -> Optional[dict[str, Any]]:
        ts = now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE listings
                SET last_status = ?, last_message = ?, last_checked_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, message, ts, ts, listing_id),
            )
            row = conn.execute("SELECT * FROM listings WHERE id = ?", (listing_id,)).fetchone()
            return self._deserialize_listing(dict(row)) if row else None

    # ---------- History & Logs ----------
    def get_bike_price_history(self, bike_id: int, limit_per_listing: int = 120) -> dict[str, Any]:
        with self.connect() as conn:
            listings = [
                self._deserialize_listing(dict(r))
                for r in conn.execute(
                    "SELECT * FROM listings WHERE bike_id = ? ORDER BY id ASC",
                    (bike_id,),
                ).fetchall()
            ]
            series = []
            for item in listings:
                pts = [
                    dict(p)
                    for p in conn.execute(
                        """
                        SELECT price, original_price, stock_status, source, note, recorded_at
                        FROM price_history
                        WHERE listing_id = ?
                        ORDER BY recorded_at DESC
                        LIMIT ?
                        """,
                        (item["id"], limit_per_listing),
                    ).fetchall()
                ]
                pts.reverse()
                series.append(
                    {
                        "listing_id": item["id"],
                        "platform": item["platform"],
                        "title": item["title"] or item["platform"],
                        "points": pts,
                    }
                )
        return {"bike_id": bike_id, "series": series}

    def add_check_log(
        self,
        *,
        listing_id: Optional[int],
        bike_name: str,
        platform: str,
        status: str,
        price: Optional[float],
        message: str,
        notified: bool = False,
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO check_logs (listing_id, bike_name, platform, status, price, message, notified, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    listing_id,
                    bike_name,
                    platform,
                    status,
                    price,
                    message,
                    1 if notified else 0,
                    now_iso(),
                ),
            )

    def get_recent_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM check_logs ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            result = []
            for r in rows:
                d = dict(r)
                d["notified"] = bool(d["notified"])
                result.append(d)
            return result

    # ---------- SMZDM Deals ----------
    def upsert_smzdm_deals(self, deals: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """写入 SMZDM 好价并返回本次新发现的条目列表（用于推送去重）。"""
        ts = now_iso()
        new_deals: list[dict[str, Any]] = []
        with self.connect() as conn:
            for d in deals:
                aid = str(d["article_id"])
                exists = conn.execute(
                    "SELECT article_id FROM smzdm_deals WHERE article_id = ?",
                    (aid,),
                ).fetchone()
                if exists:
                    conn.execute(
                        """
                        UPDATE smzdm_deals
                        SET bike_id = ?, bike_name = ?, title = ?, price = ?, price_text = ?,
                            mall = ?, url = ?, image_url = ?, published_at = ?, publish_ts = ?,
                            updated_at = ?
                        WHERE article_id = ?
                        """,
                        (
                            d.get("bike_id"),
                            d["bike_name"],
                            d["title"],
                            float(d["price"]),
                            d.get("price_text", ""),
                            d.get("mall", ""),
                            d["url"],
                            d.get("image_url", ""),
                            d.get("published_at", ""),
                            int(d.get("publish_ts") or 0),
                            ts,
                            aid,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        INSERT INTO smzdm_deals (
                            article_id, bike_id, bike_name, title, price, price_text, mall,
                            url, image_url, published_at, publish_ts, notified, first_seen_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                        """,
                        (
                            aid,
                            d.get("bike_id"),
                            d["bike_name"],
                            d["title"],
                            float(d["price"]),
                            d.get("price_text", ""),
                            d.get("mall", ""),
                            d["url"],
                            d.get("image_url", ""),
                            d.get("published_at", ""),
                            int(d.get("publish_ts") or 0),
                            ts,
                            ts,
                        ),
                    )
                    new_deals.append(d)
        return new_deals

    def mark_smzdm_notified(self, article_id: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE smzdm_deals SET notified = 1, updated_at = ? WHERE article_id = ?",
                (now_iso(), str(article_id)),
            )

    def list_smzdm_deals(self, bike_id: Optional[int] = None, limit: int = 30) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if bike_id is not None:
                rows = conn.execute(
                    "SELECT * FROM smzdm_deals WHERE bike_id = ? ORDER BY publish_ts DESC, first_seen_at DESC LIMIT ?",
                    (bike_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM smzdm_deals ORDER BY publish_ts DESC, first_seen_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            out = []
            for r in rows:
                item = dict(r)
                item["notified"] = bool(item["notified"])
                out.append(item)
            return out

    def get_dashboard_summary(self) -> dict[str, Any]:
        bikes = self.list_bikes_with_listings()
        total_listings = sum(len(b["listings"]) for b in bikes)
        active_listings = sum(1 for b in bikes for l in b["listings"] if l["enabled"])
        price_drops = sum(
            1
            for b in bikes
            for l in b["listings"]
            if l.get("price_diff") is not None and l["price_diff"] < 0
        )
        reached_targets = sum(1 for b in bikes if b.get("reached_target"))
        auth_needed = sum(
            1
            for b in bikes
            for l in b["listings"]
            if l.get("last_status") in ("login_required", "captcha_required")
        )
        last_checked = None
        for b in bikes:
            for l in b["listings"]:
                t = l.get("last_checked_at")
                if t and (last_checked is None or t > last_checked):
                    last_checked = t
        return {
            "bike_count": len(bikes),
            "total_listings": total_listings,
            "active_listings": active_listings,
            "price_drops": price_drops,
            "reached_targets": reached_targets,
            "auth_needed": auth_needed,
            "last_checked_at": last_checked,
        }
