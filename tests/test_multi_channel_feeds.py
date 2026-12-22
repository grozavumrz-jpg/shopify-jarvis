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
    _glami_size,    build_localized_feed_items, render_feed_by_format, validate_feed_payload,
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

    def glami(self, *products):
        items = build_localized_feed_items(list(products), market="EU", brand="Grozavu")[0]
        return ET.fromstring(render_feed_by_format("glami_xml", items, locale="ro").encode()).findall("SHOPITEM")

    @staticmethod
    def params(node):
        return {p.findtext("PARAM_NAME"): p.findtext("VAL") for p in node.findall("PARAM")}

    def test_glami_size_url_and_category_rules(self):
        nodes = self.glami(product(111, 3))
        self.assertEqual([self.params(n)["size"] for n in nodes], ["S", "M", "L"])
        self.assertEqual(self.params(nodes[0])["size_system"], "INT")
        self.assertEqual(nodes[0].findtext("PRODUCTNAME"), "Heavy Tee - Black")
        self.assertEqual(nodes[0].findtext("CATEGORYTEXT"),
                         "Îmbrăcăminte și încălțăminte bărbați | Îmbrăcăminte bărbați | Tricouri și maiouri bărbați | Tricouri bărbați")
        self.assertEqual(len({n.findtext("URL") for n in nodes}), 1)
        self.assertEqual(len({n.findtext("URL_SIZE") for n in nodes}), 3)

    def test_capsule_tag_is_not_a_cap(self):
        for title, ptype, want in (("Imperial Hoodie", "Hoodie", "Shirts & Tops"), ("Monaco Bomber Jacket", "Jacket", "Coats & Jackets"),
                                   ("Low Profile", "Cap", "Hats"), ("Club Stripe High-Top", "Sneakers", "Shoes"),
                                   ("Hare Slides", "Slides", "Shoes"), ("Mesh Shorts", "Shorts", "Shorts")):
            p = {**product(5, 2, title), "product_type": ptype, "tags": "Numbered Capsule"}
            cats = {i["google_product_category"].split(" > ")[-1] for i in build_localized_feed_items([p], market="EU")[0]}
            self.assertEqual(cats, {want}, title)

    def test_mens_and_womens_shoes_are_not_duplicates(self):
        shoe = {**product(7, 0, "Slip-On"), "product_type": "Sneakers", "tags": "", "options": [
            {"name": "Style", "position": 1}, {"name": "Color", "position": 2}, {"name": "Size", "position": 3}]}
        shoe["variants"] = [{"id": i, "price": "95", "option1": g, "option2": "Bone", "option3": "EU 38.5", "title": g}
                            for i, g in enumerate(("Men", "Women"), 1)]
        items = build_localized_feed_items([shoe], market="EU")[0]
        self.assertEqual([i["gender"] for i in items], ["male", "female"])
        self.assertEqual([i["title"] for i in items], ["Slip-On - Men / Bone / EU 38.5", "Slip-On - Women / Bone / EU 38.5"])
        nodes = self.glami(shoe)
        self.assertEqual([n.findtext("ITEMGROUP_ID") for n in nodes], ["7-male", "7-female"])
        self.assertEqual([n.findtext("CATEGORYTEXT").split(" | ")[-1] for n in nodes], ["Pantofi sport bărbați", "Pantofi sport femei"])
        self.assertEqual((self.params(nodes[0])["size"], self.params(nodes[0])["size_system"]), ("38.5", "EU"))

    def test_glami_kids_split_sizes_and_wrong_colour_photo(self):
        kid = {**product(8, 0, "Cloud Unicorn Toddler Tee"), "tags": "kids"}
        kid["variants"] = [{"id": i, "price": "20", "option1": c, "option2": "2T", "title": c, "image_id": img}
                           for i, (c, img) in enumerate((("White", 1), ("Pink", None)), 1)]
        items = build_localized_feed_items([kid], market="EU")[0]
        self.assertEqual({i["age_group"] for i in items}, {"toddler"})
        nodes = self.glami(kid, {**product(9, 1, "Turbo Dino Hoodie"), "product_type": "Hoodie", "tags": "kids"})
        self.assertEqual([n.findtext("ITEM_ID") for n in nodes], ["1", "900"])  # Pink has no photo of its own
        self.assertEqual(self.params(nodes[0])["size"], "2 Y")
        self.assertEqual([_glami_size({"size": x, "age_group": "kids"})[0] for x in ("6", "6X", "7", "6-12m", "M")],
                         ["6 Y", "6-7 Y", "7 Y", "6-12 M", "M"])
        self.assertEqual([n.findtext("CATEGORYTEXT").split(" | ")[-1] for n in nodes], ["Tricouri fete", "Hanorace băieți"])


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
