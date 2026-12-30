"""Regression tests for the narrowly reviewed Google Shopping catalog changes."""
import asyncio
import os
import sys
import unittest
import xml.etree.ElementTree as ET
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'backend'))
from google_shopping_overrides import apply_google_shopping_overrides
from multi_channel_feed_engine import render_feed_by_format, G_NS, validate_feed_payload


def urban(desc, **extra):
    return {"item_group_id": "16079822848331", "id": "58828240027979", "description": desc,
            "material": "Recycled Polyester", "color": "Black", "price": "79.00 EUR",
            "title": "Urban Hoodie M", "availability": "in_stock", "condition": "new", "brand": "Grozavu",
            "link": "https://maisongrozavu.com/es/products/urban-hoodie?variant=58828240027979",
            "image_link": "https://cdn.shopify.com/image.jpg", **extra}


class GoogleShoppingOverridesTests(unittest.TestCase):
    def test_exact_approved_fields_and_color(self):
        black = urban('340 g/m². 80 % algodón, 20 % poliéster reciclado')
        white = {**black, 'id': '58828240191819', 'color': 'White'}
        unrelated = {**black, 'id': 'invalid'}
        before = black.copy()
        out = apply_google_shopping_overrides([black, white, unrelated], market='ES', locale='es')
        self.assertEqual(black, before)
        self.assertEqual(out[0]['material'], '80 % algodón/20 % poliéster reciclado')
        self.assertTrue(out[0]['description'].endswith('Color: negro.'))
        self.assertTrue(out[1]['description'].endswith('Color: blanco.'))
        self.assertEqual(unrelated, out[2])
        self.assertEqual({k for k in black if black[k] != out[0][k]}, {'material', 'description'})
        xml = render_feed_by_format('xml', out[:2])
        self.assertTrue(validate_feed_payload('xml', xml)['valid'])
        item = ET.fromstring(xml).find('./channel/item')
        self.assertEqual(item.findtext(f'{{{G_NS}}}material'), out[0]['material'])

    def test_material_only_in_en_ro(self):
        for market, locale, desc, mat in (
            ('EU','en','340 g/m², 80% cotton, 20% recycled polyester', '80% Cotton/20% Recycled Polyester'),
            ('RO','ro','340 g/m², 80% bumbac, 20% poliester reciclat', '80% bumbac/20% poliester reciclat')):
            item = urban(desc)
            result = apply_google_shopping_overrides([item], market=market, locale=locale)[0]
            self.assertEqual(result['description'], desc)
            self.assertEqual(result['material'], mat)

    def test_changed_source_and_unapproved_market_are_not_overwritten(self):
        for desc in ('340 g/m², 70 % algodón, 30 % poliéster reciclado',
                     '300 g/m², 80 % algodón, 20 % poliéster reciclado'):
            item = urban(desc)
            self.assertEqual([item], apply_google_shopping_overrides([item], market='ES', locale='es'))
        source = urban('340 g/m², 80 % algodón, 20 % poliéster reciclado')
        self.assertEqual([source], apply_google_shopping_overrides([source], market='ES', locale='fr'))
        self.assertEqual([source], apply_google_shopping_overrides([source], market='FR', locale='fr'))

    def test_other_two_styles_and_sculpted(self):
        data = [
            urban('330 g/m², 90 % algodón, 10 % elastano', item_group_id='16069461147979', id='58776499192139', color='Black/Pink', material='Cotton-Elastane'),
            urban('200 g/m², 100 % algodón peinado hilado en anillos', item_group_id='15957880635723', id='58277695750475', color='French Navy', material='Combed Ring-Spun Cotton'),
            urban('500 g/m², 80 % algodón peinado hilado en anillos, 20 % poliéster reciclado', item_group_id='16055034708299', id='58716282224971', color='Black'),
        ]
        result = apply_google_shopping_overrides(data, market='ES', locale='es')
        self.assertIn('estampado de humo magenta', result[0]['description'])
        self.assertEqual(result[0]['material'], data[0]['material'])
        self.assertTrue(result[1]['description'].endswith('Color: azul marino.'))
        self.assertEqual(result[1]['material'], data[1]['material'])
        self.assertIn('500 g/m²', result[2]['description'])
        self.assertEqual(result[2]['material'], '80 % algodón/20 % poliéster reciclado')


class GoogleShoppingRouteTests(unittest.TestCase):
    def test_build_pipeline_only_changes_explicit_google_feed(self):
        import main
        sample = urban('340 g/m², 80 % algodón, 20 % poliéster reciclado')
        async def run(approved):
            with patch.object(main, 'load_feed_products', AsyncMock(return_value=([{}], None))), \
                    patch.object(main, '_load_translations_cached', AsyncMock(return_value={'x': {'title': 'x'}})), \
                    patch.object(main, '_load_pricing_cached', AsyncMock(return_value={})), \
                    patch.object(main, '_load_location_inventory_cached', AsyncMock(return_value=None)), \
                    patch.object(main.db, 'get_visual_colors_map', return_value={}), \
                    patch.object(main, 'build_localized_feed_items', return_value=([sample], [], {'items_count': 1})):
                payload, _, _, err = await main._build_channel_feed(
                    shop='test.myshopify.com', fmt='xml', feed_title='Fixture',
                    market='ES', locale='es', google_shopping_catalog=approved)
                self.assertIsNone(err)
                return ET.fromstring(payload).find('./channel/item')
        original = asyncio.run(run(False))
        changed = asyncio.run(run(True))
        self.assertEqual(original.findtext(f'{{{G_NS}}}material'), 'Recycled Polyester')
        self.assertEqual(changed.findtext(f'{{{G_NS}}}material'), '80 % algodón/20 % poliéster reciclado')
        self.assertTrue(changed.findtext(f'{{{G_NS}}}description').endswith('Color: negro.'))
        self.assertEqual(original.findtext(f'{{{G_NS}}}price'), changed.findtext(f'{{{G_NS}}}price'))


if __name__ == '__main__':
    unittest.main()
