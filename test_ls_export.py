import csv
import io
import json
import os
import tempfile
import unittest
import email.message
import urllib.error
import urllib.request
import urllib.response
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
        with mock.patch.object(lx.OPENER, "open", side_effect=[self.http_error(429, "3"), ok]):
            fetch = lx.make_fetcher("k", sleep=sleeps.append)
            self.assertEqual(fetch(lx.API + "stores"), {"data": [], "links": {}})
        self.assertIn(3.0, sleeps)

    def test_auth_error_is_raised(self):
        with mock.patch.object(lx.OPENER, "open", side_effect=self.http_error(401)):
            with self.assertRaises(lx.ApiError):
                lx.make_fetcher("k", sleep=lambda s: None)(lx.API + "stores")

    def test_sends_bearer_and_jsonapi_headers(self):
        ok = mock.MagicMock()
        ok.__enter__.return_value.read.return_value = b"{}"
        with mock.patch.object(lx.OPENER, "open", return_value=ok) as m:
            lx.make_fetcher("secret", sleep=lambda s: None)(lx.API + "stores")
        req = m.call_args[0][0]
        self.assertEqual(req.get_header("Authorization"), "Bearer secret")
        self.assertEqual(req.get_header("Accept"), "application/vnd.api+json")

    def test_unsafe_audit_is_a_message_not_a_traceback(self):
        def fetch(url):
            return {"data": [], "links": {}, "meta": {"page": {"total": 0}}}
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"LEMONSQUEEZY_API_KEY": "k"}), \
                mock.patch.object(lx, "make_fetcher", return_value=fetch), \
                mock.patch.object(lx, "build_audit", return_value={"format": 1, "stores": "jane@example.com"}), \
                mock.patch("sys.stderr", err):
            out = os.path.join(tmp, "a")
            self.assertEqual(lx.main(["--audit", "--out", out]), 1)
            self.assertFalse(os.path.exists(out))
        self.assertIn("ls_export: audit would contain a value outside the fixed lists", err.getvalue())
        self.assertNotIn("Traceback", err.getvalue())
        self.assertNotIn("jane@example.com", err.getvalue())

    def test_refusal_names_only_known_keys(self):
        for audit in ({"jane@example.com": 1}, {"stores": [{"jane@example.com": "x"}]},
                      {"stores": {"by_status": {"jane@example.com": 1}}}):
            with self.assertRaises(lx.UnsafeAuditError) as cm:
                lx.check_no_free_text(audit)
            self.assertNotIn("jane", str(cm.exception))
            self.assertIn("<key>", str(cm.exception))
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {"LEMONSQUEEZY_API_KEY": "k"}), \
                mock.patch.object(lx, "make_fetcher", return_value=lambda url: {"data": [], "links": {}, "meta": {"page": {"total": 0}}}), \
                mock.patch.object(lx, "build_audit", return_value={"stores": [{"jane@example.com": "x"}]}), \
                mock.patch("sys.stderr", err):
            self.assertEqual(lx.main(["--audit", "--out", os.path.join(tmp, "a")]), 1)
        self.assertIn("at .stores.<key>", err.getvalue())
        self.assertNotIn("jane@example.com", err.getvalue())

    def test_missing_key(self):
        with mock.patch.dict(os.environ, {"LEMONSQUEEZY_API_KEY": ""}):
            self.assertEqual(lx.main([]), 2)



# Audit mode. Every string below that looks like customer data must never reach audit.json or AUDIT.md.
PII = ["Acme Secret Store", "acme-secret", "acme.example.org", "Jane Roe", "jane@example.com", "john@example.com",
       "38b1460a-5104-4067-a91d-77b872934d51", "XXXX-77b872934d51", "4242", "hooks.example.org", "whsec_9f8e7d",
       "Secret Pro Plan", "portal.example.net", "MacBook of Jane"]

