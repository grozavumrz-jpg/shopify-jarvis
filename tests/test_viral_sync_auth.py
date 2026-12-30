"""Regression: restricted credential cannot grant broader Jarvis authority."""
import os
import sys
import unittest
from unittest.mock import patch
from tests.auth_helpers import AUTH_HEADERS
from starlette.testclient import TestClient
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'backend'))
import main

SCOPED = "test-viral-sync-" + "x" * 32


class ViralSyncAuthTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)
        self.old_handles = list(main._VIRAL_WINNER_HANDLES)
        self.old_cache = dict(main._PAYLOAD_CACHE)
        self.addCleanup(self.restore)
        main._VIRAL_WINNER_HANDLES = []
        main._PAYLOAD_CACHE.clear()

    def restore(self):
        main._VIRAL_WINNER_HANDLES = self.old_handles
        main._PAYLOAD_CACHE.clear()
        main._PAYLOAD_CACHE.update(self.old_cache)

    def test_unauthorized_requests_cannot_read_or_change_labels(self):
        with patch.dict(os.environ, {"JARVIS_VIRAL_SYNC_KEY": SCOPED}):
            for headers in ({}, {"X-Jarvis-Viral-Key": "wrong"}):
                self.assertEqual(self.client.get("/api/feeds/viral-winners", headers=headers).status_code, 401)
                self.assertEqual(self.client.post("/api/feeds/viral-winners", headers=headers,
                                                json={"handles": ["x"]}).status_code, 401)
            self.assertEqual(main._VIRAL_WINNER_HANDLES, [])

    def test_scoped_key_updates_only_viral_endpoint_and_marks_cache_stale(self):
        key = (main.default_shop(), "test")
        main._PAYLOAD_CACHE[key] = {"fresh": True}
        with patch.dict(os.environ, {"JARVIS_VIRAL_SYNC_KEY": SCOPED}):
            headers = {"X-Jarvis-Viral-Key": SCOPED}
            self.assertEqual(self.client.get("/api/agent/memory", headers=headers).status_code, 401)
            response = self.client.post("/api/feeds/viral-winners", headers=headers,
                                        json={"handles": ["urban-hoodie"]})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["handles"], ["urban-hoodie"])
            self.assertFalse(main._PAYLOAD_CACHE[key]["fresh"])
            self.assertEqual(self.client.get("/api/feeds/viral-winners", headers=headers).json()["handles"], ["urban-hoodie"])

    def test_existing_owner_key_remains_valid_and_missing_scoped_key_fails(self):
        with patch.dict(os.environ, {"JARVIS_VIRAL_SYNC_KEY": ""}):
            self.assertEqual(self.client.get("/api/feeds/viral-winners", headers={"X-Jarvis-Viral-Key": SCOPED}).status_code, 401)
            self.assertEqual(self.client.post("/api/feeds/viral-winners", headers=AUTH_HEADERS,
                                             json={"handles": ["urban-hoodie"]}).status_code, 200)
