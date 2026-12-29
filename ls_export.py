#!/usr/bin/env python3
"""Export everything from a Lemon Squeezy store before it stops processing payments on March 31, 2027.

    export LEMONSQUEEZY_API_KEY=...        # app.lemonsqueezy.com/settings/api
    python ls_export.py --out ls-backup

Writes one JSON file (raw API objects) and one CSV file per resource, plus
REPORT.md: what can move to another provider and what needs its own plan.

    python ls_export.py --audit [--scan-code ./my-app]

writes only ls-audit/audit.json and ls-audit/AUDIT.md: counts, no customer data.

Zero dependencies. Python 3.8+.
API reference: https://docs.lemonsqueezy.com/api (checked 2026-12-24)
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

API_HOST = "api.lemonsqueezy.com"
API = f"https://{API_HOST}/v1/"
HEADERS = {
    "Accept": "application/vnd.api+json",
    "Content-Type": "application/vnd.api+json",
    "User-Agent": "lemonsqueezy-export/1.0 (+https://github.com/DmitruNS/lemonsqueezy-export)",
}
# Order matters only for readability of the output folder.
RESOURCES = [
    "stores", "products", "variants", "prices", "discounts", "customers", "orders", "order-items",
    "subscriptions", "subscription-items", "subscription-invoices", "license-keys", "license-key-instances",
]
PAGE_SIZE = 100            # API maximum
MIN_INTERVAL = 0.25        # seconds between calls; the API allows 300 calls per minute
SHUTDOWN = "2027-03-31"

Fetcher = Callable[[str], Dict[str, Any]]


class ApiError(Exception):
    pass


class UnsafeAuditError(ValueError):
    """The audit holds something outside the fixed lists; nothing is written."""


def check_api_url(url: Any) -> str:
    """Accept only https URLs on api.lemonsqueezy.com/v1/; anything else is refused before a request is made."""
    parts = urllib.parse.urlsplit(url) if isinstance(url, str) else None
    if not parts or parts.scheme != "https" or parts.hostname != API_HOST or parts.port not in (None, 443) \
            or parts.username or parts.password or not parts.path.startswith("/v1/"):
        raise ApiError("refused a link outside https://api.lemonsqueezy.com/v1/ (the API key is sent only there)")
    return url


class ApiOnlyRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only inside https://api.lemonsqueezy.com/v1/; urllib would otherwise carry the key to any host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_api_url(urllib.parse.urljoin(req.full_url, newurl))
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# Our own opener, so the redirect check holds even when another program installed a global one.
OPENER = urllib.request.build_opener(ApiOnlyRedirects)


def make_fetcher(api_key: str, sleep: Callable[[float], None] = time.sleep) -> Fetcher:
    last = [0.0]

    def fetch(url: str) -> Dict[str, Any]:
        check_api_url(url)  # the key goes only to api.lemonsqueezy.com
        for attempt in range(6):
            wait = MIN_INTERVAL - (time.monotonic() - last[0])
            if wait > 0:
                sleep(wait)
            last[0] = time.monotonic()
            req = urllib.request.Request(url, headers={**HEADERS, "Authorization": f"Bearer {api_key}"})
            try:
                with OPENER.open(req, timeout=60) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code == 429 or exc.code >= 500:
                    retry = exc.headers.get("Retry-After") if exc.headers else None
                    sleep(float(retry) if retry and retry.isdigit() else 2 ** attempt * 5)
                    continue
                body = exc.read().decode("utf-8", "replace")[:500]
                raise ApiError(f"{exc.code} from {url}: {body}") from None
        raise ApiError(f"gave up after repeated 429/5xx from {url}")

    return fetch


def list_all(fetch: Fetcher, resource: str) -> List[Dict[str, Any]]:
    url: Optional[str] = f"{API}{resource}?page%5Bsize%5D={PAGE_SIZE}"
    items: List[Dict[str, Any]] = []
    while url:
        page = fetch(url)
        items.extend(page.get("data") or [])
        url = (page.get("links") or {}).get("next")
        if url:
            check_api_url(url)
    return items


def flatten(obj: Dict[str, Any]) -> Dict[str, Any]:
    row: Dict[str, Any] = {"id": obj.get("id")}
    for key, value in (obj.get("attributes") or {}).items():
        row[key] = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
    return row


def write_csv(path: str, rows: Iterable[Dict[str, Any]]) -> None:
    rows = list(rows)
    fields: List[str] = []
    for r in rows:
        fields.extend(k for k in r if k not in fields)
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields or ["id"])
        w.writeheader()
        w.writerows(rows)


def attrs(items: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [i.get("attributes") or {} for i in items]


def build_report(data: Dict[str, List[Dict[str, Any]]]) -> str:
    subs = attrs(data.get("subscriptions", []))
    keys = attrs(data.get("license-keys", []))
    orders = attrs(data.get("orders", []))
    live_subs = [s for s in subs if s.get("status") in ("on_trial", "active", "paused", "past_due", "unpaid")]
    by_proc = Counter((s.get("payment_processor") or "unknown") for s in live_subs)
    active_keys = [k for k in keys if k.get("status") in ("active", "inactive") and not k.get("disabled")]
    test_mode = any(o.get("test_mode") for o in orders) or any(s.get("test_mode") for s in subs)

    lines = [
        "# Lemon Squeezy export report",
        "",
        f"Lemon Squeezy stops processing payments, including subscription renewals, on {SHUTDOWN}.",
        "",
        "## What was exported",
        "",
        "| Resource | Objects |",
        "|---|---|",
    ]
    lines += [f"| {r} | {len(data.get(r, []))} |" for r in RESOURCES]
    lines += ["", "## Subscriptions that still bill", ""]
    if not live_subs:
        lines.append("None.")
    else:
        lines.append(f"{len(live_subs)} subscription(s) in status on_trial, active, paused, past_due or unpaid.")
        lines.append("")
        lines += [f"- paid through {proc}: {n}" for proc, n in sorted(by_proc.items())]
        if by_proc.get("paypal"):
            lines += ["", f"Lemon Squeezy's migration docs say PayPal subscriptions can't migrate. {by_proc['paypal']} PayPal "
                          "subscriber(s) will have to start a new subscription with a card or another supported payment "
                          "method before it can move. Their emails are in subscriptions.csv."]
        lines += ["", "Lemon Squeezy's docs say only card subscriptions can move to a provider other than Stripe Managed Payments."]
    lines += ["", "## License keys", ""]
    if not keys:
        lines.append("None.")
    else:
        activations = sum(whole(k.get("instances_count")) or 0 for k in active_keys)
        lines.append(f"{len(active_keys)} key(s) not expired or disabled, with {activations} activation(s).")
        lines += ["", "Lemon Squeezy's migration docs say Managed Payments doesn't deliver files, links or license keys. "
                      "If your app checks keys against the Lemon Squeezy license API, it needs another key server "
                      "before the shutdown. license-keys.csv and license-key-instances.csv hold everything needed to "
                      "load existing keys into one."]
    if test_mode:
        lines += ["", "**Note:** some objects have test_mode = true. Check that you used a live-mode API key."]
    return "\n".join(lines) + "\n"


def export(fetch: Fetcher, out: str, resources: Sequence[str] = RESOURCES,
           log: Callable[[str], None] = lambda m: print(m, file=sys.stderr)) -> Dict[str, List[Dict[str, Any]]]:
    data: Dict[str, List[Dict[str, Any]]] = {}
    for resource in resources:
        items = list_all(fetch, resource)
        data[resource] = items
        os.makedirs(out, exist_ok=True)  # only after the API answered, so a bad key leaves no empty folder
        with open(os.path.join(out, f"{resource}.json"), "w", encoding="utf-8") as fh:
            json.dump(items, fh, ensure_ascii=False, indent=1)
        write_csv(os.path.join(out, f"{resource}.csv"), (flatten(i) for i in items))
        log(f"{resource}: {len(items)}")
    with open(os.path.join(out, "REPORT.md"), "w", encoding="utf-8") as fh:
        fh.write(build_report(data))
    return data


# --- Audit mode -------------------------------------------------------------------------------------
# --audit writes only audit.json and AUDIT.md: counts over values from fixed lists. No names, emails,
# keys, URLs, store names or free text from your store can reach them: every value is either a count
# or one of the strings below, and anything else is counted as "other".

AUDIT_FORMAT = 1
AUDIT_DETAIL = ["stores", "products", "prices", "subscriptions", "license-keys", "webhooks"]
AUDIT_COUNT_ONLY = ["customers", "orders", "order-items", "subscription-invoices",
                    "license-key-instances", "discounts", "files"]   # counted, objects never kept:
# meta.page.total from a one-object request, or page by page when the response has no total (see count_total)
LIVE_STATUSES = ("on_trial", "active", "paused", "past_due", "unpaid")
SUB_STATUSES = LIVE_STATUSES + ("cancelled", "expired")
PROCESSORS = ("stripe", "paypal")
KEY_STATUSES = ("inactive", "active", "expired", "disabled")
PRODUCT_STATUSES = ("draft", "published")
PRICE_CATEGORIES = ("one_time", "subscription", "lead_magnet", "pwyw")
INTERVALS = ("day", "week", "month", "year")
# https://docs.lemonsqueezy.com/help/webhooks/event-types (checked 2026-12-29)
WEBHOOK_EVENTS = (
    "order_created", "order_refunded", "subscription_created", "subscription_updated", "subscription_cancelled",
    "subscription_resumed", "subscription_expired", "subscription_paused", "subscription_unpaused",
    "subscription_payment_success", "subscription_payment_failed", "subscription_payment_recovered",
    "subscription_payment_refunded", "subscription_plan_changed", "subscription_migrated",
    "license_key_created", "license_key_updated", "affiliate_activated", "customer_updated",
)
# What --scan-code counts in your source. Function names from @lemonsqueezy/lemonsqueezy.js 4.0.0.
CODE_PATTERNS = {
    "license_api_validate": r"licenses/validate|\bvalidateLicense\s*\(",
    "license_api_activate": r"licenses/activate|\bactivateLicense\s*\(",
    "license_api_deactivate": r"licenses/deactivate|\bdeactivateLicense\s*\(",
    "checkout_api": r"/v1/checkouts|\bcreateCheckout\s*\(",
    "checkout_links": r"\.lemonsqueezy\.com/(?:buy|checkout)/",
    "overlay_script": r"lemon\.js|\bLemonSqueezy\.Url\.Open\b|lemonsqueezy-button",
    "webhook_signature": r"[Xx]-[Ss]ignature",
    "subscriptions_api": r"/v1/subscriptions|\b(?:getSubscription|updateSubscription|cancelSubscription|listSubscriptions)\s*\(",
    "usage_records_api": r"/v1/usage-records|\bcreateUsageRecord\s*\(",
    "customer_portal": r"customer_portal|urls\.customer_portal",
    "api_base_url": r"api\.lemonsqueezy\.com",
    "js_sdk": r"@lemonsqueezy/lemonsqueezy\.js",
    "laravel_package": r"lmsqueezy/laravel|LemonSqueezy\\\\Laravel|LemonSqueezy\\Laravel",
}
SKIP_DIRS = {".git", "node_modules", "vendor", ".venv", "venv", "dist", "build", ".next", "__pycache__", "target"}
CODE_EXTS = {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".py", ".php", ".rb", ".go", ".rs", ".java", ".kt",
             ".cs", ".swift", ".vue", ".svelte", ".html", ".blade.php", ".twig", ".json", ".yml", ".yaml", ".env.example"}
MAX_FILE = 2_000_000


def pick(value: Any, allowed: Sequence[str]) -> str:
    return value if isinstance(value, str) and value in allowed else "other"


DATE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[T ].*)?$")


def date_bucket(value: Any) -> str:
    """'none', 'before_shutdown', 'on_or_after_shutdown', or 'unknown' when the value isn't an ISO 8601 date."""
    if value is None or value == "":
        return "none"
    if not isinstance(value, str) or not DATE.match(value):
        return "unknown"
    return "before_shutdown" if value[:10] < SHUTDOWN else "on_or_after_shutdown"