AUDIT_FAKE = {
    "stores": [obj(1, name="Acme Secret Store", slug="acme-secret", domain="acme.example.org", country="US",
                   currency="USD", url="https://acme.example.org")],
    "products": [obj(5, name="Secret Pro Plan", status="published", buy_now_url="https://acme.example.org/buy/1"),
                 obj(8, name="Secret Pro Plan draft", status="draft")],
    "prices": [obj(7, variant_id=6, category="subscription", renewal_interval_unit="month"),
               obj(9, variant_id=10, category="one_time", renewal_interval_unit=None)],
    "subscriptions": [
        obj(1, status="active", payment_processor="stripe", variant_id=6, renews_at="2027-02-01T00:00:00.000000Z",
            user_name="Jane Roe", user_email="jane@example.com", card_last_four="4242",
            urls={"customer_portal": "https://portal.example.net/x"}),
        obj(2, status="active", payment_processor="paypal", variant_id=6, renews_at="2027-04-15T00:00:00.000000Z",
            user_name="John Doe", user_email="john@example.com"),
        obj(3, status="past_due", payment_processor="jane@example.com", variant_id=99, renews_at=None),
        obj(4, status="expired", payment_processor="stripe", variant_id=6),
        obj(5, status="Jane Roe", payment_processor="stripe", variant_id=6),
    ],
    "license-keys": [
        obj(10, status="active", disabled=False, instances_count=2, activation_limit=3, expires_at=None,
            key="38b1460a-5104-4067-a91d-77b872934d51", key_short="XXXX-77b872934d51", user_email="jane@example.com"),
        obj(11, status="inactive", disabled=False, instances_count=0, activation_limit=None,
            expires_at="2027-01-10T00:00:00.000000Z"),
        obj(12, status="expired", disabled=False, instances_count=1, activation_limit=1),
        obj(13, status="active", disabled=True, instances_count=5, activation_limit=10),
    ],
    "webhooks": [obj(70, url="https://hooks.example.org/ls", secret="whsec_9f8e7d",
                     events=["order_created", "license_key_created", "https://hooks.example.org/evil"])],
}
AUDIT_TOTALS = {"customers": 3, "orders": 7, "order-items": 7, "subscription-invoices": 4,
                "license-key-instances": 3, "discounts": 0, "files": 2}


def audit_fetch_factory(data=AUDIT_FAKE, totals=AUDIT_TOTALS):
    calls = []

    def fetch(url):
        calls.append(url)
        resource = url[len(lx.API):].split("?")[0]
        if resource in lx.AUDIT_COUNT_ONLY:
            assert "page%5Bsize%5D=1" in url, url
            return {"data": [obj(999, name="Jane Roe", user_email="jane@example.com")],
                    "links": {}, "meta": {"page": {"total": totals[resource]}}}
        return {"data": data.get(resource, []), "links": {}}

    return fetch, calls


