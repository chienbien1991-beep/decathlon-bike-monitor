from __future__ import annotations

import re
from typing import Any

from app.scrapers.base import ScrapeResult, parse_price_value


def scrape_jd(url: str, context: Any) -> ScrapeResult:
    """使用本机持久化登录会话访问京东商品页。遇登录墙或验证码立即暂停并提示用户手动处理。"""
    if not url or ("jd.com" not in url.lower() and "3.cn" not in url.lower()):
        return ScrapeResult(status="error", message="无效的京东商品链接")

    page = context.new_page()
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(2500)

        current_url = page.url.lower()
        body_text = page.evaluate("() => document.body ? document.body.innerText.slice(0, 3000) : ''")

        if "passport.jd.com" in current_url or "plogin.m.jd.com" in current_url or "扫码登录" in body_text[:400]:
            return ScrapeResult(
                status="login_required",
                message="京东需要登录才能查看价格，请点击看板顶部「京东/淘宝登录助手」扫码登录一次。",
            )

        if any(
            k in current_url or k in body_text[:800]
            for k in ("cfe.m.jd.com", "verify", "captcha", "安全验证", "向右滑动", "点击验证")
        ):
            return ScrapeResult(
                status="captcha_required",
                message="京东触发了人机安全验证，已暂停自动抓取，请在登录助手窗口中手动完成验证或改用书签一键同步。",
            )

        dom = page.evaluate(
            """() => {
                const pickText = (selectors) => {
                    for (const sel of selectors) {
                        const el = document.querySelector(sel);
                        if (el && el.innerText && el.innerText.trim()) return el.innerText.trim();
                    }
                    return '';
                };
                const title = pickText(['.sku-name', '#itemName', 'h1', '.itemInfo-wrap .sku-name']) || document.title;
                const priceText = pickText([
                    '.p-price .price',
                    '.summary-price .p-price span.price',
                    '.J-p-price',
                    '[class*="p-price"] [class*="price"]',
                    '.price-box .price',
                    '#jd-price',
                ]);
                const origText = pickText(['#page_maprice', '.p-price-plus del', 'del.price', '.summary-price del']);
                const imgEl = document.querySelector('#spec-img, .main-img img, img[src*="360buyimg"]');
                const imgUrl = imgEl ? (imgEl.currentSrc || imgEl.src || '') : '';
                const stockEl = document.querySelector('#store-prompt, .store-prompt');
                const stock = stockEl ? stockEl.innerText.trim() : '';
                return {
                    title,
                    priceText,
                    origText,
                    imgUrl,
                    stock,
                    body: document.body ? document.body.innerText.slice(0, 2500) : '',
                };
            }"""
        )

        price = parse_price_value(dom.get("priceText"))
        if price is None:
            m = re.search(r"[¥￥]\s*(\d{3,5}(?:\.\d{1,2})?)", dom.get("body", ""))
            if m:
                price = parse_price_value(m.group(1))

        original_price = parse_price_value(dom.get("origText"))
        if original_price is not None and price is not None and original_price <= price:
            original_price = None

        if price is None:
            return ScrapeResult(
                status="error",
                title=(dom.get("title") or "").strip(),
                message="打开京东页面成功，但未能解析到价格（可能需要登录或页面结构变化）。",
            )

        stock = (dom.get("stock") or "").strip() or ("无货" if "无货" in dom.get("body", "")[:1200] else "有货")
        return ScrapeResult(
            status="ok",
            price=price,
            original_price=original_price,
            title=(dom.get("title") or "").replace("【图片 价格 品牌 报价】-京东", "").strip(),
            image_url=dom.get("imgUrl") or "",
            stock_status=stock[:30],
            message="京东抓取成功",
        )
    except Exception as exc:
        return ScrapeResult(status="error", message=f"京东抓取异常: {exc}")
    finally:
        try:
            page.close()
        except Exception:
            pass
