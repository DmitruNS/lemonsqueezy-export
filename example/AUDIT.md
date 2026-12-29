# Lemon Squeezy audit summary

Counts only. This file and audit.json hold no names, emails, license keys, URLs or store names, so you can send them to someone helping with the move.

Lemon Squeezy stops processing payments, including subscription renewals, on 2027-03-31.

## Stores

- country US, currency USD

Stripe Managed Payments is open only to businesses in the locations on https://docs.stripe.com/payments/managed-payments/eligibility. Check your country there.

## Catalog

- products: 2 (draft 1, published 1)
- prices by category: one_time 1, subscription 1
- files: 2. Lemon Squeezy's migration docs (https://docs.lemonsqueezy.com/migration) say Managed Payments doesn't deliver files, links or license keys.

## Subscriptions

- all: 5 (active 2, expired 1, other 1, past_due 1)
- still billing: 3
- still billing, by payment processor: other 1, paypal 1, stripe 1
- still billing, by interval: month 2, unknown 1
- still billing, next renewal: before_shutdown 1, none 1, on_or_after_shutdown 1

Lemon Squeezy's migration docs (https://docs.lemonsqueezy.com/migration) say PayPal subscriptions can't migrate.

## License keys

- all: 4 (active 1, disabled 1, expired 1, inactive 1)
- usable (active or inactive, not disabled): 2, with 2 activation(s)
- usable, by activation limit: 2-5 1, unlimited 1
- usable, expiry: before_shutdown 1, never 1

## Webhooks

- endpoints: 1
- events: license_key_created 1, order_created 1, other 1

## Other counts

- customers 3, orders 7, order-items 7, subscription-invoices 4, license-key-instances 3, discounts 0, files 2