def whole(value: Any) -> Optional[int]:
    """The value as a non-negative whole number, or None when it isn't one."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def limit_bucket(value: Any) -> str:
    if value is None:
        return "unlimited"
    n = whole(value)
    if n is None:
        return "unknown"
    if n == 0:
        return "unlimited"
    return "1" if n == 1 else "2-5" if n <= 5 else "6+"


def counted(values: Iterable[str]) -> Dict[str, int]:
    return dict(sorted(Counter(values).items()))


def count_total(fetch: Fetcher, resource: str) -> int:
    page = fetch(f"{API}{resource}?page%5Bsize%5D=1")
    total = ((page.get("meta") or {}).get("page") or {}).get("total")
    if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
        return total
    # No page total in the response: page through and count, keeping no objects.
    count = 0
    url: Optional[str] = f"{API}{resource}?page%5Bsize%5D={PAGE_SIZE}"
    while url:
        page = fetch(url)
        count += len(page.get("data") or [])
        url = (page.get("links") or {}).get("next")
        if url:
            check_api_url(url)
    return count


def build_audit(data: Dict[str, List[Dict[str, Any]]], totals: Dict[str, int],
                code: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    stores = attrs(data.get("stores", []))
    products = attrs(data.get("products", []))
    prices = data.get("prices", [])
    subs = attrs(data.get("subscriptions", []))
    keys = attrs(data.get("license-keys", []))
    hooks = attrs(data.get("webhooks", []))

    interval_by_variant: Dict[str, str] = {}
    for p in prices:
        a = p.get("attributes") or {}
        if a.get("category") == "subscription":
            interval_by_variant[str(a.get("variant_id"))] = pick(a.get("renewal_interval_unit"), INTERVALS)
    live = [s for s in subs if s.get("status") in LIVE_STATUSES]

    def key_status(k: Dict[str, Any]) -> str:
        return "disabled" if k.get("disabled") else pick(k.get("status"), KEY_STATUSES)

    usable = [k for k in keys if key_status(k) in ("active", "inactive")]
    audit: Dict[str, Any] = {
        "format": AUDIT_FORMAT,
        "tool": "lemonsqueezy-export",
        "shutdown": SHUTDOWN,
        "stores": sorted(({"country": c if isinstance(c, str) and len(c) == 2 and c.isalpha() and c.isupper() else "other",
                           "currency": v if isinstance(v, str) and len(v) == 3 and v.isalpha() and v.isupper() else "other"}
                          for c, v in ((s.get("country"), s.get("currency")) for s in stores)),
                         key=lambda x: (x["country"], x["currency"])),
        "products": {"total": len(products), "by_status": counted(pick(p.get("status"), PRODUCT_STATUSES) for p in products)},
        "prices": {"total": len(prices),
                   "by_category": counted(pick((p.get("attributes") or {}).get("category"), PRICE_CATEGORIES) for p in prices)},
        "subscriptions": {
            "total": len(subs),
            "by_status": counted(pick(s.get("status"), SUB_STATUSES) for s in subs),
            "still_billing": len(live),
            "still_billing_by_processor": counted(pick(s.get("payment_processor"), PROCESSORS) for s in live),
            "still_billing_by_interval": counted(interval_by_variant.get(str(s.get("variant_id")), "unknown") for s in live),
            "still_billing_next_renewal": counted(date_bucket(s.get("renews_at")) for s in live),
            "test_mode": sum(1 for s in subs if s.get("test_mode")),
        },
        "license_keys": {
            "total": len(keys),
            "by_status": counted(key_status(k) for k in keys),
            "usable": len(usable),
            "usable_activations": sum(whole(k.get("instances_count")) or 0 for k in usable),
            "usable_activations_unknown": sum(1 for k in usable
                                              if k.get("instances_count") is not None and whole(k.get("instances_count")) is None),
            "usable_by_activation_limit": counted(limit_bucket(k.get("activation_limit")) for k in usable),
            "usable_expiry": counted("never" if not k.get("expires_at") else date_bucket(k.get("expires_at")) for k in usable),
            "test_mode": sum(1 for k in keys if k.get("test_mode")),
        },
        "webhooks": {
            "total": len(hooks),
            "events": counted(pick(e, WEBHOOK_EVENTS) for h in hooks for e in (h.get("events") or [])),
            "test_mode": sum(1 for h in hooks if h.get("test_mode")),
        },
        "counts": {r: int(totals.get(r, 0)) for r in AUDIT_COUNT_ONLY},
    }
    if code is not None:
        audit["code"] = code
    return audit


AUDIT_KEYS = ("format", "tool", "shutdown", "stores", "products", "prices", "subscriptions", "license_keys",
              "webhooks", "counts", "code", "total", "by_status", "by_category", "still_billing",
              "still_billing_by_processor", "still_billing_by_interval", "still_billing_next_renewal",
              "test_mode", "usable", "usable_activations", "usable_activations_unknown", "usable_by_activation_limit", "usable_expiry",
              "events", "country", "currency", "files_scanned", "files_with_matches", "patterns")
AUDIT_WORDS = frozenset(SUB_STATUSES + PROCESSORS + KEY_STATUSES + PRODUCT_STATUSES + PRICE_CATEGORIES + INTERVALS
                        + WEBHOOK_EVENTS + tuple(CODE_PATTERNS) + tuple(AUDIT_COUNT_ONLY) + AUDIT_KEYS
                        + ("other", "unknown", "none", "never", "unlimited", "1", "2-5", "6+", "before_shutdown",
                           "on_or_after_shutdown", "lemonsqueezy-export", SHUTDOWN))


def check_no_free_text(audit: Dict[str, Any]) -> None:
    """Refuse to write an audit that holds anything except counts and the fixed words above."""

    def bad(path: str) -> UnsafeAuditError:
        return UnsafeAuditError(f"audit would contain a value outside the fixed lists at {path or 'top level'}")

    def walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for k, v in node.items():
                if k not in AUDIT_WORDS:
                    raise bad(f"{path}.<key>")   # the path holds only keys already checked, never this one
                walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for v in node:
                walk(v, path)
        elif isinstance(node, (bool, int)):
            return
        elif isinstance(node, str):
            code = (path.endswith(".country") and len(node) == 2 or path.endswith(".currency") and len(node) == 3) \
                and node.isalpha() and node.isupper()
            if not (node in AUDIT_WORDS or code):
                raise bad(path)
        else:
            raise bad(path)

    walk(audit, "")


def scan_code(root: str) -> Dict[str, Any]:
    """Count Lemon Squeezy calls in your source. Returns counts only: no file names, no lines."""
    compiled = {k: re.compile(v) for k, v in CODE_PATTERNS.items()}
    hits = Counter({k: 0 for k in CODE_PATTERNS})
    scanned = matched = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            lower = name.lower()
            if not any(lower.endswith(e) for e in CODE_EXTS) and lower != ".env.example":
                continue
            path = os.path.join(dirpath, name)
            try:
                if os.path.getsize(path) > MAX_FILE:
                    continue
                with open(path, encoding="utf-8", errors="ignore") as fh:
                    text = fh.read()
            except OSError:
                continue
            scanned += 1
            found = False
            for k, rx in compiled.items():
                n = len(rx.findall(text))
                if n:
                    hits[k] += n
                    found = True
            matched += found
    return {"files_scanned": scanned, "files_with_matches": matched, "patterns": dict(sorted(hits.items()))}


ELIGIBILITY = "https://docs.stripe.com/payments/managed-payments/eligibility"
MIGRATION_DOCS = "https://docs.lemonsqueezy.com/migration"


def render_audit(audit: Dict[str, Any]) -> str:
    s, k, w, c = audit["subscriptions"], audit["license_keys"], audit["webhooks"], audit["counts"]

    def items(d: Dict[str, int]) -> str:
        return ", ".join(f"{name} {n}" for name, n in d.items()) or "none"

    lines = [
        "# Lemon Squeezy audit summary",
        "",
        "Counts only. This file and audit.json hold no names, emails, license keys, URLs or store names, "
        "so you can send them to someone helping with the move.",
        "",
        f"Lemon Squeezy stops processing payments, including subscription renewals, on {audit['shutdown']}.",
        "",
        "## Stores",
        "",
    ]
    lines += [f"- country {st['country']}, currency {st['currency']}" for st in audit["stores"]] or ["- none"]
    lines += ["", f"Stripe Managed Payments is open only to businesses in the locations on {ELIGIBILITY}. "
                  "Check your country there.", "",
              "## Catalog", "",
              f"- products: {audit['products']['total']} ({items(audit['products']['by_status'])})",
              f"- prices by category: {items(audit['prices']['by_category'])}",
              f"- files: {c['files']}. Lemon Squeezy's migration docs ({MIGRATION_DOCS}) say Managed Payments "
              "doesn't deliver files, links or license keys.",
              "", "## Subscriptions", "",
              f"- all: {s['total']} ({items(s['by_status'])})",
              f"- still billing: {s['still_billing']}",
              f"- still billing, by payment processor: {items(s['still_billing_by_processor'])}",
              f"- still billing, by interval: {items(s['still_billing_by_interval'])}",
              f"- still billing, next renewal: {items(s['still_billing_next_renewal'])}",
              "", f"Lemon Squeezy's migration docs ({MIGRATION_DOCS}) say PayPal subscriptions can't migrate.",
              "", "## License keys", "",
              f"- all: {k['total']} ({items(k['by_status'])})",
              f"- usable (active or inactive, not disabled): {k['usable']}, with {k['usable_activations']} activation(s)",
              f"- usable, by activation limit: {items(k['usable_by_activation_limit'])}",
              *([f"- usable with an activation count that isn't a number: {k['usable_activations_unknown']}"]
                if k["usable_activations_unknown"] else []),
              f"- usable, expiry: {items(k['usable_expiry'])}",
              "", "## Webhooks", "",
              f"- endpoints: {w['total']}",
              f"- events: {items(w['events'])}",
              "", "## Other counts", "",
              f"- {items(c)}"]
    if "code" in audit:
        cd = audit["code"]
        used = {name: n for name, n in cd["patterns"].items() if n}
        lines += ["", "## Your code", "",
                  f"- files scanned: {cd['files_scanned']}, with Lemon Squeezy calls: {cd['files_with_matches']}",
                  f"- calls found: {items(used)}"]
    if s["test_mode"] or k["test_mode"] or w["test_mode"]:
        lines += ["", "**Note:** some objects have test_mode = true. Check that you used a live-mode API key."]
    return "\n".join(lines) + "\n"


def run_audit(fetch: Fetcher, out: str, scan_dir: Optional[str] = None,
              log: Callable[[str], None] = lambda m: print(m, file=sys.stderr)) -> Dict[str, Any]:
    data: Dict[str, List[Dict[str, Any]]] = {}
    for resource in AUDIT_DETAIL:
        data[resource] = list_all(fetch, resource)
        log(f"{resource}: {len(data[resource])}")
    totals = {}
    for resource in AUDIT_COUNT_ONLY:
        totals[resource] = count_total(fetch, resource)
        log(f"{resource}: {totals[resource]}")
    code = scan_code(scan_dir) if scan_dir else None
    audit = build_audit(data, totals, code)
    check_no_free_text(audit)
    os.makedirs(out, exist_ok=True)  # only after the API answered
    with open(os.path.join(out, "audit.json"), "w", encoding="utf-8") as fh:
        json.dump(audit, fh, indent=1, sort_keys=True)
        fh.write("\n")
    with open(os.path.join(out, "AUDIT.md"), "w", encoding="utf-8") as fh:
        fh.write(render_audit(audit))
    return audit


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Export a Lemon Squeezy store to JSON and CSV.")
    p.add_argument("--out", default=None, help="output folder (default: lemonsqueezy-export, or ls-audit with --audit)")
    p.add_argument("--only", nargs="+", choices=RESOURCES, metavar="RESOURCE",
                   help="export only these resources: " + ", ".join(RESOURCES))
    p.add_argument("--audit", action="store_true",
                   help="write only audit.json and AUDIT.md: counts, no customer data")
    p.add_argument("--scan-code", metavar="DIR", help="with --audit: count Lemon Squeezy calls in your source folder")
    args = p.parse_args(argv)
    if args.scan_code and not args.audit:
        p.error("--scan-code works only with --audit")
    if args.only and args.audit:
        p.error("--only can't be combined with --audit")
    if args.scan_code and not os.path.isdir(args.scan_code):
        p.error(f"--scan-code: {args.scan_code} is not a folder")
    out = args.out or ("ls-audit" if args.audit else "lemonsqueezy-export")
    key = os.environ.get("LEMONSQUEEZY_API_KEY", "").strip()
    if not key:
        print("Set LEMONSQUEEZY_API_KEY (create one at app.lemonsqueezy.com/settings/api).", file=sys.stderr)
        return 2
    try:
        if args.audit:
            run_audit(make_fetcher(key), out, args.scan_code)
        else:
            export(make_fetcher(key), out, args.only or RESOURCES)
    except ApiError as exc:
        print(f"ls_export: {exc}", file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"ls_export: network error: {exc}", file=sys.stderr)
        return 1
    except UnsafeAuditError as exc:   # the message names only the place, never the value
        print(f"ls_export: {exc}; nothing was written", file=sys.stderr)
        return 1
    print(f"Done. See {os.path.join(out, 'AUDIT.md' if args.audit else 'REPORT.md')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
