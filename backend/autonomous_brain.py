"""
backend/autonomous_brain.py
Autonomous intelligence upgrades for Jarvis for Shopify (maisongrozavu.com):

  1. Proactive Daily Agent (`run_proactive_scan`):
     Scans real active Shopify products, real Google Search Console queries, and owner
     memory to propose up to 3 high-impact improvements per day (short descriptions
     needing AEO, low-CTR SEO titles, products missing a manual collection).
     SAFETY: ONLY creates 'proposed' cards via AgentToolbox.prepare(). NEVER writes
     to Shopify automatically.

  2. Outcome Measurement (`capture_action_baseline` + `measure_action_outcomes`):
     Captures pre-change baseline (14d product orders/revenue + GSC page metrics) on
     approval, and after 14 days compares before vs after. Records honest verdicts
     ('improved' | 'flat' | 'declined' | 'insufficient_data') and writes clear
     learnings to `jarvis_memory`.

  3. Mobile Approval Links (`sign_mobile_token`, `verify_mobile_token`,
     `create_mobile_approval_url`, `render_mobile_approval_page`):
     HMAC-SHA256 signed, 24h-expiring links for Telegram/Discord notifications.
     GET only displays the diff card (immune to chat link-preview bots); POST executes
     approve or reject with optional reason.

  4. Monday Weekly Executive Briefing (`build_monday_briefing`):
     Structured Monday report combining real Shopify KPIs, GSC/GA4 qualified traffic,
     A/B email experiment learnings, 14-day action outcomes, and top 3 pending proposals.
"""

import base64
import hashlib
import hmac
import html as html_lib
import json
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

try:
    import database as db
    from agent_tools import AgentError, AgentToolbox
    from growth_studio import BRAND, DOMAIN, _match_products_for_keyword, _sanitize_brand_copy
except ImportError:  # pragma: no cover
    from backend import database as db
    from backend.agent_tools import AgentError, AgentToolbox
    from backend.growth_studio import BRAND, DOMAIN, _match_products_for_keyword, _sanitize_brand_copy

MADRID = ZoneInfo("Europe/Madrid")
MOBILE_TOKEN_TTL_SECONDS = 24 * 3600
MAX_PROACTIVE_PROPOSALS_PER_RUN = 3
OUTCOME_WINDOW_DAYS = 14


def _plain(text: Any) -> str:
    s = re.sub(r"<[^>]+>", " ", str(text or ""))
    return re.sub(r"\s+", " ", html_lib.unescape(s)).strip()


def _parse_iso_utc(val: Any) -> Optional[datetime]:
    if not val:
        return None
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def _gid_product(pid: Any) -> str:
    s = str(pid or "").strip()
    if s.startswith("gid://"):
        return s
    digits = re.sub(r"\D", "", s)
    return f"gid://shopify/Product/{digits}" if digits else s


def _legacy_id(val: Any) -> str:
    s = str(val or "").strip()
    return s.rsplit("/", 1)[-1] if "/" in s else s


# ── 3. Mobile Approval Links (HMAC-SHA256, 2-step GET/POST) ──────────────────

def _signing_secret() -> bytes:
    secret = (
        os.getenv("SHOPIFY_API_SECRET")
        or os.getenv("JARVIS_ADMIN_KEY")
        or os.getenv("APP_SECRET")
        or ""
    ).strip()
    return secret.encode("utf-8")


