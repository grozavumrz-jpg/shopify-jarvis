"""
Maison Grozavu — Enterprise Multi-Channel & Multi-Market Shopping Feed Engine.

Replaces paid Shopify feed apps (Mulwi, Feedonomics, DataFeedWatch) at 0 EUR/month using
ONLY real live Shopify data:
  - Native Shopify product translations (en, es, ro, fr, de, it)
  - Real Shopify Markets contextualPricing (EUR, RON, GBP, USD, AUD, CHF, PLN)
  - Real Shopify Category Metafields (Color, Fabric, Target gender, Age group) + Visual Color Cache
  - Real Shopify stock-location filtering & instant webhook cache invalidation
  - Automatic channel UTM tracking, merchandising custom_label_0..4, and 0-warning QC validators
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from google_merchant_feed import (
    FEED_BRAND,
    FEED_DOMAIN,
    G_NS,
    GTIN_RE,
    _age_group_for,
    _category_for,
    _colour_from_category,
    _colour_from_description,
    _colour_from_images,
    _colour_from_title,
    _gender_for,
    _is_sellable_product,
    _material_for,
    _option_positions,
    _plain_text,
    _price,
    validate_google_merchant_feed,
)

# ── Channel & Market Presets ──────────────────────────────────────────────────

MARKET_CONFIGS: Dict[str, Dict[str, Any]] = {
    "EU": {"country": "ES", "locale": "en", "currency": "EUR", "url_prefix": "", "currency_param": None, "label": "Europe (English · EUR)"},
    "ES": {"country": "ES", "locale": "es", "currency": "EUR", "url_prefix": "/es", "currency_param": None, "label": "Spain (Spanish · EUR)"},
    "RO": {"country": "RO", "locale": "ro", "currency": "RON", "url_prefix": "/ro", "currency_param": "RON", "label": "Romania (Romanian · RON)"},
    "FR": {"country": "FR", "locale": "fr", "currency": "EUR", "url_prefix": "/fr", "currency_param": None, "label": "France (French · EUR)"},
    "DE": {"country": "DE", "locale": "de", "currency": "EUR", "url_prefix": "/de", "currency_param": None, "label": "Germany (German · EUR)"},
    "IT": {"country": "IT", "locale": "it", "currency": "EUR", "url_prefix": "/it", "currency_param": None, "label": "Italy (Italian · EUR)"},
    "GB": {"country": "GB", "locale": "en", "currency": "GBP", "url_prefix": "", "currency_param": "GBP", "label": "United Kingdom (English · GBP)"},
    "UK": {"country": "GB", "locale": "en", "currency": "GBP", "url_prefix": "", "currency_param": "GBP", "label": "United Kingdom (English · GBP)"},
    "US": {"country": "US", "locale": "en", "currency": "USD", "url_prefix": "", "currency_param": "USD", "label": "United States (English · USD)"},
    "AU": {"country": "AU", "locale": "en", "currency": "AUD", "url_prefix": "", "currency_param": "AUD", "label": "Australia (English · AUD)"},
    "CH": {"country": "CH", "locale": "de", "currency": "CHF", "url_prefix": "/de", "currency_param": "CHF", "label": "Switzerland (German · CHF)"},
    "PL": {"country": "PL", "locale": "en", "currency": "PLN", "url_prefix": "", "currency_param": "PLN", "label": "Poland (English · PLN)"},
    "NL": {"country": "NL", "locale": "en", "currency": "EUR", "url_prefix": "", "currency_param": None, "label": "Netherlands (English · EUR)"},
}

# Pre-configured ready-to-use feeds (first 5 are 1:1 replacements for Mulwi; 6-16 are expansion feeds)
FEED_PRESETS: List[Dict[str, Any]] = [
    # ── 1:1 Mulwi Replacements ────────────────────────────────────────────────
    {
        "slug": "google-merchant",
        "path": "/feeds/google-merchant.xml",
        "name": "Google Shopping Master (EN / EU)",
        "channel": "google",
        "format": "xml",
        "media_type": "application/xml; charset=utf-8",
        "market": "EU",
        "locale": "en",
        "utm_source": "google",
        "utm_medium": "shopping",
        "utm_campaign": "gmc_eu",
        "replaces_mulwi": "Google Shopping XML Feed (customized)",
        "tier": "core",
    },
    {
        "slug": "google-shopping-es",
        "path": "/feeds/google-shopping-es.xml",
        "name": "Google Shopping ES (Spanish)",
        "channel": "google",
        "format": "xml",
        "media_type": "application/xml; charset=utf-8",
        "market": "ES",
        "locale": "es",
        "utm_source": "google",
        "utm_medium": "shopping",
        "utm_campaign": "gmc_es",
        "replaces_mulwi": "Google Shopping ES (Spanish)",
        "tier": "core",
    },
    {
        "slug": "google-shopping-ro",
        "path": "/feeds/google-shopping-ro.xml",
        "name": "Google Shopping RO (Romanian · RON)",
        "channel": "google",
        "format": "xml",
        "media_type": "application/xml; charset=utf-8",
        "market": "RO",
        "locale": "ro",
        "utm_source": "google",
        "utm_medium": "shopping",
        "utm_campaign": "gmc_ro",
        "replaces_mulwi": "Google Shopping RO (Romanian)",
        "tier": "core",
    },
    {
        "slug": "meta-catalog",
        "path": "/feeds/meta-catalog.csv",
        "aliases": ["/feeds/instagram.csv"],
        "name": "Instagram & Facebook Meta Catalog (CSV)",
        "channel": "meta",
        "format": "meta_csv",
        "media_type": "text/csv; charset=utf-8",
        "market": "EU",
        "locale": "en",
        "utm_source": "instagram",
        "utm_medium": "shopping",
        "utm_campaign": "meta_catalog",
        "exclude_gift_cards": True,
        "replaces_mulwi": "Instagram (customized)",
        "tier": "core",
    },
    {
        "slug": "pinterest",
        "path": "/feeds/pinterest.xml",
        "name": "Pinterest Shopping Catalog (XML)",
        "channel": "pinterest",
        "format": "xml",
        "media_type": "application/xml; charset=utf-8",
        "market": "EU",
        "locale": "en",
        "utm_source": "pinterest",
        "utm_medium": "shopping",
        "utm_campaign": "pinterest_catalog",
        "exclude_gift_cards": True,
        "replaces_mulwi": "Pinterest (customized)",
        "tier": "core",
    },
    # ── High-ROI Expansion Feeds ──────────────────────────────────────────────
    {
        "slug": "google-shopping-fr",
        "path": "/feeds/google-shopping-fr.xml",
        "name": "Google Shopping FR (French · EUR)",
        "channel": "google",
        "format": "xml",
        "media_type": "application/xml; charset=utf-8",
        "market": "FR",
        "locale": "fr",
        "utm_source": "google",
        "utm_medium": "shopping",
        "utm_campaign": "gmc_fr",
        "tier": "expansion",
    },
    {
        "slug": "google-shopping-de",
        "path": "/feeds/google-shopping-de.xml",
        "name": "Google Shopping DE (German · EUR)",
        "channel": "google",
        "format": "xml",
        "media_type": "application/xml; charset=utf-8",
        "market": "DE",
        "locale": "de",
        "utm_source": "google",
        "utm_medium": "shopping",
        "utm_campaign": "gmc_de",
        "tier": "expansion",
    },
    {
        "slug": "google-shopping-it",
        "path": "/feeds/google-shopping-it.xml",
        "name": "Google Shopping IT (Italian · EUR)",
        "channel": "google",
        "format": "xml",
        "media_type": "application/xml; charset=utf-8",
        "market": "IT",
        "locale": "it",
        "utm_source": "google",
        "utm_medium": "shopping",
        "utm_campaign": "gmc_it",
        "tier": "expansion",
    },
    {
        "slug": "google-shopping-uk",
        "path": "/feeds/google-shopping-uk.xml",
        "name": "Google Shopping UK (English · GBP)",
        "channel": "google",
        "format": "xml",
        "media_type": "application/xml; charset=utf-8",
        "market": "GB",
        "locale": "en",
        "utm_source": "google",
        "utm_medium": "shopping",
        "utm_campaign": "gmc_uk",
        "tier": "expansion",
    },
    {
        "slug": "google-shopping-us",
        "path": "/feeds/google-shopping-us.xml",
        "name": "Google Shopping US (English · USD)",
        "channel": "google",
        "format": "xml",
        "media_type": "application/xml; charset=utf-8",
        "market": "US",
        "locale": "en",
        "utm_source": "google",
        "utm_medium": "shopping",
        "utm_campaign": "gmc_us",
        "tier": "expansion",
    },
    {
        "slug": "google-shopping-au",
        "path": "/feeds/google-shopping-au.xml",
        "name": "Google Shopping AU (English · AUD)",
        "channel": "google",
        "format": "xml",
        "media_type": "application/xml; charset=utf-8",
        "market": "AU",
        "locale": "en",
        "utm_source": "google",
        "utm_medium": "shopping",
        "utm_campaign": "gmc_au",
        "tier": "expansion",
    },
    {
        "slug": "tiktok-catalog",
        "path": "/feeds/tiktok-catalog.csv",
        "name": "TikTok Shop & Dynamic Ads Catalog (CSV)",
        "channel": "tiktok",
        "format": "tiktok_csv",
        "media_type": "text/csv; charset=utf-8",
        "market": "EU",
        "locale": "en",
        "utm_source": "tiktok",
        "utm_medium": "shopping",
        "utm_campaign": "tiktok_catalog",
        "exclude_gift_cards": True,
        "tier": "expansion",
    },
    {
        "slug": "microsoft-shopping",
        "path": "/feeds/microsoft-shopping.xml",
        "name": "Microsoft / Bing Shopping Feed (XML)",
        "channel": "microsoft",
        "format": "xml",
        "media_type": "application/xml; charset=utf-8",
        "market": "EU",
        "locale": "en",
        "utm_source": "bing",
        "utm_medium": "shopping",
        "utm_campaign": "microsoft_shopping",
        "tier": "expansion",
    },
    {
        "slug": "glami-ro",
        "path": "/feeds/glami-ro.xml",
        "name": "GLAMI Romania Fashion Feed (XML · RON)",
        "channel": "glami",
        "format": "glami_xml",
        "media_type": "application/xml; charset=utf-8",
        "market": "RO",
        "locale": "ro",
        "utm_source": "glami",
        "utm_medium": "cpc",
        "utm_campaign": "glami_ro",
        "exclude_gift_cards": True,
        "exclude_out_of_stock": True,
        "tier": "expansion",
    },
    {
        "slug": "glami-es",
        "path": "/feeds/glami-es.xml",
        "name": "GLAMI Spain Fashion Feed (XML · EUR)",
        "channel": "glami",
        "format": "glami_xml",
        "media_type": "application/xml; charset=utf-8",
        "market": "ES",
        "locale": "es",
        "utm_source": "glami",
        "utm_medium": "cpc",
        "utm_campaign": "glami_es",
        "exclude_gift_cards": True,
        "exclude_out_of_stock": True,
        "tier": "expansion",
    },
    {
        "slug": "ai-commerce",
        "path": "/feeds/ai-commerce.json",
        "name": "ChatGPT / Perplexity AI Shopping Feed (JSON)",
        "channel": "ai_commerce",
        "format": "ai_json",
        "media_type": "application/json; charset=utf-8",
        "market": "EU",
        "locale": "en",
        "utm_source": "chatgpt",
        "utm_medium": "ai_shopping",
        "utm_campaign": "agentic_commerce",
        "exclude_gift_cards": False,
        "tier": "expansion",
    },
]

PRESETS_BY_SLUG: Dict[str, Dict[str, Any]] = {p["slug"]: p for p in FEED_PRESETS}


# ── Helpers ───────────────────────────────────────────────────────────────────

def _append_query_params(url: str, extra: Dict[str, Optional[str]]) -> str:
    parsed = urlparse(url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=False))
    for k, v in extra.items():
        if v:
            params[k] = str(v)
    return urlunparse(parsed._replace(query=urlencode(params)))


def _csv_tags_set(raw: Any) -> Set[str]:
    if not raw:
        return set()
    if isinstance(raw, (list, tuple, set)):
        return {str(x).strip().lower() for x in raw if str(x).strip()}
    return {x.strip().lower() for x in str(raw).split(",") if x.strip()}


def _collection_label(category: str, age_group: str, title: str, product_type: str) -> str:
    hay = f"{title} {product_type} {category}".lower()
    if "gift card" in hay or "gift-card" in hay:
        return "Gift Cards"
    if age_group == "kids":
        return "Kids Collection"
    if any(k in hay for k in ("backpack", "tote", "bag", "sling", "cap", "hat", "beanie")):
        return "Bags & Accessories"
    if any(k in hay for k in ("hoodie", "sweatshirt", "crewneck", "fleece", "pullover", "half-zip", "quarter-zip")):
        return "Hoodies & Fleece"
    if any(k in hay for k in ("jacket", "windbreaker", "coat", "bomber", "outerwear")):
        return "Outerwear"
    if any(k in hay for k in ("pant", "jogger", "trouser", "short", "legging")):
        return "Pants & Bottoms"
    return "Heavyweight Tees & Tops"


def _price_tier_label(price: float, currency: str) -> str:
    # Approximate EUR-equivalent thresholds so tiers are consistent across RON / GBP / USD
    fx_to_eur = {"EUR": 1.0, "GBP": 1.17, "USD": 0.92, "CHF": 1.05, "AUD": 0.60, "RON": 0.20, "PLN": 0.23}
    eur_val = price * fx_to_eur.get(currency.upper(), 1.0)
    if eur_val < 50:
        return "Under 50 EUR"
    if eur_val < 100:
        return "50-100 EUR"
    if eur_val < 150:
        return "100-150 EUR"
    return "150+ EUR"


def _glami_category_text(category: str, gender: str, age_group: str, locale: str) -> str:
    cat = category.lower()
    if locale == "ro":
        who = "Copii" if age_group == "kids" else ("Femei" if gender == "female" else "Bărbați")
        if "handbags" in cat:
            return f"{who} | Genți și rucsacuri"
        if "hats" in cat:
            return f"{who} | Accesorii | Șepci și căciuli"
        if "outerwear" in cat or "jackets" in cat:
            return f"{who} | Îmbrăcăminte | Geci și jachete"
        if "pants" in cat:
            return f"{who} | Îmbrăcăminte | Pantaloni"
        return f"{who} | Îmbrăcăminte | Tricouri și hanorace"
    # Spanish default
    who = "Niños" if age_group == "kids" else ("Mujer" if gender == "female" else "Hombre")
    if "handbags" in cat:
        return f"{who} | Bolsos y mochilas"
    if "hats" in cat:
        return f"{who} | Accesorios | Gorras y gorros"
    if "outerwear" in cat or "jackets" in cat:
        return f"{who} | Ropa | Chaquetas y abrigos"
    if "pants" in cat:
        return f"{who} | Ropa | Pantalones"
    return f"{who} | Ropa | Camisetas y sudaderas"


def _fb_product_category(category: str) -> str:
    low = category.lower()
    if "handbags" in low:
        return "clothing & accessories > handbags, wallets & cases"
    if "hats" in low:
        return "clothing & accessories > clothing accessories > hats"
    if "outerwear" in low or "jackets" in low:
        return "clothing & accessories > clothing > outerwear"
    if "pants" in low:
        return "clothing & accessories > clothing > pants"
    if "socks" in low:
        return "clothing & accessories > clothing > underwear & socks > socks"
    return "clothing & accessories > clothing > shirts & tops"


def _meta_availability(avail: str) -> str:
    return {
        "in_stock": "in stock",
        "out_of_stock": "out of stock",
        "preorder": "preorder",
        "backorder": "available for order",
    }.get(avail, "in stock")


def _tiktok_availability(avail: str) -> str:
    return {
        "in_stock": "IN_STOCK",
        "out_of_stock": "OUT_OF_STOCK",
        "preorder": "PREORDER",
        "backorder": "IN_STOCK",
    }.get(avail, "IN_STOCK")


# ── Core Localized Multi-Market Item Builder ──────────────────────────────────

def build_localized_feed_items(
    products: Optional[List[Dict[str, Any]]],
    *,
    market: str = "EU",
    locale: Optional[str] = None,
    shop_domain: str = FEED_DOMAIN,
    brand: str = FEED_BRAND,
    visual_colors: Optional[Dict[str, str]] = None,
    translations: Optional[Dict[str, Dict[str, str]]] = None,
    contextual_prices: Optional[Dict[str, Dict[str, Any]]] = None,
    location_inventory: Optional[Dict[str, int]] = None,
    include_tags: Optional[Sequence[str]] = None,
    exclude_tags: Optional[Sequence[str]] = None,
    exclude_out_of_stock: bool = False,
    exclude_gift_cards: bool = False,
    min_price: Optional[float] = None,
    max_price: Optional[float] = None,
    utm_source: Optional[str] = None,
    utm_medium: Optional[str] = None,
    utm_campaign: Optional[str] = None,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, str]], Dict[str, Any]]:
    """
    Build normalized, localized, market-priced variant items for any channel.
    IDs are the bare Shopify variant ID (and bare product ID for the group): the format already used
    by the existing Google Merchant Center and Meta catalogs, so re-pointing a source never duplicates items.
    """
    mkey = (market or "EU").strip().upper()
    mcfg = MARKET_CONFIGS.get(mkey, MARKET_CONFIGS["EU"])
    eff_locale = (locale or mcfg["locale"] or "en").strip().lower()
    url_prefix = f"/{eff_locale}" if eff_locale and eff_locale != "en" else ""
    default_currency = mcfg["currency"]
    currency_param = mcfg.get("currency_param")

    inc_tags = _csv_tags_set(include_tags)
    exc_tags = _csv_tags_set(exclude_tags)
    vcolors = visual_colors or {}
    trans_map = translations or {}
    price_map = contextual_prices or {}
    loc_inv = location_inventory

    items: List[Dict[str, Any]] = []
    skipped: List[Dict[str, str]] = []
    translated_count = 0
    market_priced_count = 0

    for p in products or []:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "").strip()
        raw_title = (p.get("title") or "").strip()
        if not pid or not raw_title:
            skipped.append({"product": raw_title or pid or "?", "reason": "missing id/title"})
            continue
        ok, why = _is_sellable_product(p)
        if not ok:
            skipped.append({"product": raw_title, "reason": why})
            continue

        ptags = _csv_tags_set(p.get("tags"))
        if inc_tags and not (ptags & inc_tags):
            skipped.append({"product": raw_title, "reason": "excluded by include_tags filter"})
            continue
        if exc_tags and (ptags & exc_tags):
            skipped.append({"product": raw_title, "reason": "excluded by exclude_tags filter"})
            continue

        category = _category_for(p)
        is_gift_card = "gift cards" in category.lower()
        if exclude_gift_cards and is_gift_card:
            skipped.append({"product": raw_title, "reason": "gift cards excluded for this channel"})
            continue

        images = [img for img in (p.get("images") or []) if isinstance(img, dict) and img.get("src")]
        image_by_id = {str(img.get("id")): img["src"] for img in images if img.get("id")}
        main_image = (
            images[0]["src"]
            if images
            else ((p.get("image") or {}).get("src") if isinstance(p.get("image"), dict) else None)
        )
        if not main_image:
            skipped.append({"product": raw_title, "reason": "no product image"})
            continue
        extra_images = [img["src"] for img in images[1:11]]

        # Apply native Shopify translation if available for target locale
        tr = trans_map.get(pid) or {}
        if tr:
            translated_count += 1
        title = (tr.get("title") or raw_title).strip()
        description = _plain_text(tr.get("body_html") or p.get("body_html")) or title
        product_type_loc = (tr.get("product_type") or p.get("product_type") or "").strip() or category.split(" > ")[-1]
        handle = (tr.get("handle") or p["handle"]).strip()

        gender = _gender_for(p)
        age_group = _age_group_for(p)
        title_colour = (
            _colour_from_category(p)
            or _colour_from_title(p)
            or _colour_from_description(p)
            or _colour_from_images([main_image] + extra_images)
            or str(vcolors.get(pid) or "").strip()
        )
        material = _material_for(p)
        positions = _option_positions(p)
        is_one_size_category = ("Hats" in category) or ("Handbags" in category) or is_gift_card

        variants = [v for v in (p.get("variants") or []) if isinstance(v, dict)]
        if not variants:
            skipped.append({"product": raw_title, "reason": "no variants/price"})
            continue
        multi = len(variants) > 1
        col_label = _collection_label(category, age_group, raw_title, str(p.get("product_type") or ""))

        for v in variants:
            vid = str(v.get("id") or "").strip()
            cp = price_map.get(vid)
            if cp and _price(cp.get("price")) is not None:
                price = _price(cp.get("price"))
                compare_at = _price(cp.get("compare_at_price"))
                currency = str(cp.get("currency") or default_currency).upper()
                market_priced_count += 1
            elif price_map and default_currency != "EUR":
                # Never label the store's EUR price with another currency.
                skipped.append({"product": title, "reason": f"variant {vid or '?'} has no {default_currency} price"})
                continue
            else:
                price = _price(v.get("price"))
                compare_at = _price(v.get("compare_at_price"))
                currency = default_currency

            if not vid or price is None:
                skipped.append({"product": title, "reason": f"variant {vid or '?'} has no valid price"})
                continue
            if min_price is not None and price < min_price:
                continue
            if max_price is not None and price > max_price:
                continue

            tracked = str(v.get("inventory_management") or "").lower() == "shopify"
            if loc_inv is not None:
                qty = loc_inv.get(vid, 0)
                availability = "in_stock" if (qty > 0 or not tracked or str(v.get("inventory_policy") or "deny") == "continue") else "out_of_stock"
            else:
                qty = v.get("inventory_quantity")
                availability = "in_stock"
                try:
                    if tracked and qty is not None and int(qty) <= 0 and str(v.get("inventory_policy") or "deny") != "continue":
                        availability = "out_of_stock"
                except (TypeError, ValueError):
                    pass

            if exclude_out_of_stock and availability != "in_stock":
                continue

            color = str(v.get(f"option{positions['color']}") or "").strip() if "color" in positions else title_colour
            size = str(v.get(f"option{positions['size']}") or "").strip() if "size" in positions else ""
            v_title = str(v.get("title") or "").strip()
            if not size and (is_one_size_category or (not multi and v_title.lower() in ("", "default title", "one size", "os"))):
                size = "One Size"
            variant_colour = color if "color" in positions else ""
            label = " / ".join(x for x in (variant_colour, size if "size" in positions else "") if x) or (
                "" if v_title.lower() == "default title" else v_title
            )
            item_title = f"{title} - {label}" if (multi and label) else title

            base_link = f"https://{shop_domain}{url_prefix}/products/{handle}"
            link_params: Dict[str, Optional[str]] = {}
            if multi:
                link_params["variant"] = vid
            if currency_param:
                link_params["currency"] = currency_param
            if utm_source:
                link_params["utm_source"] = utm_source
            if utm_medium:
                link_params["utm_medium"] = utm_medium
            if utm_campaign:
                link_params["utm_campaign"] = utm_campaign
            link = _append_query_params(base_link, link_params)

            image = image_by_id.get(str(v.get("image_id"))) or main_image
            on_sale = bool(compare_at and compare_at > price)

            item: Dict[str, Any] = {
                "id": vid,
                "title": item_title[:150],
                "_title_without_size": f"{title} - {variant_colour}" if variant_colour else title,
                "description": description[:5000],
                "link": link,
                "image_link": image,
                "availability": availability,
                "condition": "new",
                "brand": brand,
                "google_product_category": category,
                "fb_product_category": _fb_product_category(category),
                "product_type": product_type_loc,
                "gender": gender,
                "age_group": age_group,
                "custom_label_0": col_label,
                "custom_label_1": _price_tier_label(price, currency),
                "custom_label_2": "Kids" if age_group == "kids" else ("Women" if gender == "female" else ("Men" if gender == "male" else "All-Gender")),
                "custom_label_3": "On Sale" if on_sale else "Full Price",
                "custom_label_4": (color or "Signature")[:100],
                "_raw_price": price,
                "_raw_currency": currency,
                "_sku": str(v.get("sku") or "").strip(),
            }
            if on_sale and compare_at:
                item["price"] = f"{compare_at:.2f} {currency}"
                item["sale_price"] = f"{price:.2f} {currency}"
            else:
                item["price"] = f"{price:.2f} {currency}"
            if multi:
                item["item_group_id"] = pid
            if color:
                item["color"] = color[:100]
            if size:
                item["size"] = size[:100]
            if material:
                item["material"] = material[:200]
            barcode = str(v.get("barcode") or "").strip()
            if GTIN_RE.match(barcode):
                item["gtin"] = barcode
            else:
                item["identifier_exists"] = "no"
            if extra_images:
                item["additional_image_link"] = extra_images
            items.append(item)

    meta = {
        "market": mkey,
        "country": mcfg["country"],
        "locale": eff_locale,
        "currency": items[0]["_raw_currency"] if items else default_currency,
        "translated_products": translated_count,
        "market_priced_variants": market_priced_count,
        "items_count": len(items),
        "skipped_count": len(skipped),
    }
    return items, skipped, meta


# ── Format Renderers ──────────────────────────────────────────────────────────

_XML_ILLEGAL_RE = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _to_xml_text(root: ET.Element) -> str:
    """Indented XML without minidom, which needs hundreds of MB for a 6 MB feed (Render free has 512 MB)."""
    ET.indent(root, space="  ")
    return '<?xml version="1.0" encoding="utf-8"?>\n' + _XML_ILLEGAL_RE.sub("", ET.tostring(root, encoding="unicode")) + "\n"


def _title_with_brand(title: str, brand: str) -> str:
    """Append the brand to the listing title when it is missing and fits Google's 150-character limit."""
    if not brand or brand.lower() in title.lower():
        return title
    out = f"{title} | {brand}"
    return out if len(out) <= 150 else title

