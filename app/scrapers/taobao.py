from __future__ import annotations

import re
from typing import Any

from app.scrapers.base import ScrapeResult, parse_price_value


def scrape_taobao(url: str, context: Any) -> ScrapeResult:
    """使用本机持久化登录会话访问淘宝/天猫商品页。遇登录墙或滑块验证立即暂停并提示用户手动处理。"""
    low = (url or "").lower()
    if not low or not any(d in low for d in ("taobao.com", "tmall.com", "tb.cn")):
        return ScrapeResult(status="error", message="无效的淘宝/天猫商品链接")

    page = context.new_page()
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=35000)
        page.wait_for_timeout(3000)

        current_url = page.url.lower()
        body_text = page.evaluate("() => document.body ? document.body.innerText.slice(0, 3000) : ''")

        if (
            "login.taobao.com" in current_url
            or "login.tmall.com" in current_url
            or "login.m.taobao.com" in current_url
            or "密码登录" in body_text[:400]
            or "手机扫码登录" in body_text[:400]
        ):
            return ScrapeResult(
                status="login_required",
                message="淘宝/天猫需要登录才能查看价格，请点击看板顶部「京东/淘宝登录助手」扫码登录一次。",
            )

        if any(
            k in current_url or k in body_text[:800]
            for k in ("punish", "baxia", "captcha", "verify", "滑块", "拖动滑块", "亲，小二正忙", "安全验证")
        ):
            return ScrapeResult(
                status="captcha_required",
                message="淘宝/天猫触发了人机安全验证，已暂停自动抓取，请在登录助手中手动完成或使用书签一键同步。",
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
                const title = pickText([
                    'h1[class*="mainTitle"]',
                    '[class*="ItemHeader--mainTitle"]',
                    '[class*="MainTitle"]',
                    '.tb-main-title',
                    'h1',
                ]) || document.title;

                const priceText = pickText([
                    '[class*="Price--priceText"]',
                    '[class*="priceText"]',
                    '[class*="extraPrice"] [class*="priceText"]',
                    '.tb-rmb-num',
                    '.tm-price',
                ]);
                const origText = pickText([
                    '[class*="Price--originPrice"]',
                    '[class*="originPrice"]',
                    'del',
                ]);
                const imgEl = document.querySelector('[class*="PicGallery--mainPic"], #J_ImgBooth, img[src*="alicdn"]');
                const imgUrl = imgEl ? (imgEl.currentSrc || imgEl.src || '') : '';
                return {
                    title,
                    priceText,
                    origText,
                    imgUrl,
                    body: document.body ? document.body.innerText.slice(0, 2500) : '',
                };
            }"""
        )

        price = parse_price_value(dom.get("priceText"))
        if price is None:
            # 优先匹配“券后/到手/促销价”附近的金额
            promo_match = re.search(
                r"(?:券后|到手价?|折后|活动价)[^0-9]{0,8}[¥￥]?\s*(\d{3,5}(?:\.\d{1,2})?)",
                dom.get("body", ""),
            )
            if promo_match:
                price = parse_price_value(promo_match.group(1))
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
                message="打开淘宝/天猫页面成功，但未识别到有效价格（可能需重新登录或改用书签一键同步）。",
            )

        body = dom.get("body", "")
        stock = "缺货" if ("已售罄" in body[:1200] or "该宝贝已下架" in body[:1200]) else "有货"
        return ScrapeResult(
            status="ok",
            price=price,
            original_price=original_price,
            title=(dom.get("title") or "").replace("-tmall.com天猫", "").replace("-淘宝网", "").strip(),
            image_url=dom.get("imgUrl") or "",
            stock_status=stock,
            message="淘宝/天猫抓取成功",
        )
    except Exception as exc:
        return ScrapeResult(status="error", message=f"淘宝/天猫抓取异常: {exc}")
    finally:
        try:
            page.close()
        except Exception:
            pass