def sign_mobile_token(shop: str, action_id: str, ttl_seconds: int = MOBILE_TOKEN_TTL_SECONDS) -> Optional[str]:
    """Create a compact URL-safe HMAC-SHA256 token bound to (shop, action_id, exp)."""
    secret = _signing_secret()
    if len(secret) < 8 or not shop or not action_id:
        return None
    exp = int(time.time()) + max(60, int(ttl_seconds))
    payload = json.dumps({"s": shop, "a": str(action_id), "e": exp}, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")
    sig = hmac.new(secret, b64.encode("ascii"), hashlib.sha256).digest()
    b64_sig = base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")
    return f"{b64}.{b64_sig}"


def verify_mobile_token(token: str, expected_action_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Verify HMAC signature and expiry. Returns {'shop', 'action_id', 'exp'} or None."""
    secret = _signing_secret()
    if len(secret) < 8 or not token or "." not in str(token):
        return None
    parts = str(token).strip().split(".", 1)
    if len(parts) != 2:
        return None
    b64, b64_sig = parts
    expected_sig = base64.urlsafe_b64encode(
        hmac.new(secret, b64.encode("ascii"), hashlib.sha256).digest()
    ).decode("ascii").rstrip("=")
    if not hmac.compare_digest(b64_sig, expected_sig):
        return None
    try:
        pad = "=" * (-len(b64) % 4)
        data = json.loads(base64.urlsafe_b64decode((b64 + pad).encode("ascii")).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    shop = str(data.get("s") or "").strip()
    action_id = str(data.get("a") or "").strip()
    exp = int(data.get("e") or 0)
    if not shop or not action_id or exp < int(time.time()):
        return None
    if expected_action_id and action_id != str(expected_action_id):
        return None
    return {"shop": shop, "action_id": action_id, "exp": exp}


def create_mobile_approval_url(shop: str, action_id: str, app_url: str) -> Optional[str]:
    tok = sign_mobile_token(shop, action_id)
    if not tok or not app_url:
        return None
    base = app_url.rstrip("/")
    return f"{base}/m/approve/{action_id}?t={tok}"


def render_mobile_approval_page(action: Dict[str, Any], token: str,
                                result_banner: Optional[str] = None,
                                is_error: bool = False) -> str:
    """Render a clean, touch-friendly mobile HTML page for reviewing/approving one action."""
    title = html_lib.escape(str(action.get("title") or "Propunere Jarvis"))
    status = str(action.get("status") or "proposed")
    action_id = html_lib.escape(str(action.get("id") or ""))
    esc_token = html_lib.escape(token or "")
    can_act = bool(action.get("can_approve")) and status == "proposed"

    rows_html = []
    for r in action.get("rows") or []:
        f = html_lib.escape(str(r.get("field") or ""))
        b = html_lib.escape(str(r.get("before") or "—"))
        a = html_lib.escape(str(r.get("after") or "—"))
        rows_html.append(
            f"<tr><td class='f'>{f}</td><td class='b'>{b}</td><td class='a'>{a}</td></tr>"
        )
    table_block = (
        "<table><thead><tr><th>Ce</th><th>Acum</th><th>Propus</th></tr></thead>"
        f"<tbody>{''.join(rows_html)}</tbody></table>"
        if rows_html else ""
    )

    warnings_html = "".join(
        f"<div class='warn'>⚠️ {html_lib.escape(str(w))}</div>"
        for w in (action.get("warnings") or [])
    )

    banner_html = ""
    if result_banner:
        cls = "banner err" if is_error else "banner ok"
        banner_html = f"<div class='{cls}'>{html_lib.escape(result_banner)}</div>"
    elif action.get("message"):
        banner_html = f"<div class='banner info'>{html_lib.escape(str(action['message']))}</div>"
    elif action.get("error"):
        banner_html = f"<div class='banner err'>{html_lib.escape(str(action['error']))}</div>"

    controls = ""
    if can_act:
        controls = f"""
        <form method="POST" action="/m/approve/{action_id}" class="actions">
          <input type="hidden" name="t" value="{esc_token}" />
          <button type="submit" name="decision" value="approve" class="btn approve">✅ Aprobă și aplică în Shopify</button>
          <input type="text" name="reason" maxlength="200" placeholder="Motiv respingere (opțional — Jarvis va ține minte)" class="reason" />
          <button type="submit" name="decision" value="reject" class="btn reject">✖️ Respinge propunerea</button>
        </form>
        """
    else:
        controls = f"<div class='done-note'>Status curent: <strong>{html_lib.escape(status)}</strong>. Nu mai sunt necesare acțiuni.</div>"

    admin_url = (action.get("target") or {}).get("admin_url")
    admin_link = (
        f"<a class='link' href='{html_lib.escape(str(admin_url))}' target='_blank' rel='noopener'>Deschide în Shopify Admin ↗</a>"
        if admin_url else ""
    )

    return f"""<!doctype html>
<html lang="ro">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Jarvis — Aprobare Mobilă</title>
<style>
  body {{ margin:0; padding:16px; background:#09090b; color:#f4f4f5; font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif; }}
  .card {{ max-width:560px; margin:0 auto; background:#18181b; border:1px solid #3f3f46; border-radius:14px; padding:18px; }}
  .brand {{ font-size:12px; letter-spacing:1.2px; text-transform:uppercase; color:#fbbf24; font-weight:700; margin-bottom:6px; }}
  h1 {{ font-size:19px; margin:0 0 12px; line-height:1.35; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; margin:12px 0; }}
  th {{ text-align:left; color:#a1a1aa; padding:6px; border-bottom:1px solid #3f3f46; }}
  td {{ padding:8px 6px; border-bottom:1px solid #27272a; vertical-align:top; word-break:break-word; }}
  td.f {{ font-weight:600; color:#e4e4e7; width:26%; }}
  td.b {{ color:#a1a1aa; }}
  td.a {{ color:#fef3c7; }}
  .warn {{ background:rgba(245,158,11,0.12); border-left:3px solid #f59e0b; padding:8px 10px; border-radius:6px; font-size:13px; color:#fcd34d; margin:8px 0; }}
  .banner {{ padding:12px; border-radius:10px; font-size:14px; margin:10px 0 14px; font-weight:600; }}
  .banner.ok {{ background:rgba(16,185,129,0.16); border:1px solid #10b981; color:#6ee7b7; }}
  .banner.err {{ background:rgba(239,68,68,0.16); border:1px solid #ef4444; color:#fca5a5; }}
  .banner.info {{ background:rgba(245,158,11,0.12); border:1px solid #f59e0b; color:#fde68a; }}
  .actions {{ display:flex; flex-direction:column; gap:10px; margin-top:14px; }}
  .btn {{ width:100%; padding:14px; border-radius:10px; border:none; font-size:15px; font-weight:700; cursor:pointer; }}
  .btn.approve {{ background:#10b981; color:#022c22; }}
  .btn.reject {{ background:#27272a; color:#f4f4f5; border:1px solid #52525b; }}
  .reason {{ width:100%; box-sizing:border-box; padding:11px 12px; border-radius:8px; border:1px solid #3f3f46; background:#09090b; color:#f4f4f5; font-size:14px; }}
  .done-note {{ margin-top:12px; color:#a1a1aa; font-size:14px; }}
  .link {{ display:inline-block; margin-top:14px; color:#fbbf24; font-size:13px; text-decoration:underline; }}
</style>
</head>
<body>
  <div class="card">
    <div class="brand">JARVIS · GROZAVU · APROBARE MOBILĂ</div>
    <h1>🛠️ {title}</h1>
    {banner_html}
    {table_block}
    {warnings_html}
    {controls}
    {admin_link}
  </div>
</body>
</html>"""


# ── 1. Proactive Daily Agent (ONLY proposes, NEVER auto-writes) ──────────────

def _recently_touched_targets(actions: List[Dict[str, Any]], days: int = 14) -> set:
    """Return target ids that already have a pending proposal or recent rejection."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    touched = set()
    for a in actions or []:
        st = str(a.get("status") or "")
        tid = str((a.get("target") or {}).get("id") or "")
        if not tid:
            continue
        if st in ("proposed", "executing"):
            touched.add(tid)
            touched.add(_legacy_id(tid))
        elif st in ("rejected", "executed"):
            dt = _parse_iso_utc(a.get("created_at"))
            if dt and dt >= cutoff:
                touched.add(tid)
                touched.add(_legacy_id(tid))
    return touched


def _is_blocked_by_memory(title: str, memories: List[Dict[str, Any]]) -> bool:
    low_title = (title or "").lower().strip()
    if not low_title:
        return False
    for m in memories or []:
        if m.get("category") == "rejection":
            c = str(m.get("content") or "").lower()
            if low_title in c:
                return True
    return False


def _draft_aeo_description_html(product: Dict[str, Any]) -> str:
    """Factual, brand-safe English AEO description (no invented materials/shipping/discounts)."""
    title = _sanitize_brand_copy(str(product.get("title") or "").strip())
    ptype = _sanitize_brand_copy(str(product.get("product_type") or "streetwear").strip())
    existing = _plain(product.get("body_html"))
    lead = (
        f"<p><strong>{html_lib.escape(title)}</strong> by {BRAND} — Designed in Spain. "
        f"A clean {html_lib.escape(ptype.lower())} silhouette built for everyday streetwear rotation, "
        f"available directly at {DOMAIN}.</p>"
    )
    existing_block = f"<p>{html_lib.escape(existing)}</p>" if len(existing) >= 20 else ""
    faq = (
        "<h3>Frequently Asked Questions</h3>"
        f"<p><strong>What is {html_lib.escape(title)}?</strong> "
        f"It is an original {BRAND} piece, Designed in Spain and made to order via Printful.</p>"
        f"<p><strong>How should I choose my size?</strong> "
        f"Check the size chart on this product page before ordering to pick your preferred fit.</p>"
    )
    return _sanitize_brand_copy(f"{lead}{existing_block}{faq}")


def _truncate_clean(text: str, limit: int) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) <= limit:
        return clean
    cut = clean[:limit].rsplit(" ", 1)[0].strip(" -|,.")
    return cut if len(cut) >= max(10, limit // 2) else clean[:limit].strip()


async def run_proactive_scan(
    toolbox: AgentToolbox,
    shop: str,
    products: List[Dict[str, Any]],
    gsc_report: Optional[Dict[str, Any]] = None,
    ai_advisor: Any = None,
    max_proposals: int = MAX_PROACTIVE_PROPOSALS_PER_RUN,
    mobile_notifier: Any = None,
    shop_settings: Optional[Dict[str, Any]] = None,
    app_url: str = "",
) -> Dict[str, Any]:
    """
    Upgrade 1: Proactive daily scan that finds concrete improvements and creates
    approval-gated proposals via toolbox.prepare(). NEVER executes changes on its own.
    """
    active = [
        p for p in (products or [])
        if isinstance(p, dict) and str(p.get("status") or "active").lower() == "active"
    ]
    existing_actions = db.list_agent_actions(shop, limit=100)
    touched = _recently_touched_targets(existing_actions, days=14)
    memories = db.list_memories(shop, limit=40)

    created: List[Dict[str, Any]] = []
    skipped_reasons: List[str] = []

    def _can_propose_more() -> bool:
        return len(created) < max(1, int(max_proposals))

    async def _save_proposal(action_name: str, args: Dict[str, Any], reason_tag: str) -> Optional[Dict[str, Any]]:
        try:
            prop = await toolbox.prepare(action_name, args)
        except AgentError as e:
            skipped_reasons.append(f"{reason_tag}: {str(e)[:120]}")
            return None
        rec = {
            "id": uuid.uuid4().hex,
            "shop": shop,
            "status": "proposed",
            "origin": f"proactive:{reason_tag}",
            "action": prop["action"],
            "args": prop["args"],
            "before": prop["before"],
            "after": prop["after"],
            "title": prop["title"],
            "rows": prop["rows"],
            "warnings": prop["warnings"],
            "target": prop["target"],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        db.save_agent_action(shop, rec)
        tid = str((rec.get("target") or {}).get("id") or "")
        if tid:
            touched.add(tid)
            touched.add(_legacy_id(tid))
        created.append(rec)
        return rec

    # Opportunity A: Low-CTR Google Search Console query matched to an active product
    if _can_propose_more() and isinstance(gsc_report, dict) and gsc_report.get("connected"):
        opp_queries = sorted(
            [
                q for q in (gsc_report.get("opportunity_queries") or []) + (gsc_report.get("top_queries") or [])
                if float(q.get("impressions") or 0) >= 30
                and 3.0 <= float(q.get("position") or 99) <= 22.0
                and float(q.get("ctr") or 0) < 2.5
                and "grozavu" not in str(q.get("query") or "").lower()
            ],
            key=lambda q: (-float(q.get("impressions") or 0), float(q.get("position") or 99)),
        )
        for q in opp_queries:
            if not _can_propose_more():
                break
            kw = str(q.get("query") or "").strip()
            matches = _match_products_for_keyword(kw, active, domain=DOMAIN)
            if not matches:
                continue
            cand = matches[0]
            gid = _gid_product(cand["id"])
            if gid in touched or _legacy_id(gid) in touched or _is_blocked_by_memory(cand["title"], memories):
                continue
            seo_title = _truncate_clean(f"{cand['title']} | {BRAND} Streetwear", 65)
            seo_desc = _truncate_clean(
                f"Discover {cand['title']} by {BRAND} — Designed in Spain. Clean streetwear silhouette on {DOMAIN}.",
                155,
            )
            await _save_proposal(
                "update_product",
                {"product": gid, "seo_title": seo_title, "seo_description": seo_desc},
                "gsc_low_ctr",
            )
            break  # at most 1 SEO CTR proposal per daily scan

    # Opportunity B: Short product description (< 120 chars) needing AEO answer-first + FAQ
    if _can_propose_more():
        short_prods = sorted(
            [p for p in active if len(_plain(p.get("body_html"))) < 120],
            key=lambda p: (len(_plain(p.get("body_html"))), str(p.get("title") or "")),
        )
        for p in short_prods:
            if not _can_propose_more():
                break
            gid = _gid_product(p.get("id"))
            title = str(p.get("title") or "").strip()
            if gid in touched or _legacy_id(gid) in touched or _is_blocked_by_memory(title, memories):
                continue
            desc_html = _draft_aeo_description_html(p)
            await _save_proposal(
                "update_product",
                {"product": gid, "description_html": desc_html},
                "aeo_short_desc",
            )
            if len([c for c in created if c.get("origin") == "proactive:aeo_short_desc"]) >= 1:
                break

    # Opportunity C: Product missing from manual collections (when a matching manual collection exists)
    if _can_propose_more():
        try:
            col_res = await toolbox.list_collections()
            manual_cols = [c for c in (col_res.get("collections") or []) if c.get("manual")]
        except Exception:
            manual_cols = []
        if manual_cols:
            for p in active:
                if not _can_propose_more():
                    break
                gid = _gid_product(p.get("id"))
                title = str(p.get("title") or "").strip()
                if gid in touched or _legacy_id(gid) in touched or _is_blocked_by_memory(title, memories):
                    continue
                try:
                    detail = await toolbox.get_product(gid)
                except Exception:
                    continue
                if detail.get("collections"):
                    continue
                blob = f"{title} {p.get('product_type') or ''} {p.get('tags') or ''}".lower()
                best_col = None
                for c in manual_cols:
                    ctoks = [t for t in re.findall(r"[a-z0-9]+", str(c.get("title") or "").lower()) if len(t) >= 3]
                    if any(t in blob for t in ctoks):
                        best_col = c
                        break
                if best_col:
                    await _save_proposal(
                        "change_collection",
                        {"collection": best_col["id"], "add_products": [gid]},
                        "missing_collection",
                    )
                    break

    # Notify merchant on mobile (Telegram/Discord) with signed 1-tap approval links
    notified = 0
    if created and mobile_notifier is not None and isinstance(shop_settings, dict):
        for rec in created:
            approval_url = create_mobile_approval_url(shop, rec["id"], app_url) if app_url else None
            try:
                res = await mobile_notifier.notify_merchant(
                    "agent_proposal",
                    {
                        "title": rec["title"],
                        "origin": rec.get("origin", "proactive"),
                        "rows": rec.get("rows") or [],
                        "approval_url": approval_url or "",
                    },
                    shop_settings,
                )
                if res.get("ok") and res.get("dispatched", True):
                    notified += 1
            except Exception as e:
                print(f"[Proactive Mobile Notify Warning]: {e}")

    return {
        "ok": True,
        "scanned_products": len(active),
        "created_count": len(created),
        "created_ids": [c["id"] for c in created],
        "proposals": created,
        "mobile_notifications_sent": notified,
        "skipped": skipped_reasons[:10],
        "ran_at": datetime.now(timezone.utc).isoformat(),
    }


# ── 2. Outcome Measurement (14 days before vs after approved changes) ────────

def _product_orders_window(orders: List[Dict[str, Any]], product_legacy_id: str,
                           start_dt: datetime, end_dt: datetime) -> Dict[str, Any]:
    units = 0
    revenue = 0.0
    order_count = 0
    for o in orders or []:
        dt = _parse_iso_utc(o.get("created_at"))
        if not dt or dt < start_dt or dt >= end_dt:
            continue
        matched_order = False
        for li in o.get("line_items") or []:
            if _legacy_id(li.get("product_id")) == product_legacy_id:
                qty = int(li.get("quantity") or 0)
                price = float(li.get("price") or 0.0)
                units += qty
                revenue += qty * price
                matched_order = True
        if matched_order:
            order_count += 1
    return {"orders": order_count, "units": units, "revenue_eur": round(revenue, 2)}


def _gsc_page_metrics(gsc_report: Optional[Dict[str, Any]], handle: str) -> Optional[Dict[str, Any]]:
    if not handle or not isinstance(gsc_report, dict) or not gsc_report.get("connected"):
        return None
    needle = f"/products/{handle.strip('/').lower()}"
    for p in gsc_report.get("top_pages") or []:
        url = str(p.get("page") or p.get("url") or "").lower()
        if needle in url:
            return {
                "clicks": int(p.get("clicks") or 0),
                "impressions": int(p.get("impressions") or 0),
                "ctr": float(p.get("ctr") or 0.0),
                "position": float(p.get("position") or 0.0),
            }
    return None


def capture_action_baseline(rec: Dict[str, Any], orders: Optional[List[Dict[str, Any]]] = None,
                            gsc_report: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Capture real pre-change baseline metrics right when an action is approved."""
    now = datetime.now(timezone.utc)
    target = rec.get("target") or {}
    baseline: Dict[str, Any] = {"captured_at": now.isoformat(), "window_days": OUTCOME_WINDOW_DAYS}
    if target.get("type") == "product" and target.get("id"):
        pid = _legacy_id(target["id"])
        if orders is not None:
            baseline["shopify_before"] = _product_orders_window(
                orders, pid, now - timedelta(days=OUTCOME_WINDOW_DAYS), now
            )
        handle = str((rec.get("before") or {}).get("handle") or target.get("handle") or "").strip()
        gsc_m = _gsc_page_metrics(gsc_report, handle)
        if gsc_m:
            baseline["gsc_before"] = gsc_m
    return baseline


def measure_action_outcomes(
    shop: str,
    orders: Optional[List[Dict[str, Any]]] = None,
    gsc_report: Optional[Dict[str, Any]] = None,
    min_days: int = OUTCOME_WINDOW_DAYS,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Upgrade 2: Measure before-vs-after impact for executed actions >= `min_days` old.
    Never invents numbers; marks 'insufficient_data' when there is no real signal.
    Writes clear learnings to `jarvis_memory`.
    """
    ref_now = now or datetime.now(timezone.utc)
    actions = db.list_agent_actions(shop, limit=100)
    measured_now: List[Dict[str, Any]] = []
    all_measured: List[Dict[str, Any]] = []

    for rec in actions:
        if rec.get("status") != "executed":
            continue
        if isinstance(rec.get("outcome"), dict) and rec["outcome"].get("measured_at"):
            all_measured.append({"id": rec["id"], "title": rec.get("title"), "outcome": rec["outcome"]})
            continue
        exec_dt = _parse_iso_utc(rec.get("executed_at"))
        if not exec_dt or (ref_now - exec_dt).total_seconds() < min_days * 86400:
            continue

        target = rec.get("target") or {}
        if target.get("type") != "product" or not target.get("id"):
            continue

        pid = _legacy_id(target["id"])
        before_shop = (rec.get("baseline_metrics") or {}).get("shopify_before")
        if before_shop is None and orders is not None:
            before_shop = _product_orders_window(
                orders, pid, exec_dt - timedelta(days=OUTCOME_WINDOW_DAYS), exec_dt
            )
        after_shop = (
            _product_orders_window(orders, pid, exec_dt, exec_dt + timedelta(days=OUTCOME_WINDOW_DAYS))
            if orders is not None else None
        )

        gsc_before = (rec.get("baseline_metrics") or {}).get("gsc_before")
        handle = str((rec.get("before") or {}).get("handle") or target.get("handle") or "").strip()
        gsc_after = _gsc_page_metrics(gsc_report, handle)

        verdict = "insufficient_data"
        summary = "Nu există încă suficiente date reale (comenzi sau click-uri Google) pentru a evalua impactul."
        delta_rev = None
        delta_clicks = None

        if before_shop and after_shop:
            delta_rev = round(after_shop["revenue_eur"] - before_shop["revenue_eur"], 2)
            total_units = before_shop["units"] + after_shop["units"]
            if total_units > 0:
                if delta_rev > 0:
                    verdict = "improved"
                    summary = f"Vânzări produs: +{delta_rev:.2f} EUR ({before_shop['units']} → {after_shop['units']} bucăți în 14 zile)."
                elif delta_rev < 0:
                    verdict = "declined"
                    summary = f"Vânzări produs: {delta_rev:.2f} EUR ({before_shop['units']} → {after_shop['units']} bucăți în 14 zile)."
                else:
                    verdict = "flat"
                    summary = f"Vânzări neschimbate ({after_shop['units']} bucăți în 14 zile)."

        if gsc_before and gsc_after:
            delta_clicks = gsc_after["clicks"] - gsc_before["clicks"]
            if verdict == "insufficient_data" and (gsc_before["clicks"] + gsc_after["clicks"]) > 0:
                if delta_clicks > 0:
                    verdict = "improved"
                    summary = f"Click-uri Google pe pagină: +{delta_clicks} ({gsc_before['clicks']} → {gsc_after['clicks']})."
                elif delta_clicks < 0:
                    verdict = "declined"
                    summary = f"Click-uri Google pe pagină: {delta_clicks} ({gsc_before['clicks']} → {gsc_after['clicks']})."
                else:
                    verdict = "flat"
                    summary = f"Click-uri Google neschimbate ({gsc_after['clicks']})."

        outcome = {
            "measured_at": ref_now.isoformat(),
            "window_days": OUTCOME_WINDOW_DAYS,
            "verdict": verdict,
            "summary": summary,
            "shopify_before": before_shop,
            "shopify_after": after_shop,
            "delta_revenue_eur": delta_rev,
            "gsc_before": gsc_before,
            "gsc_after": gsc_after,
            "delta_clicks": delta_clicks,
        }
        rec["outcome"] = outcome
        db.save_agent_action(shop, rec)
        entry = {"id": rec["id"], "title": rec.get("title"), "outcome": outcome}
        measured_now.append(entry)
        all_measured.append(entry)

        if verdict in ("improved", "declined"):
            try:
                tag = "A funcționat" if verdict == "improved" else "A scăzut"
                db.save_memory(
                    shop,
                    "learning",
                    f"{tag} ({rec.get('title')}): {summary}",
                    source="outcome",
                )
            except Exception:
                pass

    return {
        "ok": True,
        "newly_measured": len(measured_now),
        "total_measured": len(all_measured),
        "outcomes": all_measured[:30],
    }


# ── 4. Monday Weekly Executive Briefing ──────────────────────────────────────

def current_iso_week_key(now: Optional[datetime] = None) -> str:
    dt = (now or datetime.now(timezone.utc)).astimezone(MADRID)
    iso = dt.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def is_monday_briefing_window(now: Optional[datetime] = None) -> bool:
    """True on Monday between 07:00 and 12:00 Europe/Madrid."""
    dt = (now or datetime.now(timezone.utc)).astimezone(MADRID)
    return dt.weekday() == 0 and 7 <= dt.hour < 12


def build_monday_briefing(
    shop: str,
    snapshot: Dict[str, Any],
    traffic_report: Optional[Dict[str, Any]] = None,
    ab_report: Optional[Dict[str, Any]] = None,
    actions: Optional[List[Dict[str, Any]]] = None,
    app_url: str = "",
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Upgrade 5: Build a truthful Monday weekly executive briefing from real store,
    GSC/GA4, A/B experiment, outcome measurement, and pending proposal data.
    """
    ref_now = now or datetime.now(timezone.utc)
    week_key = current_iso_week_key(ref_now)
    actions = actions if actions is not None else db.list_agent_actions(shop, limit=50)

    # Real store KPIs
    store_kpis = {
        "connected": bool((snapshot or {}).get("connected")),
        "orders_30d": (snapshot or {}).get("orders_30d"),
        "revenue_30d": (snapshot or {}).get("revenue_30d"),
        "currency": (snapshot or {}).get("currency") or "EUR",
        "aov": (snapshot or {}).get("aov"),
        "abandoned_7d": (snapshot or {}).get("abandoned_checkouts_7d"),
    }

    # Real GSC + GA4 summary
    gsc = (traffic_report or {}).get("search_console") or {}
    ga4 = (traffic_report or {}).get("analytics") or {}
    quality = (traffic_report or {}).get("traffic_quality") or {}
    traffic_summary = {
        "gsc_connected": bool(gsc.get("connected")),
        "gsc_clicks": ((gsc.get("summary") or {}).get("clicks") if gsc.get("connected") else None),
        "gsc_impressions": ((gsc.get("summary") or {}).get("impressions") if gsc.get("connected") else None),
        "gsc_avg_position": ((gsc.get("summary") or {}).get("avg_position") if gsc.get("connected") else None),
        "ga4_connected": bool(ga4.get("connected")),
        "qualified_sessions": quality.get("qualified_sessions"),
        "bot_sessions_est": quality.get("suspected_bot_sessions"),
    }

    # A/B learnings
    ab_highlights: List[str] = []
    if isinstance(ab_report, dict):
        for kind, info in (ab_report.get("experiments") or {}).items():
            if not isinstance(info, dict):
                continue
            winner = info.get("winner")
            if winner:
                ab_highlights.append(f"{kind}: câștigător varianta {winner} ({info.get('note') or 'semnificativ statistic'}).")
            elif info.get("total_sent", 0) > 0:
                ab_highlights.append(f"{kind}: {info.get('total_sent')} trimise, încă se colectează date.")

    # Outcome measurements
    outcomes = [
        {"title": a.get("title"), "verdict": (a.get("outcome") or {}).get("verdict"),
         "summary": (a.get("outcome") or {}).get("summary")}
        for a in actions
        if a.get("status") == "executed" and isinstance(a.get("outcome"), dict)
    ][:5]

    # Top 3 pending proposals (with mobile approval link)
    pending = [a for a in actions if a.get("status") == "proposed"][:3]
    top_proposals = []
    for p in pending:
        top_proposals.append({
            "id": p.get("id"),
            "title": p.get("title"),
            "origin": p.get("origin") or "chat",
            "approval_url": create_mobile_approval_url(shop, p["id"], app_url) if app_url else None,
        })

    # Concise Romanian executive summary
    bullets: List[str] = []
    if store_kpis["connected"]:
        bullets.append(
            f"Shopify (30 zile): {store_kpis['orders_30d']} comenzi, "
            f"{store_kpis['revenue_30d']} {store_kpis['currency']}, "
            f"{store_kpis['abandoned_7d']} coșuri abandonate (7 zile)."
        )
    if traffic_summary["gsc_connected"]:
        bullets.append(
            f"Google Search (28 zile): {traffic_summary['gsc_clicks']} click-uri, "
            f"{traffic_summary['gsc_impressions']} afișări, poziție medie #{traffic_summary['gsc_avg_position']}."
        )
    if ab_highlights:
        bullets.append("Învățări A/B email: " + " ".join(ab_highlights[:2]))
    if outcomes:
        bullets.append(f"Rezultate măsurate la 14 zile: {len(outcomes)} acțiuni evaluate.")
    if top_proposals:
        bullets.append(f"Ai {len(top_proposals)} propuneri prioritare care așteaptă aprobarea ta.")
    else:
        bullets.append("Nu ai propuneri restante — poți rula o scanare proactivă oricând.")

    report = {
        "week_key": week_key,
        "generated_at": ref_now.isoformat(),
        "title": f"Raport Săptămânal de Luni — {week_key}",
        "summary_bullets": bullets,
        "store_kpis": store_kpis,
        "traffic_summary": traffic_summary,
        "ab_highlights": ab_highlights,
        "outcomes": outcomes,
        "top_proposals": top_proposals,
    }
    db.save_weekly_briefing(shop, week_key, report)
    return report
