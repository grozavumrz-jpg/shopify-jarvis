"""
backend/growth_radar.py
100% Free-tier autonomous intelligence modules for Jarvis for Shopify (maisongrozavu.com):

  1. Conversion Leak Radar (`build_conversion_leak_radar`):
     Correlates real GA4 /products/* page traffic with real Shopify 30d orders to find
     products receiving real human visitors but 0 (or very low) conversions, with
     concrete on-page diagnostics (short description, missing FAQ, low images, price).

  2. Automated Catalog & Merchant Feed Audit (`audit_catalog_health`):
     Scans all active Shopify products (187+) + Google Merchant feed validation warnings
     to surface concrete fixable issues (missing <g:size>, short descriptions, low images,
     missing product_type, price anomalies).

  3. Weekly Content & Drop Planner (`build_weekly_content_plan`):
     Builds 3 ready-to-film TikTok/Reels concepts + 1 consented newsletter idea grounded
     in real GSC queries, top GA4 visited products, and real Shopify product links/prices.
     Uses free-tier Gemini (no Search Grounding) when available; deterministic fallback otherwise.

  4. 100% Free Live Trends (`fetch_free_live_trends`):
     Fetches public Google Trends Daily RSS (ES & RO) + Google Autocomplete Suggest for
     streetwear seeds — zero API key, zero billing, real data only.

Truthfulness & brand rules:
  - Never invents traffic, sales, search volumes, or product materials.
  - Brand copy strictly follows "Designed in Spain", "Grozavu", no "unisex"/"atelier"/"silk"/"Bucharest".
"""

import html as html_lib
import json
import re
import statistics
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote_plus

import httpx

try:
    from growth_studio import (
        BRAND, DOMAIN, _classify_product, _match_products_for_keyword,
        _product_price, _product_url, _sanitize_brand_copy,
    )
except ImportError:  # pragma: no cover
    from backend.growth_studio import (
        BRAND, DOMAIN, _classify_product, _match_products_for_keyword,
        _product_price, _product_url, _sanitize_brand_copy,
    )

SUGGEST_URL = "https://suggestqueries.google.com/complete/search"
TRENDS_RSS_URL = "https://trends.google.com/trending/rss?geo={geo}"
DEFAULT_TREND_SEEDS = [
    ("streetwear espana", "es"),
    ("shorts pernera ancha", "es"),
    ("heavyweight hoodie", "en"),
    ("hanorac oversized", "ro"),
]
FASHION_RE = re.compile(
    r"moda|ropa|streetwear|hoodie|sudadera|short|pantal|camiseta|zapatilla|sneaker|"
    r"zara|bershka|pull|nike|adidas|stussy|fashion|outfit|hanorac|tricou|haine|reduceri|black friday|cadou|regalo",
    re.I,
)


def _plain(text: Any) -> str:
    s = re.sub(r"<[^>]+>", " ", str(text or ""))
    return re.sub(r"\s+", " ", html_lib.unescape(s)).strip()


def _legacy_id(val: Any) -> str:
    s = str(val or "").strip()
    return s.rsplit("/", 1)[-1] if "/" in s else s


def _handle_from_path(path: str) -> str:
    m = re.search(r"/products/([^/?#]+)", str(path or "").lower())
    return m.group(1).strip("/") if m else ""