def render_google_rss_xml(
    items: List[Dict[str, Any]],
    *,
    store_name: str = FEED_BRAND,
    shop_domain: str = FEED_DOMAIN,
    feed_title: str = "Product Feed",
) -> str:
    """RSS 2.0 + g: namespace (Google Shopping, Pinterest Shopping, Microsoft/Bing Shopping)."""
    root = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(root, "channel")
    ET.SubElement(channel, "title").text = f"{store_name} - {feed_title}"
    ET.SubElement(channel, "link").text = f"https://{shop_domain}"
    ET.SubElement(channel, "description").text = f"{feed_title} for {store_name} ({shop_domain}), generated live from Shopify."

    order = [
        "id", "item_group_id", "title", "description", "link", "image_link", "additional_image_link",
        "availability", "price", "sale_price", "brand", "condition", "gtin", "identifier_exists",
        "google_product_category", "product_type", "gender", "age_group", "color", "size", "material",
        "custom_label_0", "custom_label_1", "custom_label_2", "custom_label_3", "custom_label_4",
    ]
    for raw in items:
        data = {**raw, "title": _title_with_brand(str(raw.get("title") or ""), str(raw.get("brand") or ""))}
        node = ET.SubElement(channel, "item")
        for key in order:
            if key not in data or data[key] in (None, ""):
                continue
            values = data[key] if isinstance(data[key], list) else [data[key]]
            for value in values:
                ET.SubElement(node, f"{{{G_NS}}}{key}").text = str(value)

    return _to_xml_text(root)


