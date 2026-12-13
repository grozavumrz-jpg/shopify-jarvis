import asyncio
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

_TMP_DB = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_TMP_DB.close()
os.environ["JARVIS_SQLITE_PATH"] = _TMP_DB.name
os.environ.pop("DATABASE_URL", None)
os.environ["SHOPIFY_API_SECRET"] = "test_super_secret_key_for_hmac_12345"

import database as db  # noqa: E402
import agent as agent_mod  # noqa: E402
import autonomous_brain as brain  # noqa: E402
from mobile_notifier import MobileNotifier  # noqa: E402


SHOP = "grozavushop.myshopify.com"


class FakeToolbox:
    def __init__(self, verify_after=True, verify_before=False, collections=None):
        self.verify_after = verify_after
        self.verify_before = verify_before
        self.collections = collections or []
        self.prepared = []
        self.executed = []

    async def prepare(self, action, args):
        self.prepared.append((action, args))
        pid = args.get("product") or args.get("collection") or "gid://shopify/Product/101"
        return {
            "action": action,
            "args": args,
            "before": {"title": "Old", "handle": "wide-leg-shorts"},
            "after": {"title": "New", "handle": "wide-leg-shorts"},
            "title": f"Actualizez {action} ({pid})",
            "rows": [{"field": "SEO / Descriere", "before": "scurt", "after": "nou"}],
            "warnings": [],
            "target": {"type": "product", "id": pid, "label": "Wide Leg Shorts", "handle": "wide-leg-shorts"},
        }

    async def list_collections(self):
        return {"collections": self.collections}

    async def get_product(self, gid):
        return {"id": gid, "collections": []}

    async def verify(self, rec, want_after=True):
        if want_after:
            return self.verify_after, "ok" if self.verify_after else "mismatch"
        return self.verify_before, "before_ok" if self.verify_before else "before_mismatch"

    async def execute(self, rec):
        self.executed.append(rec["id"])
        return {"ok": True}


class FakeNotifier:
    def __init__(self):
        self.sent = []

    async def notify_merchant(self, event_type, data, settings):
        self.sent.append((event_type, data))
        return {"ok": True, "dispatched": True}


class AutonomousBrainTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()

    def setUp(self):
        db.purge_shop(SHOP)

    # ── Upgrade 6: Stuck executing recovery ─────────────────────────────────
    def test_recover_stuck_executing_already_applied(self):
        old_ts = (datetime.now(timezone.utc) - timedelta(minutes=12)).isoformat()
        rec = {
            "id": "act_stuck_1", "shop": SHOP, "status": "executing", "action": "update_product",
            "args": {"product": "gid://shopify/Product/1"}, "before": {}, "after": {},
            "title": "Test", "rows": [], "warnings": [], "target": {},
            "created_at": old_ts, "executing_started_at": old_ts,
        }
        db.save_agent_action(SHOP, rec)
        tb = FakeToolbox(verify_after=True, verify_before=False)
        res = asyncio.run(agent_mod.recover_stuck_executing(tb, SHOP))
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["status"], "executed")
        saved = db.get_agent_action(SHOP, "act_stuck_1")
        self.assertEqual(saved["status"], "executed")

    def test_recover_stuck_executing_not_applied_reverts_to_proposed(self):
        old_ts = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
        rec = {
            "id": "act_stuck_2", "shop": SHOP, "status": "executing", "action": "update_product",
            "args": {"product": "gid://shopify/Product/2"}, "before": {}, "after": {},
            "title": "Test 2", "rows": [], "warnings": [], "target": {},
            "created_at": old_ts, "executing_started_at": old_ts,
        }
        db.save_agent_action(SHOP, rec)
        tb = FakeToolbox(verify_after=False, verify_before=True)
        res = asyncio.run(agent_mod.recover_stuck_executing(tb, SHOP))
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["status"], "proposed")
        self.assertTrue(res[0]["can_approve"])

    def test_fresh_executing_is_not_touched(self):
        now_ts = datetime.now(timezone.utc).isoformat()
        rec = {
            "id": "act_fresh", "shop": SHOP, "status": "executing", "action": "update_product",
            "args": {}, "before": {}, "after": {}, "title": "Fresh", "rows": [], "warnings": [], "target": {},
            "created_at": now_ts, "executing_started_at": now_ts,
        }
        db.save_agent_action(SHOP, rec)
        tb = FakeToolbox(verify_after=True)
        res = asyncio.run(agent_mod.recover_stuck_executing(tb, SHOP))
        self.assertEqual(res, [])
        self.assertEqual(db.get_agent_action(SHOP, "act_fresh")["status"], "executing")

    # ── Upgrade 3: Long-term memory & rejection learning ────────────────────
    def test_memory_crud_and_system_prompt_injection(self):
        m1 = db.save_memory(SHOP, "preference", "Nu propune reduceri peste 15%", source="owner")
        m2 = db.save_memory(SHOP, "preference", "nu propune reduceri peste 15%", source="owner")
        self.assertEqual(m1["id"], m2["id"])  # deduplicated
        mems = db.list_memories(SHOP)
        self.assertEqual(len(mems), 1)
        prompt = agent_mod.system_instruction("Grozavu", "ro", "snapshot", memories=mems)
        self.assertIn("Nu propune reduceri peste 15%", prompt)
        self.assertTrue(db.delete_memory(SHOP, m1["id"]))
        self.assertEqual(db.list_memories(SHOP), [])

    def test_reject_action_with_reason_records_memory(self):
        rec = {
            "id": "act_rej_1", "shop": SHOP, "status": "proposed", "action": "change_prices",
            "args": {}, "before": {}, "after": {}, "title": "Reducere Hoodie 25%",
            "rows": [], "warnings": [], "target": {},
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        db.save_agent_action(SHOP, rec)
        pub = asyncio.run(agent_mod.reject_action(SHOP, "act_rej_1", reason="Prea mare reducerea"))
        self.assertEqual(pub["status"], "rejected")
        self.assertEqual(pub["reject_reason"], "Prea mare reducerea")
        mems = db.list_memories(SHOP, category="rejection")
        self.assertEqual(len(mems), 1)
        self.assertIn("Prea mare reducerea", mems[0]["content"])

    # ── Upgrade 1: Proactive daily agent ────────────────────────────────────
    def test_proactive_scan_only_proposes_never_executes(self):
        products = [
            {"id": 101, "title": "Wide Leg Shorts", "handle": "wide-leg-shorts", "status": "active",
             "product_type": "Shorts", "body_html": "<p>Short</p>", "variants": [{"price": "49.90"}]},
            {"id": 102, "title": "Heavyweight Hoodie", "handle": "heavyweight-hoodie", "status": "active",
             "product_type": "Hoodie", "body_html": "<p>Too short</p>", "variants": [{"price": "79.00"}]},
        ]
        gsc = {
            "connected": True,
            "opportunity_queries": [
                {"query": "short de pernera ancha para mujer", "clicks": 3, "impressions": 900, "ctr": 0.33, "position": 9.9}
            ],
            "top_queries": [],
        }
        tb = FakeToolbox(collections=[{"id": "gid://shopify/Collection/1", "title": "Hoodies", "manual": True}])
        notifier = FakeNotifier()
        res = asyncio.run(brain.run_proactive_scan(
            toolbox=tb, shop=SHOP, products=products, gsc_report=gsc,
            mobile_notifier=notifier, shop_settings={"notify_telegram": True},
            app_url="https://shopify-jarvis.onrender.com",
        ))
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["created_count"], 2)
        self.assertEqual(tb.executed, [])  # NEVER auto-executes!
        for p in res["proposals"]:
            self.assertEqual(p["status"], "proposed")
            blob = json.dumps(p, ensure_ascii=False).lower()
            self.assertNotIn("unisex", blob)
            self.assertNotIn("atelier", blob)
        self.assertGreaterEqual(len(notifier.sent), 1)
        self.assertIn("/m/approve/", notifier.sent[0][1]["approval_url"])

        # Second run skips already-proposed targets (no spam!)
        res2 = asyncio.run(brain.run_proactive_scan(toolbox=tb, shop=SHOP, products=products, gsc_report=gsc))
        self.assertEqual(res2["created_count"], 0)

    # ── Upgrade 2: 14-day Outcome Measurement ───────────────────────────────
    def test_outcome_measurement_detects_improvement_and_saves_learning(self):
        exec_dt = datetime.now(timezone.utc) - timedelta(days=16)
        rec = {
            "id": "act_out_1", "shop": SHOP, "status": "executed", "action": "update_product",
            "args": {"product": "gid://shopify/Product/101"},
            "before": {"handle": "wide-leg-shorts"}, "after": {"handle": "wide-leg-shorts"},
            "title": "Optimizare SEO Wide Leg Shorts", "rows": [], "warnings": [],
            "target": {"type": "product", "id": "gid://shopify/Product/101", "handle": "wide-leg-shorts"},
            "created_at": exec_dt.isoformat(), "executed_at": exec_dt.isoformat(),
            "baseline_metrics": {"shopify_before": {"orders": 1, "units": 1, "revenue_eur": 49.90}},
        }
        db.save_agent_action(SHOP, rec)
        orders = [
            {"created_at": (exec_dt + timedelta(days=3)).isoformat(),
             "line_items": [{"product_id": 101, "quantity": 2, "price": "49.90"}]},
            {"created_at": (exec_dt + timedelta(days=8)).isoformat(),
             "line_items": [{"product_id": 101, "quantity": 1, "price": "49.90"}]},
        ]
        res = brain.measure_action_outcomes(SHOP, orders=orders)
        self.assertEqual(res["newly_measured"], 1)
        outcome = res["outcomes"][0]["outcome"]
        self.assertEqual(outcome["verdict"], "improved")
        self.assertAlmostEqual(outcome["delta_revenue_eur"], 99.80, places=2)
        learnings = db.list_memories(SHOP, category="learning")
        self.assertEqual(len(learnings), 1)
        self.assertIn("A funcționat", learnings[0]["content"])

    # ── Upgrade 4: Mobile approval HMAC tokens & HTML ───────────────────────
    def test_mobile_token_sign_verify_and_tamper_resistance(self):
        tok = brain.sign_mobile_token(SHOP, "act_mobile_1", ttl_seconds=3600)
        self.assertIsNotNone(tok)
        ok = brain.verify_mobile_token(tok, expected_action_id="act_mobile_1")
        self.assertEqual(ok["shop"], SHOP)
        self.assertIsNone(brain.verify_mobile_token(tok, expected_action_id="other_id"))
        self.assertIsNone(brain.verify_mobile_token(tok + "x", expected_action_id="act_mobile_1"))

        page = brain.render_mobile_approval_page(
            {"id": "act_mobile_1", "title": "Test", "status": "proposed", "can_approve": True,
             "rows": [{"field": "Titlu", "before": "A", "after": "B"}]},
            tok,
        )
        self.assertIn('method="POST"', page)
        self.assertIn("Aprobă și aplică în Shopify", page)

    def test_mobile_endpoint_post_without_multipart(self):
        from fastapi.testclient import TestClient
        import main as main_mod
        rec = {
            "id": "act_mobile_post", "shop": SHOP, "status": "proposed", "action": "change_prices",
            "args": {}, "before": {}, "after": {}, "title": "Reducere Test",
            "rows": [], "warnings": [], "target": {},
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        db.save_agent_action(SHOP, rec)
        tok = brain.sign_mobile_token(SHOP, "act_mobile_post", ttl_seconds=3600)
        client = TestClient(main_mod.app)
        g = client.get(f"/m/approve/act_mobile_post?t={tok}")
        self.assertEqual(g.status_code, 200)
        self.assertEqual(db.get_agent_action(SHOP, "act_mobile_post")["status"], "proposed")
        p = client.post("/m/approve/act_mobile_post", data={"t": tok, "decision": "reject", "reason": "Nu acum"})
        self.assertEqual(p.status_code, 200)
        self.assertEqual(db.get_agent_action(SHOP, "act_mobile_post")["status"], "rejected")

    # ── Upgrade 5: Monday Weekly Executive Briefing & Notifier formats ──────
    def test_monday_briefing_and_notifier_formatting(self):
        monday_morning = datetime(2026, 11, 23, 8, 30, tzinfo=timezone.utc)  # 09:30 Madrid (Monday)
        self.assertTrue(brain.is_monday_briefing_window(monday_morning))
        tuesday = datetime(2026, 11, 24, 8, 30, tzinfo=timezone.utc)
        self.assertFalse(brain.is_monday_briefing_window(tuesday))

        report = brain.build_monday_briefing(
            shop=SHOP,
            snapshot={"connected": True, "orders_30d": 5, "revenue_30d": 320.0, "currency": "EUR", "abandoned_checkouts_7d": 2},
            traffic_report={"search_console": {"connected": True, "summary": {"clicks": 173, "impressions": 16823, "avg_position": 13.8}}},
            ab_report={"experiments": {"cart_stage1": {"winner": "B", "note": "96% certitudine"}}},
            actions=[],
            app_url="https://shopify-jarvis.onrender.com",
            now=monday_morning,
        )
        self.assertEqual(report["week_key"], "2026-W48")
        latest = db.get_latest_weekly_briefing(SHOP)
        self.assertEqual(latest["week_key"], "2026-W48")

        mn = MobileNotifier()
        tg_prop = mn.format_telegram_message("agent_proposal", {"title": "Test <x>", "approval_url": "https://example.com/m/approve/1?t=abc"})
        self.assertIn("Aprobă sau Respinge de pe telefon", tg_prop)
        tg_wb = mn.format_telegram_message("weekly_monday_briefing", report)
        self.assertIn("2026-W48", tg_wb)
        dc_wb = mn.format_discord_embed("weekly_monday_briefing", report)
        self.assertIn("2026-W48", dc_wb["title"])


if __name__ == "__main__":
    unittest.main()
