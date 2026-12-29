# 9003. A purchase can be previewed: each month's leftover, without it and with it

- Status: Accepted
- Date: 2026-12-29
- Origin: the owner of this fork (luyzkk/securo)
- Extends: [9001](9001-month-leftover-and-its-alert.md)

## Context

The owner decides on a purchase by what it does to the months it is paid in. The leftover (ADR 9001) shows those months only after the purchase lands, by when it is made. On a card that closes before the next pay, a purchase in installments touches months that are easy to get wrong by hand: which bill it falls on depends on the close day, and the owner's month is the month the bill is paid.

Recording the purchase as pending and deleting it afterwards was considered and dropped: a forgotten one would stay in every total, and a bank sync could match it to a real charge.

## Decision

- **Nothing is stored.** `preview` in `backend/app/services/purchase_preview_service.py` splits the price into installments a month apart from today, places each in a month, and subtracts it from that month's `month_leftover`. Those months are the dashboard's own numbers, so the preview adds no rule about income or spending.
- **An installment falls where the real one would.** With `credit_card_accounting_mode` set to `accrual` and a credit card, `compute_effective_date` gives the month its bill is paid; otherwise it is the installment's own date. The test creates the same purchase with `create_installment_series` and requires every month to end where the preview said.
- **The price is typed whole, interest included, in the display currency.** Wallets and shops show the final total before charging, and guessing a rate would make the number wrong. There is no exchange rate to resolve.
- **Route**: `GET /api/purchase-preview` (`amount`, `installments`, `account_id`). Without `account_id` the purchase is paid today. It only reads, so a viewer may ask. It is closed to access tokens (ADR 0012).
- **Twelve months are listed** (`MONTHS_SHOWN`): each is a whole dashboard summary, about a quarter of a second on a year of real data. What is still to pay after them comes as `later_cost` and `last_month`, said right under the verdict, which only speaks for the months listed.
- **A month without expected income is listed and not judged**, as in ADR 9001: there is no plan for it to be short of.
- **Screen**: a button on `MonthLeftoverWidget` opens `frontend/src/components/purchase-preview-dialog.tsx`. It is not offered inside a collection, whose months are not the ones previewed. The card has to be chosen each time, because two cards can put the same purchase in different months.

## Consequences

- The answer is as good as the projection: what the bank has not sent and what nobody typed is not in it. The dialog says what it counts.
- The bank may put a purchase made near the close on the other bill. The preview follows the card's configured days.
- A photo or a message can reuse the service later; reading either is not part of this decision.

## Enforced by

- `backend/tests/test_purchase_preview.py`: the preview against the real purchase in both accounting modes, on a card and off it, the cents, the months past the twelfth, the bill's month around the close day, and nothing stored.
- `frontend/src/components/purchase-preview-dialog.test.tsx`, `frontend/src/components/dashboard-widgets.test.tsx`.
