"""Feed IDs, titles, caching and resilience of the multi-channel feed engine."""
import asyncio
import os
import sys
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import main  # noqa: E402
from multi_channel_feed_engine import (  # noqa: E402
    build_localized_feed_items, render_feed_by_format, validate_feed_payload,
)

G = "{http://base.google.com/ns/1.0}"
SHOP = "feed-test.myshopify.com"


def product(pid, n, title="Heavy Tee"):
    return {
        "id": pid, "title": title, "handle": f"p-{pid}", "status": "active", "published_at": "2026-01-01",
        "body_html": "<p>Cotton tee & more\x0b</p>", "product_type": "T-Shirts", "tags": "men",
        "options": [{"name": "Color", "position": 1}, {"name": "Size", "position": 2}],
        "images": [{"id": 1, "src": "https://cdn.shopify.com/a.jpg"}],
        "variants": [
            {"id": pid * 100 + i, "price": "39.00", "option1": "Black", "option2": s, "title": f"Black / {s}"}
            for i, s in enumerate(["S", "M", "L"][:n])
        ],
    }


PRODUCTS = [product(111, 3), product(222, 1, "Solo Cap")]


class FeedEngineTests(unittest.TestCase):
    def items(self):
        return build_localized_feed_items(PRODUCTS, market="EU", brand="Grozavu", utm_source="google")[0]

    def test_ids_are_bare_shopify_ids_on_every_channel(self):
        items = self.items()
        self.assertEqual([i["id"] for i in items], ["11100", "11101", "11102", "22200"])
        self.assertEqual({i.get("item_group_id") for i in items}, {"111", None})
        for fmt in ("xml", "meta_csv", "tiktok_csv", "glami_xml", "ai_json"):
            out = render_feed_by_format(fmt, items)
            self.assertNotIn("shopify_1", out, fmt)
            self.assertTrue(validate_feed_payload(fmt, out)["valid"], fmt)

    def test_xml_title_carries_brand_once_and_stays_within_limit(self):
        items = self.items()
        items[1]["title"] = "Grozavu Tee"
        items[2]["title"] = "x" * 150
        titles = [n.text for n in ET.fromstring(render_feed_by_format("xml", items).encode()).iter(f"{G}title")]
        self.assertEqual(titles[0], "Heavy Tee - Black / S | Grozavu")
        self.assertEqual(titles[1], "Grozavu Tee")
        self.assertEqual(titles[2], "x" * 150)

    def test_glami_size_rules(self):
        root = ET.fromstring(render_feed_by_format("glami_xml", self.items(), locale="ro").encode())
        node = root.find("SHOPITEM")
        params = {p.findtext("PARAM_NAME"): p.findtext("VAL") for p in node.findall("PARAM")}
        self.assertEqual((params["size"], params["size_system"]), ("S", "INT"))
        self.assertEqual(node.findtext("PRODUCTNAME"), "Heavy Tee - Black")
        self.assertIn(node.findtext("CATEGORYTEXT").split(" | ")[0], ("Bărbați", "Femei", "Copii"))


class FeedCacheTests(unittest.TestCase):
    PARAMS = dict(shop=SHOP, fmt="xml", feed_title="T", market="EU")

    def setUp(self):
        main._PAYLOAD_CACHE.clear()
        main._FEED_CACHE.pop(SHOP, None)

    def test_parallel_requests_build_once_and_never_overlap(self):
        running = peak = calls = 0

        async def build(**kw):
            nonlocal running, peak, calls
            calls += 1
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1
            return "<x/>" + kw["market"], {"items_count": 1}, [], None

        async def go():
            jobs = [main._generate_channel_feed(**{**self.PARAMS, "market": m}) for m in ("EU", "ES", "RO") * 4]
            return await asyncio.gather(*jobs)

        with patch.object(main, "_build_channel_feed", build):
            res = asyncio.run(go())
        self.assertEqual((calls, peak), (3, 1))
        self.assertEqual({r[0] for r in res}, {"<x/>EU", "<x/>ES", "<x/>RO"})

    def test_webhook_refreshes_and_failure_serves_last_good_copy(self):
        load = AsyncMock(side_effect=[(PRODUCTS, None), (None, "down"), (PRODUCTS[:1], None)])
        with patch.object(main, "load_feed_products", load):
            first = asyncio.run(main._generate_channel_feed(**self.PARAMS))[0]
            main._invalidate_feed_caches(SHOP)
            self.assertEqual(asyncio.run(main._generate_channel_feed(**self.PARAMS))[0], first)
            third = asyncio.run(main._generate_channel_feed(**self.PARAMS))[0]
        self.assertIn("22200", first)
        self.assertNotIn("22200", third)

    def test_eur_price_is_never_labelled_as_another_currency(self):
        params = {**self.PARAMS, "market": "UK"}
        with patch.object(main, "load_feed_products", AsyncMock(return_value=(PRODUCTS, None))), \
                patch.object(main, "_load_pricing_cached", AsyncMock(side_effect=[{}, {"11100": {"price": "33", "currency": "GBP"}}])):
            self.assertIn("GBP", asyncio.run(main._generate_channel_feed(**params))[3])
            payload = asyncio.run(main._generate_channel_feed(**params))[0]
        self.assertIn("33.00 GBP", payload)
        self.assertNotIn("39.00", payload)

    def test_error_without_a_previous_copy_is_reported(self):
        with patch.object(main, "load_feed_products", AsyncMock(return_value=(None, "down"))):
            payload, _, _, err = asyncio.run(main._generate_channel_feed(**self.PARAMS))
        self.assertIsNone(payload)
        self.assertEqual(err, "down")


if __name__ == "__main__":
    unittest.main()
