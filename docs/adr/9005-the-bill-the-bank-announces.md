# 9005. An unbilled card purchase counts on the later bill the bank announces

- Status: Accepted
- Date: 2026-12-30
- Origin: the owner of this fork (luyzkk/securo)
- Extends: [0018](0018-transfers-and-card-accounting.md), [9004](9004-telling-a-purchase-before-the-bank.md)

## Context

A card purchase counts in the month its bill is paid. Until the bank closes that bill and names it, the month came from the card's closing and due days alone. Some cards let a purchase be paid one or two bills later, for a fee: Nubank does it for a Pix paid with the card. Such a purchase sat in the wrong month for weeks, and the month's leftover (ADR 9001) was short by it.

Pluggy sends the month of the bill the bank expects (`creditCardMetadata.billForecastDate`), and it was stored in `raw_data` and never read.

## Decision

- **The announced month is used when it is later than the cycle's.** `unbilled_due_date` in `backend/app/services/credit_card_service.py` places the purchase on the card's due day in that month. An earlier or unreadable month is not used: one bank announces old ones.
- **A closed bill and a bill chosen by hand still win**, in the order `apply_effective_date` already had.
- **The month is read from `raw_data`, not copied to a column**, so there is no migration, and changing the card's days keeps the purchase on it.
- **A sync refiles a purchase it already holds** when the bank announces a bill for it and no closed bill is linked (`_relink_bill`).
- **A postponed charge may cost up to 40% more than the price told** and still join the told purchase (ADR 9004). The limits for other charges stay as they were.

## Consequences

- The dashboard, the reports and the budgets that count by bill move the purchase to the month it is paid. The card's own page lists it in the open cycle, by purchase date, until its bill closes.
- A told purchase, and one being previewed (ADR 9003), count on the next bill until the charge comes: nobody asks which bill it goes to.
- A purchase the sync no longer lists is refiled when its bill closes or the card's days are edited.
- A bank that announces no month keeps the cycle's.

## Enforced by

- `backend/tests/test_announced_bill.py`