def _active_products(products: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    return [
        p for p in (products or [])
        if isinstance(p, dict) and str(p.get("status") or "active").lower() == "active"
    ]


# ── 1. Conversion Leak Radar (GA4 + Shopify) ─────────────────────────────────

def build_conversion_leak_radar(
    products: Optional[List[Dict[str, Any]]],
    orders: Optional[List[Dict[str, Any]]] = None,
    ga4_product_pages: Optional[Dict[str, Any]] = None,
    currency: str = "EUR",
) -> Dict[str, Any]:
    """Correlate GA4 product page views with real Shopify orders to expose conversion leaks."""
    active = _active_products(products)
    by_handle = {str(p.get("handle") or "").strip().lower(): p for p in active if p.get("handle")}

    # Real orders & units per product id
    sales_by_pid: Dict[str, Dict[str, Any]] = {}
    for o in orders or []:
        if not isinstance(o, dict):
            continue
        for li in o.get("line_items") or []:
            if not isinstance(li, dict):
                continue
            pid = _legacy_id(li.get("product_id"))
            if not pid:
                continue
            qty = int(li.get("quantity") or 0)
            price = float(li.get("price") or 0.0)
            st = sales_by_pid.setdefault(pid, {"units": 0, "revenue": 0.0})
            st["units"] += qty
            st["revenue"] += qty * price

    # Category median prices for truthful price-context checks
    cat_prices: Dict[str, List[float]] = {}
    for p in active:
        pr = _product_price(p)
        if pr and pr > 0:
            cat_prices.setdefault(_classify_product(p), []).append(pr)
    cat_median = {k: statistics.median(v) for k, v in cat_prices.items() if len(v) >= 2}

    pages = (ga4_product_pages or {}).get("pages") if isinstance(ga4_product_pages, dict) else []
    ga4_connected = bool(isinstance(ga4_product_pages, dict) and ga4_product_pages.get("connected"))

    # Aggregate GA4 traffic by product handle (handles localized paths like /es/products/x)
    traffic_by_handle: Dict[str, Dict[str, int]] = {}
    for row in pages or []:
        h = _handle_from_path(row.get("path") or "")
        if not h or h not in by_handle:
            continue
        agg = traffic_by_handle.setdefault(h, {"views": 0, "sessions": 0, "engaged_sessions": 0})
        agg["views"] += int(row.get("views") or 0)
        agg["sessions"] += int(row.get("sessions") or 0)
        agg["engaged_sessions"] += int(row.get("engaged_sessions") or 0)

    leaks: List[Dict[str, Any]] = []
    for handle, tr in traffic_by_handle.items():
        p = by_handle[handle]
        pid = _legacy_id(p.get("id"))
        sales = sales_by_pid.get(pid, {"units": 0, "revenue": 0.0})
        views, sessions = tr["views"], tr["sessions"]
        if views < 5 and sessions < 3:
            continue
        conv_pct = round(100.0 * sales["units"] / max(1, sessions), 2)
        if sales["units"] > 0 and conv_pct >= 2.0:
            continue  # converting fine

        body = _plain(p.get("body_html"))
        imgs = len(p.get("images") or [])
        pr = _product_price(p)
        cat = _classify_product(p)
        med = cat_median.get(cat)

        reasons: List[str] = []
        if len(body) < 120:
            reasons.append(f"Descriere prea scurtă ({len(body)} caractere) — lipsește contextul AEO și detalii de fit.")
        if not re.search(r"\bfaq\b|întrebări|preguntas|\?", body, re.I):
            reasons.append("Nu are secțiune FAQ (mărimi, fit, comandă) pe pagina de produs.")
        if imgs < 3:
            reasons.append(f"Doar {imgs} poze — adaugă poze purtate și detalii de croială.")
        if pr and med and pr > med * 1.45:
            reasons.append(f"Preț ({pr:.2f} {currency}) mult peste mediana categoriei ({med:.2f} {currency}).")
        if not reasons:
            reasons.append("Trafic bun fără vânzări — verifică ghidul de mărimi, pozele principale și costul de livrare.")

        leaks.append({
            "product_id": pid,
            "gid": f"gid://shopify/Product/{pid}" if pid.isdigit() else str(p.get("id") or ""),
            "title": str(p.get("title") or "").strip(),
            "handle": handle,
            "url": _product_url(p, DOMAIN),
            "price": pr,
            "currency": currency,
            "views": views,
            "sessions": sessions,
            "engaged_sessions": tr["engaged_sessions"],
            "orders_units_30d": sales["units"],
            "conversion_pct": conv_pct,
            "diagnostics": reasons,
        })

    leaks.sort(key=lambda x: (x["orders_units_30d"] > 0, -x["views"], -x["sessions"]))
    return {
        "ok": True,
        "ga4_connected": ga4_connected,
        "active_products_count": len(active),
        "tracked_product_pages": len(traffic_by_handle),
        "leaks_count": len(leaks),
        "leaks": leaks[:15],
        "note": (
            "Produse cu trafic real în GA4 și 0 (sau <2%) conversii în ultimele 30 zile."
            if ga4_connected else "GA4 nu este conectat sau nu a returnat pagini /products/."
        ),
    }


# ── 2. Automated Catalog & Merchant Feed Audit ───────────────────────────────

def audit_catalog_health(
    products: Optional[List[Dict[str, Any]]],
    feed_validation: Optional[Dict[str, Any]] = None,
    currency: str = "EUR",
) -> Dict[str, Any]:
    """Scan all active Shopify products + Google Merchant warnings for concrete fixable gaps."""
    active = _active_products(products)
    if not active:
        return {"ok": False, "catalog_health_pct": None, "active_products": 0, "issues": {}, "top_fix_candidates": []}

    cat_prices: Dict[str, List[float]] = {}
    for p in active:
        pr = _product_price(p)
        if pr and pr > 0:
            cat_prices.setdefault(_classify_product(p), []).append(pr)
    cat_median = {k: statistics.median(v) for k, v in cat_prices.items() if len(v) >= 3}

    short_desc: List[Dict[str, Any]] = []
    low_images: List[Dict[str, Any]] = []
    missing_type: List[Dict[str, Any]] = []
    price_anomalies: List[Dict[str, Any]] = []
    missing_faq: List[Dict[str, Any]] = []

    issue_score_by_pid: Dict[str, Tuple[int, Dict[str, Any], List[str]]] = {}

    for p in active:
        pid = _legacy_id(p.get("id"))
        title = str(p.get("title") or "").strip()
        url = _product_url(p, DOMAIN)
        body = _plain(p.get("body_html"))
        imgs = len(p.get("images") or [])
        ptype = str(p.get("product_type") or "").strip()
        pr = _product_price(p)
        cat = _classify_product(p)
        med = cat_median.get(cat)

        p_issues: List[str] = []
        weight = 0
        if len(body) < 120:
            short_desc.append({"id": pid, "title": title, "chars": len(body), "url": url})
            p_issues.append(f"Descriere scurtă ({len(body)} caractere)")
            weight += 3
        if not re.search(r"\bfaq\b|întrebări|preguntas|\?", body, re.I):
            missing_faq.append({"id": pid, "title": title, "url": url})
            p_issues.append("Fără secțiune FAQ (AEO)")
            weight += 1
        if imgs < 2:
            low_images.append({"id": pid, "title": title, "images": imgs, "url": url})
            p_issues.append(f"Doar {imgs} imagine")
            weight += 2
        if not ptype:
            missing_type.append({"id": pid, "title": title, "url": url})
            p_issues.append("Lipsește product_type")
            weight += 1
        if pr is None or pr <= 0 or (med and pr > med * 2.2):
            price_anomalies.append({"id": pid, "title": title, "price": pr, "median": med, "url": url})
            p_issues.append(f"Preț atipic ({pr} {currency})")
            weight += 3

        if weight > 0:
            issue_score_by_pid[pid] = (weight, {"id": pid, "title": title, "url": url, "price": pr}, p_issues)

    feed_warnings = list((feed_validation or {}).get("warnings") or [])
    feed_errors = list((feed_validation or {}).get("errors") or [])

    n = len(active)
    clean_desc_share = (n - len(short_desc)) / n
    clean_img_share = (n - len(low_images)) / n
    clean_type_share = (n - len(missing_type)) / n
    clean_price_share = (n - len(price_anomalies)) / n
    feed_penalty = min(15, len(feed_errors) * 5 + len(feed_warnings))
    health_pct = max(
        0,
        min(100, round(100 * (0.35 * clean_desc_share + 0.25 * clean_img_share + 0.2 * clean_type_share + 0.2 * clean_price_share) - feed_penalty)),
    )

    top_candidates = [
        {**meta, "priority_score": w, "problems": probs}
        for w, meta, probs in sorted(issue_score_by_pid.values(), key=lambda x: (-x[0], x[1]["title"]))[:12]
    ]

    return {
        "ok": True,
        "active_products": n,
        "catalog_health_pct": health_pct,
        "counts": {
            "short_descriptions": len(short_desc),
            "missing_faq": len(missing_faq),
            "low_images": len(low_images),
            "missing_product_type": len(missing_type),
            "price_anomalies": len(price_anomalies),
            "feed_warnings": len(feed_warnings),
            "feed_errors": len(feed_errors),
        },
        "feed_warnings": feed_warnings[:15],
        "feed_errors": feed_errors[:15],
        "top_fix_candidates": top_candidates,
    }


# ── 3. Weekly Content & Drop Planner (100% Free, Real GSC + GA4 Data) ────────

async def build_weekly_content_plan(
    products: Optional[List[Dict[str, Any]]],
    gsc_report: Optional[Dict[str, Any]] = None,
    ga4_product_pages: Optional[Dict[str, Any]] = None,
    ai_advisor: Any = None,
    currency: str = "EUR",
) -> Dict[str, Any]:
    """Generate 3 ready-to-film TikTok/Reels ideas + 1 newsletter angle from real store data."""
    active = _active_products(products)
    by_handle = {str(p.get("handle") or "").strip().lower(): p for p in active if p.get("handle")}

    # Pick 3 distinct real anchor products from GA4 top pages + GSC queries + catalog
    anchors: List[Tuple[Dict[str, Any], str]] = []
    seen_ids = set()

    # 1) Top GSC non-brand opportunity query
    if isinstance(gsc_report, dict) and gsc_report.get("connected"):
        for q in (gsc_report.get("opportunity_queries") or []) + (gsc_report.get("top_queries") or []):
            kw = str(q.get("query") or "").strip()
            if not kw or "grozavu" in kw.lower():
                continue
            matched = _match_products_for_keyword(kw, active, domain=DOMAIN)
            if matched and matched[0]["id"] not in seen_ids:
                seen_ids.add(matched[0]["id"])
                anchors.append((matched[0], f"Căutare reală Google: „{kw}” (poziția #{q.get('position')})"))
                if len(anchors) >= 2:
                    break

    # 2) Top GA4 visited product page
    if isinstance(ga4_product_pages, dict) and ga4_product_pages.get("connected"):
        for row in ga4_product_pages.get("pages") or []:
            h = _handle_from_path(row.get("path") or "")
            p = by_handle.get(h)
            if not p:
                continue
            pid = _legacy_id(p.get("id"))
            if pid not in seen_ids:
                seen_ids.add(pid)
                anchors.append((
                    {"id": pid, "title": str(p.get("title") or "").strip(),
                     "price": _product_price(p), "url": _product_url(p, DOMAIN)},
                    f"Produs cu trafic real în GA4 ({row.get('views', 0)} vizualizări)",
                ))
                if len(anchors) >= 3:
                    break

    # 3) Fill remaining slots from active catalog
    for p in active:
        if len(anchors) >= 3:
            break
        pid = _legacy_id(p.get("id"))
        if pid not in seen_ids:
            seen_ids.add(pid)
            anchors.append((
                {"id": pid, "title": str(p.get("title") or "").strip(),
                 "price": _product_price(p), "url": _product_url(p, DOMAIN)},
                "Produs activ din catalogul Shopify",
            ))

    days = ["Luni", "Miercuri", "Vineri"]
    posts: List[Dict[str, Any]] = []
    for idx, (prod, why) in enumerate(anchors[:3]):
        title = _sanitize_brand_copy(prod.get("title") or BRAND)
        pr = f" ({prod['price']:.2f} {currency})" if prod.get("price") else ""
        url = prod.get("url") or f"https://{DOMAIN}"
        posts.append({
            "day": days[idx],
            "format": "TikTok / Instagram Reels (15–25s, vertical 9:16)",
            "product_title": title,
            "product_url": url,
            "data_trigger": why,
            "hook_0_3s": f"Prim-plan pe cum cade {title} în lumină naturală — text pe ecran: „Croiala reală, fără filtre.”",
            "shots": [
                f"0–3s: Detaliu aproape pe material și eticheta {title}.",
                "3–12s: Purtat în mișcare (față, profil, spate) pe stradă.",
                f"12–20s: Styling complet + link {DOMAIN} pe ecran.",
            ],
            "caption": _sanitize_brand_copy(
                f"{title}{pr} — {BRAND}, Designed in Spain. Vezi ghidul de mărimi pe {url} #grozavu #designedinspain #streetwear"
            ),
        })

    newsletter = {
        "audience": "Doar abonații cu consimțământ explicit de email marketing",
        "subject": _sanitize_brand_copy(f"{BRAND} — piesele cele mai căutate săptămâna asta"),
        "angle": "Prezintă top 3 piese din catalogul real cu poze purtate și link direct, fără oferte inventate.",
        "featured_products": [p["product_title"] for p in posts],
    }

    source = "data_template"
    # Optional free-tier Gemini polish (NO web search -> 100% free!)
    if posts and ai_advisor is not None and len(getattr(ai_advisor, "_get_api_key", lambda: "")()) >= 10:
        summary_in = "\n".join(f"- {p['day']}: {p['product_title']} ({p['data_trigger']})" for p in posts)
        prompt = f"""Improve the hooks and captions for these 3 short TikTok/Reels posts for streetwear brand {BRAND} ({DOMAIN}).
BRAND RULES: "Designed in Spain" only. Never use "unisex", "atelier", "silk", "Bucharest". Do NOT invent materials, discounts, or delivery times.
POSTS:
{summary_in}
Return ONLY valid JSON: {{"hooks": ["hook1", "hook2", "hook3"], "newsletter_subject": "short subject in Romanian"}}"""
        try:
            raw = await ai_advisor._call_advisor_model(prompt, json_mode=True, max_tokens=500, temperature=0.7)
            parsed = ai_advisor._parse_json_object(raw)
            if isinstance(parsed, dict):
                hooks = parsed.get("hooks") or []
                for i, h in enumerate(hooks[:len(posts)]):
                    if isinstance(h, str) and h.strip():
                        posts[i]["hook_0_3s"] = _sanitize_brand_copy(h)[:220]
                ns = parsed.get("newsletter_subject")
                if isinstance(ns, str) and ns.strip():
                    newsletter["subject"] = _sanitize_brand_copy(ns)[:120]
                source = "gemini_free"
        except Exception as e:
            print(f"[ContentPlan] Gemini free unavailable, clean template used: {str(e)[:100]}")

    return {
        "ok": True,
        "source": source,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "posts": posts,
        "newsletter": newsletter,
    }


# ── 4. 100% Free Live Trends (Google Trends RSS + Google Suggest) ────────────

async def fetch_free_live_trends(
    seeds: Optional[List[Tuple[str, str]]] = None,
    geos: Tuple[str, ...] = ("ES", "RO"),
) -> Dict[str, Any]:
    """Fetch 100% free live trend signals from Google Trends public RSS + Google Autocomplete."""
    rss_trends: Dict[str, List[Dict[str, str]]] = {}
    suggest_results: List[Dict[str, Any]] = []
    errors: List[str] = []

    headers = {"User-Agent": "Mozilla/5.0 (compatible; JarvisTrends/1.0)"}
    async with httpx.AsyncClient(timeout=8.0, headers=headers, follow_redirects=True) as client:
        # 1) Public Google Trends Daily RSS per country (100% free, no API key)
        for geo in geos:
            g = str(geo).upper().strip()
            items: List[Dict[str, str]] = []
            try:
                resp = await client.get(TRENDS_RSS_URL.format(geo=g))
                if resp.status_code == 200 and resp.text.strip():
                    root = ET.fromstring(resp.text)
                    for item in root.findall(".//item")[:20]:
                        title = (item.findtext("title") or "").strip()
                        pub = (item.findtext("pubDate") or "").strip()
                        if title:
                            items.append({
                                "title": title,
                                "pub_date": pub,
                                "fashion_related": bool(FASHION_RE.search(title)),
                            })
                else:
                    errors.append(f"Trends RSS {g}: HTTP {resp.status_code}")
            except Exception as e:
                errors.append(f"Trends RSS {g}: {type(e).__name__}")
            rss_trends[g] = items

        # 2) Google Autocomplete Suggest for streetwear queries (100% free)
        for q, hl in (seeds or DEFAULT_TREND_SEEDS)[:6]:
            try:
                url = f"{SUGGEST_URL}?client=firefox&hl={hl}&q={quote_plus(q)}"
                resp = await client.get(url)
                if resp.status_code == 200:
                    arr = resp.json()
                    sugs = [str(s).strip() for s in (arr[1] if isinstance(arr, list) and len(arr) > 1 else []) if str(s).strip()]
                    suggest_results.append({"seed": q, "lang": hl, "suggestions": sugs[:8]})
            except Exception as e:
                errors.append(f"Suggest '{q}': {type(e).__name__}")

    return {
        "ok": True,
        "cost": "0 EUR (Google Trends RSS public + Google Autocomplete)",
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "trends_by_geo": rss_trends,
        "streetwear_autocomplete": suggest_results,
        "errors": errors[:6],
    }
