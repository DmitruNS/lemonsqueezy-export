# Lemon Squeezy export report

Lemon Squeezy stops processing payments, including subscription renewals, on 2027-03-31.

## What was exported

| Resource | Objects |
|---|---|
| stores | 1 |
| products | 1 |
| variants | 1 |
| prices | 1 |
| discounts | 0 |
| customers | 3 |
| orders | 1 |
| order-items | 1 |
| subscriptions | 4 |
| subscription-items | 4 |
| subscription-invoices | 3 |
| license-keys | 4 |
| license-key-instances | 2 |

## Subscriptions that still bill

3 subscription(s) in status on_trial, active, paused, past_due or unpaid.

- paid through paypal: 1
- paid through stripe: 2

Lemon Squeezy's migration docs say PayPal subscriptions can't migrate. 1 PayPal subscriber(s) will have to start a new subscription with a card or another supported payment method before it can move. Their emails are in subscriptions.csv.

Lemon Squeezy's docs say only card subscriptions can move to a provider other than Stripe Managed Payments.

## License keys

2 key(s) not expired or disabled, with 2 activation(s).

Lemon Squeezy's migration docs say Managed Payments doesn't deliver files, links or license keys. If your app checks keys against the Lemon Squeezy license API, it needs another key server before the shutdown. license-keys.csv and license-key-instances.csv hold everything needed to load existing keys into one.
