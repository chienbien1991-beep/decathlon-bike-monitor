from __future__ import annotations

import json
import re
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from app.scrapers.base import ScrapeResult, parse_price_value


def _extract_model_and_dsm(url: str) -> tuple[str, str]:
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    dsm = (qs.get("dsm_code") or [""])[0]
    model = (qs.get("model_code") or [""])[0]
    return dsm, model


def _extract_from_captured_payloads(
    payloads: list[tuple[str, Any]], target_model: str
) -> dict[str, Any]:
    """从页面加载过程中官网自身返回的 JSON 响应里提取商品、价格、尺码库存和预估价。"""
    info: dict[str, Any] = {
        "title": "",
        "price": None,
        "original_price": None,
        "estimated_price": None,
        "image_url": "",
        "size_stocks": [],
        "promo_notes": [],
    }

    for resp_url, data in payloads:
        if not isinstance(data, (dict, list)):
            continue
        low_url = resp_url.lower()

        # 1. 预估券后价 / quotation
        if "estimate_prices" in low_url and isinstance(data, dict):
            actual = parse_price_value(data.get("actual_amount"))
            subtotal = parse_price_value(data.get("subtotal_amount"))
            if actual is not None:
                info["estimated_price"] = actual
            if subtotal is not None and info["price"] is None:
                info["price"] = subtotal
            continue

        # 2. 促销/优惠券信息
        if "promotion/product" in low_url and isinstance(data, dict):
            text_blob = json.dumps(data, ensure_ascii=False)
            for tag in re.findall(r'"(?:label|name|title|desc|description)"\s*:\s*"([^"]{2,35})"', text_blob):
                if any(k in tag for k in ("满", "减", "折", "券", "立减", "直降", "补贴")):
                    if tag not in info["promo_notes"]:
                        info["promo_notes"].append(tag)
            continue

        # 3. 商品详情对象（包含 models / items）
        candidates: list[dict[str, Any]] = []
        if isinstance(data, dict):
            if isinstance(data.get("models"), list):
                candidates = data["models"]
            elif isinstance(data.get("data"), dict) and isinstance(data["data"].get("models"), list):
                candidates = data["data"]["models"]
            elif isinstance(data.get("product"), dict) and isinstance(data["product"].get("models"), list):
                candidates = data["product"]["models"]

        if candidates:
            chosen = candidates[0]
            if target_model:
                for m in candidates:
                    if str(m.get("model_code", "")) == str(target_model):
                        chosen = m
                        break

            title = (
                chosen.get("web_label")
                or chosen.get("short_label")
                or chosen.get("product_name")
                or (data.get("web_label") if isinstance(data, dict) else "")
                or ""
            )
            if title:
                info["title"] = str(title).strip()

            # 尝试提取图片
            for img_key in ("image", "main_image", "pic", "picture", "thumbnail"):
                val = chosen.get(img_key)
                if isinstance(val, str) and val.startswith("http"):
                    info["image_url"] = val
                    break
                if isinstance(val, dict) and isinstance(val.get("url"), str):
                    info["image_url"] = val["url"]
                    break
            if not info["image_url"]:
                for arr_key in ("images", "medias", "gallery", "pictures"):
                    arr = chosen.get(arr_key)
                    if isinstance(arr, list) and arr:
                        first = arr[0]
                        if isinstance(first, str) and first.startswith("http"):
                            info["image_url"] = first
                            break
                        if isinstance(first, dict):
                            u = first.get("url") or first.get("src") or first.get("image_url")
                            if isinstance(u, str) and u.startswith("http"):
                                info["image_url"] = u
                                break

            # 尺码/SKU 价格和库存
            items = chosen.get("items") or chosen.get("skus") or []
            prices: list[float] = []
            orig_prices: list[float] = []
            sizes: list[dict[str, Any]] = []
            for item in items:
                if not isinstance(item, dict):
                    continue
                size_label = (
                    item.get("size")
                    or item.get("size_label")
                    or item.get("display_size")
                    or item.get("spec")
                    or str(item.get("item_code") or "")
                )
                p_val = (
                    parse_price_value(item.get("price"))
                    or parse_price_value(item.get("sale_price"))
                    or parse_price_value(item.get("active_price"))
                    or parse_price_value(item.get("current_price"))
                )
                o_val = (
                    parse_price_value(item.get("list_price"))
                    or parse_price_value(item.get("original_price"))
                    or parse_price_value(item.get("previous_price"))
                    or parse_price_value(item.get("origin_price"))
                )
                stock_raw = (
                    item.get("stock")
                    if item.get("stock") is not None
                    else item.get("quantity", item.get("available_stock"))
                )
                if p_val is not None:
                    prices.append(p_val)
                if o_val is not None:
                    orig_prices.append(o_val)
                sizes.append(
                    {
                        "size": str(size_label),
                        "price": p_val,
                        "stock": stock_raw,
                        "in_stock": (
                            bool(stock_raw > 0)
                            if isinstance(stock_raw, (int, float))
                            else bool(item.get("in_stock", True))
                        ),
                    }
                )

            if prices:
                info["price"] = min(prices)
            else:
                direct_p = (
                    parse_price_value(chosen.get("price"))
                    or parse_price_value(chosen.get("sale_price"))
                    or parse_price_value(chosen.get("min_price"))
                )
                if direct_p is not None:
                    info["price"] = direct_p

            if orig_prices:
                info["original_price"] = max(orig_prices)
            else:
                direct_o = parse_price_value(chosen.get("list_price")) or parse_price_value(
                    chosen.get("original_price")
                )
                if direct_o is not None:
                    info["original_price"] = direct_o

            if sizes:
                info["size_stocks"] = sizes

    return info


