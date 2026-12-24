import csv
import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

import ls_export as lx


def obj(i, **a):
    return {"type": "x", "id": str(i), "attributes": a}


FAKE = {
    "stores": [obj(1, name="Demo Store", currency="USD")],
    "products": [obj(5, store_id=1, name="Demo App", status="published")],
    "variants": [obj(6, product_id=5, name="Pro monthly", is_subscription=True)],
    "customers": [
        obj(30, store_id=1, email="a@example.com"),
        obj(31, store_id=1, email="b@example.com"),
        obj(32, store_id=1, email="c@example.com"),
    ],
    "prices": [obj(7, variant_id=6, category="subscription", unit_price=1999, renewal_interval_unit="month")],
    "order-items": [obj(21, order_id=20, product_id=5, variant_id=6, price=1999)],
    "subscription-items": [obj(50 + i, subscription_id=i, price_id=7, quantity=1) for i in (1, 2, 3, 4)],
    "subscription-invoices": [
        obj(60, subscription_id=1, status="paid", total=1999),
        obj(61, subscription_id=2, status="paid", total=1999),
        obj(62, subscription_id=4, status="pending", total=1999),
    ],
    "subscriptions": [
        obj(1, status="active", payment_processor="stripe", user_email="a@example.com"),
        obj(2, status="active", payment_processor="paypal", user_email="b@example.com"),
        obj(3, status="cancelled", payment_processor="paypal", user_email="c@example.com"),
        obj(4, status="past_due", payment_processor="stripe", user_email="c@example.com"),
    ],
    "license-keys": [
        obj(10, status="active", disabled=False, instances_count=2, key="AAA"),
        obj(11, status="inactive", disabled=False, instances_count=0, key="BBB"),
        obj(12, status="expired", disabled=False, instances_count=1, key="CCC"),
        obj(13, status="active", disabled=True, instances_count=5, key="DDD"),
    ],
    "license-key-instances": [
        obj(40, license_key_id=10, name="laptop"),
        obj(41, license_key_id=10, name="desktop"),
    ],
    "orders": [obj(20, total=1999, first_order_item={"product_id": 5}, test_mode=False)],
}


def fake_fetch_factory(data, page_size=2):
    calls = []

    def fetch(url):
        calls.append(url)
        resource = url[len(lx.API):].split("?")[0]
        page = int(url.split("p=")[1]) if "p=" in url else 1
        items = data.get(resource, [])
        chunk = items[(page - 1) * page_size: page * page_size]
        links = {}
        if page * page_size < len(items):
            links["next"] = f"{lx.API}{resource}?p={page + 1}"
        return {"data": chunk, "links": links}

    return fetch, calls


class ExportTests(unittest.TestCase):
    def test_pagination_follows_next(self):
        fetch, calls = fake_fetch_factory(FAKE)
        self.assertEqual(len(lx.list_all(fetch, "subscriptions")), 4)
        self.assertEqual(len(calls), 2)
        self.assertIn("page%5Bsize%5D=100", calls[0])

    def test_files_and_csv_flattening(self):
        fetch, _ = fake_fetch_factory(FAKE)
        with tempfile.TemporaryDirectory() as d:
            lx.export(fetch, d, log=lambda m: None)
            self.assertEqual(sorted(os.listdir(d)), sorted([f"{r}.{e}" for r in lx.RESOURCES for e in ("json", "csv")] + ["REPORT.md"]))
            with open(os.path.join(d, "orders.csv")) as fh:
                row = next(csv.DictReader(fh))
            self.assertEqual(json.loads(row["first_order_item"]), {"product_id": 5})
            with open(os.path.join(d, "discounts.csv")) as fh:
                self.assertEqual(fh.read().strip(), "id")

    def test_bad_key_leaves_no_folder(self):
        def fetch(url):
            raise lx.ApiError("401")
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "ls-backup")
            with self.assertRaises(lx.ApiError):
                lx.export(fetch, out, log=lambda m: None)
            self.assertFalse(os.path.exists(out))

    def test_report(self):
        data = {r: [] for r in lx.RESOURCES}
        data.update(FAKE)
        rep = lx.build_report(data)
        self.assertIn("3 subscription(s)", rep)          # 2 active + 1 past_due
        self.assertIn("paid through paypal: 1", rep)
        self.assertIn("paid through stripe: 2", rep)
        self.assertIn("1 PayPal subscriber(s) will have to start a new subscription with a card or another "
                      "supported payment method before it can move. Their emails are in subscriptions.csv.", rep)
        self.assertIn("| license-key-instances | 2 |", rep)
        self.assertIn("2 key(s) not expired or disabled, with 2 activation(s)", rep)
        self.assertNotIn("test_mode = true", rep)

    def test_report_empty_store(self):
        rep = lx.build_report({r: [] for r in lx.RESOURCES})
        self.assertEqual(rep.count("None."), 2)

    def test_test_mode_warning(self):
        rep = lx.build_report({"orders": [obj(1, test_mode=True)]})
        self.assertIn("test_mode = true", rep)


class FetcherTests(unittest.TestCase):
    def http_error(self, code, retry=None):
        headers = {"Retry-After": retry} if retry else {}
        return urllib.error.HTTPError("u", code, "x", headers, io.BytesIO(b'{"errors":[]}'))

    def test_retries_429_then_succeeds(self):
        ok = mock.MagicMock()
        ok.__enter__.return_value.read.return_value = b'{"data": [], "links": {}}'
        sleeps = []
        with mock.patch("urllib.request.urlopen", side_effect=[self.http_error(429, "3"), ok]):
            fetch = lx.make_fetcher("k", sleep=sleeps.append)
            self.assertEqual(fetch(lx.API + "stores"), {"data": [], "links": {}})
        self.assertIn(3.0, sleeps)

    def test_auth_error_is_raised(self):
        with mock.patch("urllib.request.urlopen", side_effect=self.http_error(401)):
            with self.assertRaises(lx.ApiError):
                lx.make_fetcher("k", sleep=lambda s: None)(lx.API + "stores")

    def test_sends_bearer_and_jsonapi_headers(self):
        ok = mock.MagicMock()
        ok.__enter__.return_value.read.return_value = b"{}"
        with mock.patch("urllib.request.urlopen", return_value=ok) as m:
            lx.make_fetcher("secret", sleep=lambda s: None)(lx.API + "stores")
        req = m.call_args[0][0]
        self.assertEqual(req.get_header("Authorization"), "Bearer secret")
        self.assertEqual(req.get_header("Accept"), "application/vnd.api+json")

    def test_missing_key(self):
        with mock.patch.dict(os.environ, {"LEMONSQUEEZY_API_KEY": ""}):
            self.assertEqual(lx.main([]), 2)


if __name__ == "__main__":
    unittest.main()
