import asyncio
import json
import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

os.environ["SHOPIFY_API_SECRET"] = "test_secret_for_free_upgrades_12345"

import growth_radar  # noqa: E402
import telegram_bot  # noqa: E402


PRODUCTS = [
    {
        "id": 101, "title": "Wide Leg Shorts", "handle": "wide-leg-shorts", "status": "active",
        "product_type": "Shorts", "body_html": "<p>Short</p>",
        "images": [{"src": "https://img/1.jpg"}],
        "variants": [{"price": "49.90"}],
    },
    {
        "id": 102, "title": "Heavyweight Boxy Hoodie", "handle": "heavyweight-boxy-hoodie", "status": "active",
        "product_type": "Hoodie", "body_html": "<p>" + ("Heavyweight cotton streetwear hoodie. " * 6) + " FAQ: How does it fit?</p>",
        "images": [{"src": "https://img/1.jpg"}, {"src": "https://img/2.jpg"}, {"src": "https://img/3.jpg"}],
        "variants": [{"price": "89.00"}],
    },
    {
        "id": 103, "title": "Minimal Cap", "handle": "minimal-cap", "status": "active",
        "product_type": "", "body_html": "",
        "images": [],
        "variants": [{"price": "0.00"}],
    },
]


class FreeUpgradesTests(unittest.TestCase):
    # ── 1. Conversion Leak Radar ────────────────────────────────────────────
    def test_conversion_leak_radar_flags_traffic_with_zero_orders(self):
        ga4_pages = {
            "connected": True,
            "pages": [
                {"path": "/products/wide-leg-shorts", "views": 64, "sessions": 42, "engaged_sessions": 28},
                {"path": "/es/products/wide-leg-shorts", "views": 18, "sessions": 12, "engaged_sessions": 9},
                {"path": "/products/heavyweight-boxy-hoodie", "views": 30, "sessions": 20, "engaged_sessions": 15},
            ],
        }
        orders = [
            {"line_items": [{"product_id": 102, "quantity": 2, "price": "89.00"}]},  # 10% conv -> NOT a leak
        ]
        res = growth_radar.build_conversion_leak_radar(PRODUCTS, orders=orders, ga4_product_pages=ga4_pages)
        self.assertTrue(res["ga4_connected"])
        self.assertEqual(res["leaks_count"], 1)
        leak = res["leaks"][0]
        self.assertEqual(leak["handle"], "wide-leg-shorts")
        self.assertEqual(leak["views"], 82)  # merged /products/ + /es/products/
        self.assertEqual(leak["orders_units_30d"], 0)
        self.assertTrue(any("Descriere prea scurtă" in d for d in leak["diagnostics"]))

    # ── 2. Automated Catalog & Merchant Feed Audit ──────────────────────────
    def test_catalog_audit_detects_gaps_and_feed_warnings(self):
        feed_val = {
            "warnings": ["shopify_101_1: apparel attribute <g:size> missing"],
            "errors": [],
        }
        res = growth_radar.audit_catalog_health(PRODUCTS, feed_validation=feed_val)
        self.assertTrue(res["ok"])
        self.assertEqual(res["active_products"], 3)
        self.assertEqual(res["counts"]["short_descriptions"], 2)
        self.assertEqual(res["counts"]["low_images"], 2)
        self.assertEqual(res["counts"]["missing_product_type"], 1)
        self.assertEqual(res["counts"]["price_anomalies"], 1)
        self.assertEqual(res["counts"]["feed_warnings"], 1)
        self.assertGreaterEqual(res["catalog_health_pct"], 0)
        self.assertLess(res["catalog_health_pct"], 100)

    # ── 4. Direct Telegram Command Controller ───────────────────────────────
    def test_telegram_secret_and_owner_only_dispatch(self):
        tok = "123456:ABC-DEF_bot_token"
        sec = telegram_bot.telegram_webhook_secret(tok)
        self.assertTrue(telegram_bot.verify_telegram_secret(sec, tok))
        self.assertFalse(telegram_bot.verify_telegram_secret("wrong", tok))

        sent = []

        async def fake_send(bot_t, chat_id, text):
            sent.append((chat_id, text))
            return {"ok": True}

        handlers = {"status": AsyncMock(return_value="STATUS OK")}
        settings = {"telegram_bot_token": tok, "telegram_chat_id": "999888"}

        # Unauthorized chat is strictly ignored
        r_unauth = asyncio.run(telegram_bot.handle_telegram_update(
            {"message": {"chat": {"id": 111222}, "text": "/status"}},
            settings=settings, handlers=handlers, send_fn=fake_send,
        ))
        self.assertTrue(r_unauth["ignored"])
        self.assertEqual(sent, [])

        # Authorized owner chat executes /status
        r_ok = asyncio.run(telegram_bot.handle_telegram_update(
            {"message": {"chat": {"id": 999888}, "text": "/status"}},
            settings=settings, handlers=handlers, send_fn=fake_send,
        ))
        self.assertTrue(r_ok["sent"])
        self.assertEqual(sent[0], ("999888", "STATUS OK"))

    # ── 5. Weekly Content & Drop Planner ────────────────────────────────────
    def test_weekly_content_plan_uses_real_data_and_brand_rules(self):
        gsc = {
            "connected": True,
            "opportunity_queries": [{"query": "short de pernera ancha", "position": 9.9, "impressions": 900}],
            "top_queries": [],
        }
        ga4 = {"connected": True, "pages": [{"path": "/products/heavyweight-boxy-hoodie", "views": 50}]}
        plan = asyncio.run(growth_radar.build_weekly_content_plan(PRODUCTS, gsc_report=gsc, ga4_product_pages=ga4))
        self.assertTrue(plan["ok"])
        self.assertEqual(len(plan["posts"]), 3)
        blob = json.dumps(plan, ensure_ascii=False).lower()
        self.assertIn("designed in spain", blob)
        self.assertNotIn("unisex", blob)
        self.assertNotIn("atelier", blob)
        self.assertNotIn("bucharest", blob)

    # ── 6. 100% Free Live Trends (Mocked HTTP) ──────────────────────────────
    def test_free_live_trends_parses_rss_and_suggest(self):
        class FakeResp:
            def __init__(self, status_code, text="", json_data=None):
                self.status_code = status_code
                self.text = text
                self._j = json_data

            def json(self):
                return self._j

        rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <rss><channel>
          <item><title>Streetwear Zara Drop</title><pubDate>Sun, 13 Dec 2026</pubDate></item>
          <item><title>Liga Football</title><pubDate>Sun, 13 Dec 2026</pubDate></item>
        </channel></rss>"""

        async def fake_get(self, url, *a, **kw):
            if "trends.google.com" in url:
                return FakeResp(200, text=rss_xml)
            return FakeResp(200, json_data=["heavyweight hoodie", ["heavyweight hoodie spain", "heavyweight hoodie boxy"]])

        with patch("httpx.AsyncClient.get", new=fake_get):
            res = asyncio.run(growth_radar.fetch_free_live_trends(seeds=[("heavyweight hoodie", "en")], geos=("ES",)))
        self.assertTrue(res["ok"])
        self.assertEqual(len(res["trends_by_geo"]["ES"]), 2)
        self.assertTrue(res["trends_by_geo"]["ES"][0]["fashion_related"])
        self.assertEqual(res["streetwear_autocomplete"][0]["suggestions"][0], "heavyweight hoodie spain")


if __name__ == "__main__":
    unittest.main()
