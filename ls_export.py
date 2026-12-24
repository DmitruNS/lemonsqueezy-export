#!/usr/bin/env python3
"""Export everything from a Lemon Squeezy store before it stops processing payments on March 31, 2027.

    export LEMONSQUEEZY_API_KEY=...        # app.lemonsqueezy.com/settings/api
    python ls_export.py --out ls-backup

Writes one JSON file (raw API objects) and one CSV file per resource, plus
REPORT.md: what can move to another provider and what needs its own plan.

Zero dependencies. Python 3.8+.
API reference: https://docs.lemonsqueezy.com/api (checked 2026-12-24)
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence

API = "https://api.lemonsqueezy.com/v1/"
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


def make_fetcher(api_key: str, sleep: Callable[[float], None] = time.sleep) -> Fetcher:
    last = [0.0]

    def fetch(url: str) -> Dict[str, Any]:
        for attempt in range(6):
            wait = MIN_INTERVAL - (time.monotonic() - last[0])
            if wait > 0:
                sleep(wait)
            last[0] = time.monotonic()
            req = urllib.request.Request(url, headers={**HEADERS, "Authorization": f"Bearer {api_key}"})
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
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
        activations = sum(int(k.get("instances_count") or 0) for k in active_keys)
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


def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Export a Lemon Squeezy store to JSON and CSV.")
    p.add_argument("--out", default="lemonsqueezy-export", help="output folder (default: lemonsqueezy-export)")
    p.add_argument("--only", nargs="+", choices=RESOURCES, metavar="RESOURCE",
                   help="export only these resources: " + ", ".join(RESOURCES))
    args = p.parse_args(argv)
    key = os.environ.get("LEMONSQUEEZY_API_KEY", "").strip()
    if not key:
        print("Set LEMONSQUEEZY_API_KEY (create one at app.lemonsqueezy.com/settings/api).", file=sys.stderr)
        return 2
    try:
        export(make_fetcher(key), args.out, args.only or RESOURCES)
    except ApiError as exc:
        print(f"ls_export: {exc}", file=sys.stderr)
        return 1
    except urllib.error.URLError as exc:
        print(f"ls_export: network error: {exc}", file=sys.stderr)
        return 1
    print(f"Done. See {os.path.join(args.out, 'REPORT.md')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
