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
        # 京东加载后经常会有一次客户端重定向（校验登录态或跳风控页），等待跳转稳定
        try:
            page.wait_for_load_state("load", timeout=10000)
        except Exception:
            pass
        page.wait_for_timeout(3000)

        def _safe_eval(script: str) -> Any:
            last_err: Exception | None = None
            for _ in range(3):
                try:
                    return page.evaluate(script)
                except Exception as exc:
                    last_err = exc
                    if "Execution context was destroyed" in str(exc) or "navigation" in str(exc).lower():
                        try:
                            page.wait_for_load_state("domcontentloaded", timeout=10000)
                        except Exception:
                            pass
                        page.wait_for_timeout(2000)
                        continue
                    raise
            raise last_err  # type: ignore[misc]

        current_url = page.url.lower()
        body_text = _safe_eval("() => document.body ? document.body.innerText.slice(0, 3000) : ''")
        current_url = page.url.lower()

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

        dom = _safe_eval(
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
                    '[class*="price-wrap"] [class*="price"]',
                    '.price-box .price',
                    '#jd-price',
                ]);
                const origText = pickText(['#page_maprice', '.p-price-plus del', 'del.price', '.summary-price del']);
                const imgEl = document.querySelector('#spec-img, .main-img img, img[src*="360buyimg"]');
                const imgUrl = imgEl ? (imgEl.currentSrc || imgEl.src || '') : '';
                const stockEl = document.querySelector('#store-prompt, .store-prompt, [class*="stock"]');
                const stockPrompt = stockEl ? stockEl.innerText.trim() : '';
                const body = document.body ? document.body.innerText.slice(0, 3500) : '';
                const plusDisabled = !!document.querySelector('a.btn-add.disabled, button[class*="add"][disabled], [class*="num"] .disabled');
                return {
                    title,
                    priceText,
                    origText,
                    imgUrl,
                    stockPrompt,
                    plusDisabled,
                    body,
                };
            }"""
        )

        body = dom.get("body", "")
        price = parse_price_value(dom.get("priceText"))
        if price is None:
            m = re.search(r"[¥￥]\s*(\d{3,5}(?:\.\d{1,2})?)", body)
            if m:
                price = parse_price_value(m.group(1))

        original_price = parse_price_value(dom.get("origText"))
        if original_price is not None and price is not None and original_price <= price:
            original_price = None

        # 精确识别库存状态（优先“仅剩X件”/“无货”/“已下柜”/“采购中”，其次常规有货）
        stock_status = ""
        m_left = re.search(r"(仅剩\s*\d+\s*件|还剩\s*\d+\s*件|剩余\s*\d+\s*件)", body)
        if m_left:
            stock_status = re.sub(r"\s+", "", m_left.group(1))
        elif any(k in body[:1800] for k in ("该商品已下柜", "商品已下架", "已下架")):
            stock_status = "已下架"
        elif any(k in body[:1800] for k in ("无货", "暂时缺货", "到货通知", "已售罄", "补货中")):
            stock_status = "无货"
        elif "采购中" in body[:1800]:
            stock_status = "采购中"
        elif (dom.get("stockPrompt") or "").strip():
            stock_status = dom["stockPrompt"].strip()[:30]
        elif dom.get("plusDisabled"):
            stock_status = "库存紧张(限购1件)"
        else:
            stock_status = "有货"

        if price is None and stock_status not in ("无货", "已下架"):
            short_title = (dom.get("title") or "").strip()[:40]
            short_url = current_url.split("?")[0][:80]
            return ScrapeResult(
                status="error",
                title=short_title,
                message=f"打开京东页面成功，但未能解析到价格（当前页：{short_url} / 标题：{short_title or '空'}）。",
            )

        return ScrapeResult(
            status="ok",
            price=price,
            original_price=original_price,
            title=(dom.get("title") or "").replace("【图片 价格 品牌 报价】-京东", "").replace("【行情 报价 价格 评测】-京东", "").strip(),
            image_url=dom.get("imgUrl") or "",
            stock_status=stock_status,
            message=f"京东抓取成功（{stock_status}）",
        )
    except Exception as exc:
        return ScrapeResult(status="error", message=f"京东抓取异常: {exc}")
    finally:
        try:
            page.close()
        except Exception:
            pass