class AuditTests(unittest.TestCase):
    def run_audit(self, scan_dir=None):
        fetch, calls = audit_fetch_factory()
        d = tempfile.mkdtemp()
        audit = lx.run_audit(fetch, d, scan_dir, log=lambda m: None)
        with open(os.path.join(d, "audit.json"), encoding="utf-8") as fh:
            raw_json = fh.read()
        with open(os.path.join(d, "AUDIT.md"), encoding="utf-8") as fh:
            raw_md = fh.read()
        return audit, raw_json, raw_md, sorted(os.listdir(d)), calls

    def test_writes_only_the_two_audit_files(self):
        _, _, _, files, _ = self.run_audit()
        self.assertEqual(files, ["AUDIT.md", "audit.json"])

    def test_no_customer_data_in_either_file(self):
        _, raw_json, raw_md, _, _ = self.run_audit()
        for text in (raw_json, raw_md):
            for secret in PII:
                self.assertNotIn(secret, text)
        self.assertNotIn("@", raw_json)
        self.assertNotIn("http", raw_json)

    def test_count_only_resources_are_never_downloaded(self):
        _, _, _, _, calls = self.run_audit()
        for resource in lx.AUDIT_COUNT_ONLY:
            urls = [u for u in calls if u[len(lx.API):].split("?")[0] == resource]
            self.assertEqual(len(urls), 1)
            self.assertIn("page%5Bsize%5D=1", urls[0])

    def test_aggregates(self):
        a, _, _, _, _ = self.run_audit()
        self.assertEqual(a["stores"], [{"country": "US", "currency": "USD"}])
        self.assertEqual(a["products"], {"total": 2, "by_status": {"draft": 1, "published": 1}})
        self.assertEqual(a["prices"]["by_category"], {"one_time": 1, "subscription": 1})
        s = a["subscriptions"]
        self.assertEqual(s["still_billing"], 3)
        self.assertEqual(s["by_status"], {"active": 2, "expired": 1, "other": 1, "past_due": 1})
        self.assertEqual(s["still_billing_by_processor"], {"other": 1, "paypal": 1, "stripe": 1})
        self.assertEqual(s["still_billing_by_interval"], {"month": 2, "unknown": 1})
        self.assertEqual(s["still_billing_next_renewal"],
                         {"before_shutdown": 1, "none": 1, "on_or_after_shutdown": 1})
        k = a["license_keys"]
        self.assertEqual(k["by_status"], {"active": 1, "disabled": 1, "expired": 1, "inactive": 1})
        self.assertEqual((k["usable"], k["usable_activations"]), (2, 2))
        self.assertEqual(k["usable_by_activation_limit"], {"2-5": 1, "unlimited": 1})
        self.assertEqual(k["usable_expiry"], {"before_shutdown": 1, "never": 1})
        self.assertEqual(a["webhooks"], {"total": 1, "events": {"license_key_created": 1, "order_created": 1,
                                                                 "other": 1}, "test_mode": 0})
        self.assertEqual(a["counts"], AUDIT_TOTALS)

    def test_bad_country_and_currency_become_other(self):
        a = lx.build_audit({"stores": [obj(1, country="jane@example.com", currency="usd")]}, {})
        self.assertEqual(a["stores"], [{"country": "other", "currency": "other"}])

    def test_guard_refuses_free_text(self):
        a = lx.build_audit(AUDIT_FAKE, AUDIT_TOTALS)
        lx.check_no_free_text(a)
        for poison in ({"subscriptions": {"by_status": {"jane@example.com": 1}}},
                       {"stores": [{"country": "US", "currency": "USD", "name": "Acme Secret Store"}]},
                       {"stores": [{"country": "us", "currency": "USD"}]},
                       {"webhooks": {"events": {"order_created": "https://hooks.example.org"}}},
                       {"counts": {"customers": 1.5}}):
            with self.assertRaises(ValueError):
                lx.check_no_free_text({**a, **poison})

    def test_guard_runs_before_any_file_is_written(self):
        fetch, _ = audit_fetch_factory()
        with tempfile.TemporaryDirectory() as d:
            out = os.path.join(d, "ls-audit")
            leaky = lambda *args, **kw: {"stores": [{"country": "US", "currency": "USD", "email": "jane@example.com"}]}
            with mock.patch.object(lx, "build_audit", leaky):
                with self.assertRaises(ValueError):
                    lx.run_audit(fetch, out, log=lambda m: None)
            self.assertFalse(os.path.exists(out))

    def test_scan_code_counts_without_paths(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "src", "secret-client-name"))
            os.makedirs(os.path.join(root, "node_modules", "pkg"))
            with open(os.path.join(root, "src", "secret-client-name", "license.ts"), "w") as fh:
                fh.write("import { validateLicense, activateLicense } from '@lemonsqueezy/lemonsqueezy.js'\n"
                         "await validateLicense(key)\nawait activateLicense(key, 'x')\n"
                         "const sig = req.headers['x-signature']\n")
            with open(os.path.join(root, "src", "notes.txt"), "w") as fh:
                fh.write("validateLicense(\n")              # not a code file: skipped
            with open(os.path.join(root, "node_modules", "pkg", "index.js"), "w") as fh:
                fh.write("validateLicense(x)\n")            # vendored: skipped
            code = lx.scan_code(root)
            fetch, _ = audit_fetch_factory()
            d = tempfile.mkdtemp()
            a = lx.run_audit(fetch, d, root, log=lambda m: None)
            with open(os.path.join(d, "audit.json")) as fh:
                raw = fh.read()
        self.assertEqual((code["files_scanned"], code["files_with_matches"]), (1, 1))
        self.assertEqual(code["patterns"]["license_api_validate"], 1)
        self.assertEqual(code["patterns"]["license_api_activate"], 1)
        self.assertEqual(code["patterns"]["webhook_signature"], 1)
        self.assertEqual(code["patterns"]["js_sdk"], 1)
        self.assertEqual(a["code"], code)
        self.assertNotIn("secret-client-name", raw)
        self.assertNotIn("license.ts", raw)

    def test_test_mode_note(self):
        a = lx.build_audit({"subscriptions": [obj(1, status="active", test_mode=True)]}, {})
        self.assertIn("test_mode = true", lx.render_audit(a))

    def test_cli_rejects_bad_combinations(self):
        with mock.patch.dict(os.environ, {"LEMONSQUEEZY_API_KEY": "k"}):
            for argv in (["--scan-code", "."], ["--audit", "--only", "orders"], ["--audit", "--scan-code", "/no/such/dir"]):
                with mock.patch("sys.stderr", io.StringIO()):
                    with self.assertRaises(SystemExit) as cm:
                        lx.main(argv)
                self.assertEqual(cm.exception.code, 2)

    def test_cli_audit_default_folder(self):
        fetch, _ = audit_fetch_factory()
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"LEMONSQUEEZY_API_KEY": "k"}), \
                mock.patch.object(lx, "make_fetcher", lambda key: fetch), mock.patch("sys.stdout", io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()):
            cwd = os.getcwd()
            os.chdir(d)
            try:
                self.assertEqual(lx.main(["--audit"]), 0)
                self.assertEqual(sorted(os.listdir(os.path.join(d, "ls-audit"))), ["AUDIT.md", "audit.json"])
            finally:
                os.chdir(cwd)


