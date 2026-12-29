# lemonsqueezy-export

Lemon Squeezy stops processing payments, including subscription renewals, on March 31, 2027. This script downloads everything your store has through the Lemon Squeezy API and writes a short report on what can move to a new provider and what needs its own plan.

One Python file, no dependencies, Python 3.8 or newer.

```
export LEMONSQUEEZY_API_KEY=...     # create one at app.lemonsqueezy.com/settings/api
python ls_export.py --out ls-backup
```

## Why not the dashboard export

The Export button on the Orders page emails you one CSV of orders. It has no subscriptions, no license keys and no activations ([Lemon Squeezy docs](https://docs.lemonsqueezy.com/help/orders/exporting-orders)). This script pulls 13 resources:

`stores`, `products`, `variants`, `prices`, `discounts`, `customers`, `orders`, `order-items`, `subscriptions`, `subscription-items`, `subscription-invoices`, `license-keys`, `license-key-instances`

Each one is saved twice: `<resource>.json` with the objects exactly as the API returns them, and `<resource>.csv` with one row per object for a spreadsheet.

## The report

`REPORT.md` answers the questions that decide how hard the move is. This is the report for the test data in `example/`:

```
## Subscriptions that still bill

3 subscription(s) in status on_trial, active, paused, past_due or unpaid.

- paid through paypal: 1
- paid through stripe: 2

Lemon Squeezy's migration docs say PayPal subscriptions can't migrate. 1 PayPal subscriber(s) will have to start a new subscription with a card or another supported payment method before it can move. Their emails are in subscriptions.csv.

## License keys

2 key(s) not expired or disabled, with 2 activation(s).

Lemon Squeezy's migration docs say Managed Payments doesn't deliver files, links or license keys. ...
```

The full file is [example/REPORT.md](example/REPORT.md).

## Audit mode

`--audit` writes two small files instead of the full export, for when you want someone else to look at your store without handing over customer data:

```
export LEMONSQUEEZY_API_KEY=...
python ls_export.py --audit                       # writes ls-audit/audit.json and ls-audit/AUDIT.md
python ls_export.py --audit --scan-code ./my-app  # also counts Lemon Squeezy calls in your source
```

Both files hold counts only ([example/AUDIT.md](example/AUDIT.md)): stores by country and currency, products and prices by type, subscriptions by status, payment processor, billing interval and whether the next renewal falls before March 31, 2027, license keys by status, activation limit and expiry, webhook endpoints and the events they listen to, and totals for customers, orders, invoices, activations, discounts and files.

What keeps customer data out:

- Customers, orders, order items, invoices, activations, discounts and files are counted from the API's page total (`meta.page.total`, requested with a one-object page). If a response has no page total, the script pages through that list and counts the objects without keeping or saving them.
- Every text value in `audit.json` comes from a fixed list in the script (statuses, event names, two-letter country and three-letter currency codes). Anything else is counted as `other`.
- Before writing, the script checks the whole audit against those lists and stops without writing anything if a value doesn't fit.
- `--scan-code` reports how many times each kind of call appears and how many files have one. No file names, paths or lines.

Lemon Squeezy's API docs list no permission settings for keys, so treat a key as able to do everything your account can. Create a separate key for the run and delete it in Settings » API afterwards.

## What Lemon Squeezy's own migration covers

From the [shutdown post](https://www.lemonsqueezy.com/blog/saying-goodbye-to-lemon-squeezy) (November 16, 2026) and the [migration docs](https://docs.lemonsqueezy.com/migration), as of December 24, 2026:

- The guided migration moves products, customers and eligible subscriptions to Stripe Managed Payments.
- PayPal subscriptions can't migrate.
- Only card subscriptions can move to a provider other than Stripe Managed Payments.
- Managed Payments doesn't deliver files, links or license keys.
- Managed Payments is open only to businesses based in 37 supported locations ([Stripe's eligibility page](https://docs.stripe.com/payments/managed-payments/eligibility)). If yours isn't one of them, you need another provider.
- Lemon Squeezy recommends starting the migration by mid-January 2027.

So two groups of sellers need more than the guided tool: anyone whose app checks license keys against Lemon Squeezy, and anyone outside the Managed Payments locations. Either way, have your own copy of the data first.

## Notes

- Use a live-mode API key. A test-mode key returns your test store, and the report warns if it sees test objects.
- Links from API responses are followed only when they point to `https://api.lemonsqueezy.com/v1/`; anything else stops the run before a request is made, so the key isn't sent elsewhere. The same check applies to HTTP redirects: a redirect to any other address stops the run instead of being followed.
- The script stays under the API limit of 300 calls per minute and retries on `429` and server errors.
- API keys stay in your environment. The script talks only to `api.lemonsqueezy.com`.
- The export holds customer names and emails. Keep the folder somewhere private.

## Tests

```
python -m unittest -v test_ls_export
```

## Need help with the move?

If your product depends on Lemon Squeezy license keys, I can set up a replacement key server for a fixed price: your existing keys and activations loaded from this export, your app switched to it, before March 31. I can also move subscriptions and checkout to your new provider. Open an issue titled "Migration help" with the counts from your REPORT.md or your AUDIT.md, and I'll reply with a price and a date.

Fixed prices, the $49 audit and how ordering works are on one page: https://crewzo.dev/keys/

## License

MIT