def render_meta_catalog_csv(items: List[Dict[str, Any]]) -> str:
    """Official Meta / Instagram & Facebook Commerce Manager CSV."""
    columns = [
        "id", "item_group_id", "title", "description", "availability", "condition", "price", "sale_price",
        "link", "image_link", "additional_image_link", "brand", "google_product_category", "fb_product_category",
        "color", "size", "gender", "age_group", "material",
        "custom_label_0", "custom_label_1", "custom_label_2", "custom_label_3", "custom_label_4",
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for it in items:
        row = {c: it.get(c, "") for c in columns}
        row["availability"] = _meta_availability(str(it.get("availability") or "in_stock"))
        extra = it.get("additional_image_link")
        if isinstance(extra, list):
            row["additional_image_link"] = ",".join(extra[:10])
        writer.writerow(row)
    return buf.getvalue()


def render_tiktok_catalog_csv(items: List[Dict[str, Any]]) -> str:
    """Official TikTok Catalog Manager / Dynamic Product Ads CSV."""
    columns = [
        "sku_id", "item_group_id", "title", "description", "availability", "condition", "price", "sale_price",
        "link", "image_link", "additional_image_link", "brand", "google_product_category",
        "color", "size", "gender", "age_group", "material",
        "custom_label_0", "custom_label_1", "custom_label_2", "custom_label_3", "custom_label_4",
    ]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for it in items:
        row = {c: it.get(c, "") for c in columns}
        row["sku_id"] = it.get("id", "")
        row["availability"] = _tiktok_availability(str(it.get("availability") or "in_stock"))
        extra = it.get("additional_image_link")
        if isinstance(extra, list):
            row["additional_image_link"] = ",".join(extra[:10])
        writer.writerow(row)
    return buf.getvalue()


def render_glami_xml(items: List[Dict[str, Any]], *, locale: str = "ro") -> str:
    """Official GLAMI (<SHOP><SHOPITEM>) fashion marketplace XML (RO & ES)."""
    root = ET.Element("SHOP")
    color_param_name = "Culoare" if locale == "ro" else "Color"
    mat_param_name = "Material" if locale == "ro" else "Material"

    for it in items:
        node = ET.SubElement(root, "SHOPITEM")
        ET.SubElement(node, "ITEM_ID").text = str(it["id"])
        if it.get("item_group_id"):
            ET.SubElement(node, "ITEMGROUP_ID").text = str(it["item_group_id"])
        ET.SubElement(node, "PRODUCTNAME").text = str(it.get("_title_without_size") or it["title"])[:200]
        ET.SubElement(node, "DESCRIPTION").text = str(it["description"])
        ET.SubElement(node, "URL").text = str(it["link"])
        ET.SubElement(node, "IMGURL").text = str(it["image_link"])
        for extra_img in (it.get("additional_image_link") or [])[:5]:
            ET.SubElement(node, "IMGURL_ALTERNATIVE").text = str(extra_img)
        ET.SubElement(node, "PRICE_VAT").text = f"{float(it['_raw_price']):.2f}"
        ET.SubElement(node, "MANUFACTURER").text = str(it["brand"])
        ET.SubElement(node, "CATEGORYTEXT").text = _glami_category_text(
            str(it.get("google_product_category") or ""),
            str(it.get("gender") or "unisex"),
            str(it.get("age_group") or "adult"),
            locale,
        )
        ET.SubElement(node, "DELIVERY_DATE").text = "0" if it.get("availability") == "in_stock" else "7"
        # GLAMI spec: params are named exactly "size" and "size_system" in every country.
        size = str(it.get("size") or "")
        size = "" if size == "One Size" else size
        letter_size = bool(re.fullmatch(r"(?:\d?X*[SL]|M)", size, re.I))
        for pname, pval in (
            ("size", size),
            ("size_system", "INT" if letter_size else ("EU" if size else "")),
            (color_param_name, it.get("color")),
            (mat_param_name, it.get("material")),
        ):
            if pval:
                pnode = ET.SubElement(node, "PARAM")
                ET.SubElement(pnode, "PARAM_NAME").text = pname
                ET.SubElement(pnode, "VAL").text = str(pval)

    return _to_xml_text(root)


def render_ai_commerce_json(
    items: List[Dict[str, Any]],
    *,
    store_name: str = FEED_BRAND,
    shop_domain: str = FEED_DOMAIN,
    meta: Optional[Dict[str, Any]] = None,
) -> str:
    """2026 OpenAI / ChatGPT & Perplexity Agentic Shopping structured JSON feed."""
    products_out = []
    for it in items:
        rec: Dict[str, Any] = {
            "enable_search": True,
            "enable_checkout": True,
            "id": it["id"],
            "item_group_id": it.get("item_group_id") or it["id"],
            "title": it["title"],
            "description": it["description"],
            "link": it["link"],
            "image_link": it["image_link"],
            "additional_image_link": it.get("additional_image_link") or [],
            "availability": it["availability"],
            "condition": it["condition"],
            "price": it["price"],
            "brand": it["brand"],
            "google_product_category": it["google_product_category"],
            "product_type": it["product_type"],
            "gender": it["gender"],
            "age_group": it["age_group"],
            "color": it.get("color", ""),
            "size": it.get("size", ""),
            "material": it.get("material", ""),
            "collection": it.get("custom_label_0", ""),
            "seller_name": store_name,
            "seller_url": f"https://{shop_domain}",
            "return_policy": f"https://{shop_domain}/policies/refund-policy",
            "shipping_policy": f"https://{shop_domain}/policies/shipping-policy",
        }
        if it.get("sale_price"):
            rec["sale_price"] = it["sale_price"]
        if it.get("gtin"):
            rec["gtin"] = it["gtin"]
        products_out.append(rec)

    payload = {
        "spec": "OpenAI / Agentic Commerce Product Feed v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "merchant": {"name": store_name, "domain": f"https://{shop_domain}"},
        "market": (meta or {}).get("market", "EU"),
        "locale": (meta or {}).get("locale", "en"),
        "currency": (meta or {}).get("currency", "EUR"),
        "items_count": len(products_out),
        "products": products_out,
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


# ── Unified Dispatcher + Validators ───────────────────────────────────────────

def render_feed_by_format(
    fmt: str,
    items: List[Dict[str, Any]],
    *,
    store_name: str = FEED_BRAND,
    shop_domain: str = FEED_DOMAIN,
    feed_title: str = "Product Feed",
    locale: str = "en",
    meta: Optional[Dict[str, Any]] = None,
) -> str:
    if fmt == "xml":
        return render_google_rss_xml(items, store_name=store_name, shop_domain=shop_domain, feed_title=feed_title)
    if fmt == "meta_csv":
        return render_meta_catalog_csv(items)
    if fmt == "tiktok_csv":
        return render_tiktok_catalog_csv(items)
    if fmt == "glami_xml":
        return render_glami_xml(items, locale=locale)
    if fmt == "ai_json":
        return render_ai_commerce_json(items, store_name=store_name, shop_domain=shop_domain, meta=meta)
    raise ValueError(f"Unsupported feed format: {fmt}")


def validate_feed_payload(fmt: str, content: str) -> Dict[str, Any]:
    """Run strict schema & quality-control validation for any generated feed."""
    if fmt == "xml":
        return validate_google_merchant_feed(content)

    errors: List[str] = []
    warnings: List[str] = []

    if fmt in ("meta_csv", "tiktok_csv"):
        reader = csv.DictReader(io.StringIO(content))
        rows = list(reader)
        id_col = "sku_id" if fmt == "tiktok_csv" else "id"
        req_cols = [id_col, "title", "description", "availability", "condition", "price", "link", "image_link", "brand"]
        if not reader.fieldnames:
            errors.append("CSV missing header row")
        else:
            for col in req_cols:
                if col not in reader.fieldnames:
                    errors.append(f"CSV missing required column '{col}'")
        seen: Set[str] = set()
        groups: Set[str] = set()
        for idx, r in enumerate(rows, start=1):
            rid = (r.get(id_col) or "").strip()
            if not rid:
                errors.append(f"Row {idx}: missing {id_col}")
            elif rid in seen:
                errors.append(f"Row {idx}: duplicate {id_col} '{rid}'")
            else:
                seen.add(rid)
            for col in req_cols:
                if not (r.get(col) or "").strip():
                    errors.append(f"{rid or idx}: missing required '{col}'")
            if r.get("item_group_id"):
                groups.add(r["item_group_id"])
            for opt_col in ("color", "size", "gender", "age_group"):
                if not (r.get(opt_col) or "").strip():
                    warnings.append(f"{rid or idx}: missing recommended '{opt_col}'")
        return {
            "valid": len(errors) == 0 and len(rows) > 0,
            "items_count": len(rows),
            "product_groups": len(groups),
            "errors": errors[:50],
            "warnings": warnings[:50],
            "warnings_count": len(warnings),
            "spec": "TikTok Catalog CSV Spec" if fmt == "tiktok_csv" else "Meta / Instagram Commerce CSV Spec",
        }

    if fmt == "glami_xml":
        try:
            root = ET.fromstring(content.encode("utf-8"))
        except Exception as e:
            return {"valid": False, "items_count": 0, "errors": [f"XML parse error: {e}"], "warnings": [], "warnings_count": 0}
        if root.tag != "SHOP":
            errors.append("GLAMI root element must be <SHOP>")
        shop_items = root.findall("SHOPITEM")
        seen = set()
        groups = set()
        for idx, node in enumerate(shop_items, start=1):
            iid = (node.findtext("ITEM_ID") or "").strip()
            if not iid:
                errors.append(f"#{idx}: missing ITEM_ID")
            elif iid in seen:
                errors.append(f"{iid}: duplicate ITEM_ID")
            else:
                seen.add(iid)
            for req in ("PRODUCTNAME", "DESCRIPTION", "URL", "IMGURL", "PRICE_VAT", "MANUFACTURER", "CATEGORYTEXT"):
                if not (node.findtext(req) or "").strip():
                    errors.append(f"{iid or idx}: missing <{req}>")
            grp = (node.findtext("ITEMGROUP_ID") or "").strip()
            if grp:
                groups.add(grp)
        return {
            "valid": len(errors) == 0 and len(shop_items) > 0,
            "items_count": len(shop_items),
            "product_groups": len(groups),
            "errors": errors[:50],
            "warnings": warnings[:50],
            "warnings_count": len(warnings),
            "spec": "GLAMI Fashion Marketplace XML (<SHOP>)",
        }

    if fmt == "ai_json":
        try:
            obj = json.loads(content)
        except Exception as e:
            return {"valid": False, "items_count": 0, "errors": [f"JSON parse error: {e}"], "warnings": [], "warnings_count": 0}
        prods = obj.get("products") or []
        if not prods:
            errors.append("AI Commerce JSON contains 0 products")
        groups = {p.get("item_group_id") for p in prods if p.get("item_group_id")}
        return {
            "valid": len(errors) == 0 and len(prods) > 0,
            "items_count": len(prods),
            "product_groups": len(groups),
            "errors": errors[:50],
            "warnings": warnings[:50],
            "warnings_count": len(warnings),
            "spec": "OpenAI / Agentic Commerce Product Feed JSON v1",
        }

    return {"valid": False, "items_count": 0, "errors": [f"Unknown format {fmt}"], "warnings": [], "warnings_count": 0}