def scrape_decathlon(url: str, context: Any) -> ScrapeResult:
    """打开迪卡侬中国官网商品详情页，综合页面响应数据与渲染 DOM 提取实时价格与尺码库存。"""
    if not url or "decathlon.com.cn" not in url:
        return ScrapeResult(status="error", message="无效的迪卡侬官网商品链接")

    _, target_model = _extract_model_and_dsm(url)
    captured: list[tuple[str, Any]] = []
    page = context.new_page()

    def _on_response(resp: Any) -> None:
        try:
            r_url = resp.url
            if "decathlon.com.cn" not in r_url:
                return
            ct = (resp.headers.get("content-type") or "").lower()
            if "json" not in ct:
                return
            if any(
                k in r_url.lower()
                for k in (
                    "product",
                    "quotation",
                    "estimate_prices",
                    "promotion",
                    "stock",
                    "model",
                    "dsm",
                    "item",
                    "offering",
                )
            ):
                body = resp.json()
                captured.append((r_url, body))
        except Exception:
            pass

    page.on("response", _on_response)

    try:
        page.goto(url, wait_until="domcontentloaded", timeout=35000)
        # 等待商品价格渲染出来
        try:
            page.wait_for_function(
                """() => {
                    const txt = document.body ? document.body.innerText : '';
                    return /[¥￥]\\s*\\d{3,5}/.test(txt);
                }""",
                timeout=15000,
            )
        except Exception:
            page.wait_for_timeout(3500)

        # 再留一点点时间让 estimate_prices / promotion 请求完成
        page.wait_for_timeout(1500)

        dom_data = page.evaluate(
            """() => {
                const bodyText = document.body ? document.body.innerText : '';
                const titleEl = document.querySelector('h1, .product-name, .pdp-title, [class*="product-title"], [class*="productName"]');
                const title = titleEl ? titleEl.innerText.trim() : document.title;

                // 提取主图
                let imgUrl = '';
                const imgs = Array.from(document.querySelectorAll('img'));
                for (const img of imgs) {
                    const src = img.currentSrc || img.src || '';
                    if (src.startsWith('http') && img.naturalWidth >= 260 && !src.includes('logo') && !src.includes('icon')) {
                        imgUrl = src;
                        break;
                    }
                }

                // 提取价格节点（区分现价和划线价）
                const priceCandidates = [];
                const strikeCandidates = [];
                const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
                let node;
                while ((node = walker.nextNode())) {
                    if (!node.innerText || node.children.length > 3) continue;
                    const txt = node.innerText.trim();
                    if (txt.length > 30) continue;
                    const m = txt.match(/^[¥￥]?\\s*(\\d{3,5}(?:\\.\\d{1,2})?)\\s*$/);
                    if (!m) continue;
                    const rect = node.getBoundingClientRect();
                    if (rect.width === 0 || rect.height === 0 || rect.top > 900) continue;
                    const style = window.getComputedStyle(node);
                    const val = parseFloat(m[1]);
                    const hasYen = txt.includes('¥') || txt.includes('￥') ||
                        (node.parentElement && /[¥￥]/.test(node.parentElement.innerText.slice(0, 12)));
                    if (!hasYen) continue;
                    if (style.textDecorationLine && style.textDecorationLine.includes('line-through')) {
                        strikeCandidates.push(val);
                    } else {
                        const fontSize = parseFloat(style.fontSize) || 12;
                        priceCandidates.push({ val, fontSize, top: rect.top });
                    }
                }

                // 提取尺码按钮状态
                const sizes = [];
                const sizeEls = document.querySelectorAll('[class*="size"] button, [class*="size"] li, [class*="sku"] [class*="item"]');
                for (const el of sizeEls) {
                    const t = (el.innerText || '').trim().replace(/\\s+/g, ' ');
                    if (!t || t.length > 24) continue;
                    if (/^(XXS|XS|S|M|L|XL|XXL|\\d{2}cm)/i.test(t)) {
                        const cls = (el.className || '').toLowerCase();
                        const disabled = el.disabled || cls.includes('disabled') || cls.includes('sold') || cls.includes('out') || t.includes('缺货') || t.includes('无货');
                        sizes.push({ size: t.split(' ')[0], in_stock: !disabled });
                    }
                }

                return {
                    title,
                    imgUrl,
                    priceCandidates,
                    strikeCandidates,
                    sizes,
                    bodySample: bodyText.slice(0, 2500),
                };
            }"""
        )

        # 合并 JSON 响应与 DOM 结果
        api_info = _extract_from_captured_payloads(captured, target_model)

        price: Optional[float] = api_info["estimated_price"] or api_info["price"]
        original_price: Optional[float] = api_info["original_price"]
        if (
            api_info["estimated_price"]
            and api_info["price"]
            and api_info["estimated_price"] < api_info["price"]
            and original_price is None
        ):
            original_price = api_info["price"]

        if price is None:
            cands = dom_data.get("priceCandidates") or []
            if cands:
                # 优先顶部主区域、字体较大的价格
                cands.sort(key=lambda x: (-x["fontSize"], x["top"]))
                price = parse_price_value(cands[0]["val"])
            if price is None:
                # 最后从正文正则兜底
                matches = re.findall(r"[¥￥]\s*(\d{3,5}(?:\.\d{1,2})?)", dom_data.get("bodySample", ""))
                parsed_vals = [parse_price_value(m) for m in matches]
                parsed_vals = [v for v in parsed_vals if v is not None and v >= 300]
                if parsed_vals:
                    price = parsed_vals[0]

        if original_price is None and dom_data.get("strikeCandidates"):
            strike = max(dom_data["strikeCandidates"])
            if price is not None and strike > price:
                original_price = round(float(strike), 2)

        title = api_info["title"] or dom_data.get("title") or ""
        if title in ("迪卡侬", ""):
            title = ""
        image_url = api_info["image_url"] or dom_data.get("imgUrl") or ""
        size_stocks = api_info["size_stocks"] or dom_data.get("sizes") or []

        # 库存摘要
        body_sample = dom_data.get("bodySample", "")
        if size_stocks:
            in_stock_sizes = [s["size"] for s in size_stocks if s.get("in_stock")]
            if in_stock_sizes:
                stock_status = f"有货 ({'/'.join(in_stock_sizes[:6])})"
            else:
                stock_status = "暂无库存"
        elif "已售罄" in body_sample or "暂时缺货" in body_sample or "无货" in body_sample:
            stock_status = "缺货/无货"
        else:
            stock_status = "有货"

        promo_parts = list(api_info["promo_notes"])
        if (
            api_info["estimated_price"]
            and api_info["price"]
            and api_info["estimated_price"] < api_info["price"]
        ):
            promo_parts.insert(0, f"预估到手价（标价 ¥{api_info['price']:.0f}）")
        promo_note = "；".join(promo_parts[:3])

        if price is None:
            return ScrapeResult(
                status="error",
                title=title,
                image_url=image_url,
                message="打开迪卡侬页面成功，但未识别到有效售价（可能已下架或页面结构变更）",
            )

        return ScrapeResult(
            status="ok",
            price=price,
            original_price=original_price,
            title=title,
            image_url=image_url,
            stock_status=stock_status,
            size_stocks=size_stocks,
            promo_note=promo_note,
            message="迪卡侬官网抓取成功",
        )
    except Exception as exc:
        return ScrapeResult(status="error", message=f"迪卡侬抓取异常: {exc}")
    finally:
        try:
            page.close()
        except Exception:
            pass