class HostTests(unittest.TestCase):
    @staticmethod
    def unchecked_fetch():
        """A fetcher that checks nothing: every page points to a foreign host; fails loudly if it is followed."""
        def fetch(url):
            if not url.startswith(lx.API):
                raise AssertionError(f"followed a foreign link: {url}")
            return {"data": [obj(1)], "links": {"next": "https://evil.example/v1/x"}}
        return fetch

    def test_foreign_next_link_is_refused_and_key_not_sent(self):
        sent = []

        def urlopen(req, timeout=60):
            sent.append((req.full_url, req.get_header("Authorization")))
            resp = mock.MagicMock()
            body = {"data": [obj(1)], "links": {"next": "https://evil.example/v1/stores?page=2"}}
            resp.__enter__.return_value.read.return_value = json.dumps(body).encode()
            return resp

        with mock.patch.object(lx.OPENER, "open", side_effect=urlopen):
            fetch = lx.make_fetcher("KEY123", sleep=lambda s: None)
            with self.assertRaises(lx.ApiError):
                lx.list_all(fetch, "stores")
            with self.assertRaises(lx.ApiError):
                lx.count_total(self.unchecked_fetch(), "customers")
            with self.assertRaises(lx.ApiError):    # list_all checks the link itself, not only the fetcher
                lx.list_all(self.unchecked_fetch(), "stores")
        self.assertEqual(len(sent), 1)
        self.assertTrue(all(u.startswith(lx.API) for u, _ in sent))

    def test_fetcher_refuses_any_url_outside_the_api(self):
        with mock.patch.object(lx.OPENER, "open") as m:
            fetch = lx.make_fetcher("KEY123", sleep=lambda s: None)
            for url in ("http://api.lemonsqueezy.com/v1/stores", "https://api.lemonsqueezy.com.evil.example/v1/stores",
                        "https://user:pw@api.lemonsqueezy.com/v1/stores", "https://api.lemonsqueezy.com:8443/v1/stores",
                        "https://api.lemonsqueezy.com/v2/stores", "//evil.example/v1/stores", None):
                with self.assertRaises(lx.ApiError):
                    fetch(url)
        m.assert_not_called()

    def test_redirect_to_a_foreign_host_is_refused_before_the_second_request(self):
        handler = next(h for h in lx.OPENER.handlers if isinstance(h, urllib.request.HTTPRedirectHandler))
        self.assertIsInstance(handler, lx.ApiOnlyRedirects)
        req = urllib.request.Request(lx.API + "stores", headers={"Authorization": "Bearer KEY123"})
        for target in ("https://evil.example/steal", "http://api.lemonsqueezy.com/v1/stores",
                       "//evil.example/v1/stores", "https://api.lemonsqueezy.com:8443/v1/stores"):
            with self.assertRaises(lx.ApiError):
                handler.redirect_request(req, None, 302, "Found", {}, target)
        same = handler.redirect_request(req, None, 301, "Moved", {}, lx.API + "stores?page=2")
        self.assertEqual(same.full_url, lx.API + "stores?page=2")

    def test_redirect_end_to_end_sends_nothing_to_the_foreign_host(self):
        sent = []

        class Server(urllib.request.BaseHandler):
            handler_order = 100      # answers before the real HTTPS handler; nothing leaves the machine
            def https_open(self, req):
                sent.append((req.full_url, req.get_header("Authorization")))
                fp = io.BytesIO(b"")
                headers = email.message.Message()
                headers["Location"] = "https://evil.example/steal"
                resp = urllib.response.addinfourl(fp, headers, req.full_url, 302)
                resp.msg = "Found"
                return resp

        opener = urllib.request.build_opener(lx.ApiOnlyRedirects, Server)
        with mock.patch.object(lx, "OPENER", opener):
            with self.assertRaises(lx.ApiError):
                lx.make_fetcher("KEY123", sleep=lambda s: None)(lx.API + "stores")
        self.assertEqual(sent, [(lx.API + "stores", "Bearer KEY123")])

    def test_count_total_without_meta_pages_through(self):
        fetch, calls = fake_fetch_factory(FAKE)
        self.assertEqual(lx.count_total(fetch, "customers"), 3)
        self.assertEqual(len(calls), 3)          # one-object probe, then two pages of 2


class OddValueTests(unittest.TestCase):
    def test_non_numbers_and_non_dates_become_unknown(self):
        data = {
            "subscriptions": [obj(1, status="active", renews_at="eve.secret@x.org"),
                              obj(2, status="active", renews_at="2027-01-05T00:00:00Z"),
                              obj(3, status="active", renews_at=12345)],
            "license-keys": [obj(10, status="active", instances_count="eve@x.org", activation_limit="Mallory",
                                 expires_at="not a date"),
                             obj(11, status="active", instances_count=3, activation_limit=True, expires_at=None)],
        }
        a = lx.build_audit(data, {})
        lx.check_no_free_text(a)
        self.assertEqual(a["subscriptions"]["still_billing_next_renewal"], {"before_shutdown": 1, "unknown": 2})
        k = a["license_keys"]
        self.assertEqual((k["usable_activations"], k["usable_activations_unknown"]), (3, 1))
        self.assertEqual(k["usable_by_activation_limit"], {"unknown": 2})
        self.assertEqual(k["usable_expiry"], {"never": 1, "unknown": 1})
        text = json.dumps(a) + lx.render_audit(a)
        for secret in ("eve.secret", "eve@x.org", "Mallory", "not a date", "12345"):
            self.assertNotIn(secret, text)
        self.assertIn("activation count that isn't a number: 1", lx.render_audit(a))

    def test_full_report_survives_a_non_numeric_activation_count(self):
        rep = lx.build_report({"license-keys": [obj(1, status="active", instances_count="eve@x.org"),
                                                obj(2, status="active", instances_count=2)]})
        self.assertIn("2 key(s) not expired or disabled, with 2 activation(s)", rep)

if __name__ == "__main__":
    unittest.main()
