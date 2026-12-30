# 9005. An unbilled card purchase counts on the bill the bank says it is on

- Status: Accepted
- Date: 2026-12-30
- Origin: the owner of this fork (luyzkk/securo)
- Extends: [0018](0018-transfers-and-card-accounting.md), [9004](9004-telling-a-purchase-before-the-bank.md)

## Context

A card purchase counts in the month its bill is paid. Until the bank closes that bill and names it, the month came from the card's closing and due days alone. Some cards let a purchase be paid one or two bills later, for a fee: Nubank does it for a Pix paid with the card. Such a purchase sat in the wrong month for weeks, and the month's leftover (ADR 9001) was short by it.

Pluggy sends the month of the bill the bank expects (`creditCardMetadata.billForecastDate`), and it was stored in `raw_data` and never read.

Itaú dates an installment that is still to come on the day its bill is due, not inside the cycle. By the card's days that date belongs to the next cycle, so every coming installment counted one month late.

## Decision

- **The announced month is used when it is later than the cycle's.** `unbilled_due_date` in `backend/app/services/credit_card_service.py` places the purchase on the card's due day in that month. An earlier or unreadable month is not used: one bank announces old ones.
- **An installment dated on the due day of the bill whose turn it is counts on that bill.** The turn comes from the day of the purchase and the installment's number. The date may be up to five days after the due day, for weekends and holidays. Any other installment follows the cycle of its own date.
- **A closed bill and a bill chosen by hand still win**, in the order `apply_effective_date` already had.
- **The month is read from `raw_data`, not copied to a column**, so there is no migration, and changing the card's days keeps the purchase on it.
- **Every sync places the open purchases again**, those of the last 120 days and those to come, listed by the bank or not (`refile_unbilled` in `backend/app/services/bill_placement_service.py`). A bank lists a purchase for some days only.
- **The card's page follows the same placement in its bills and open cycles.** A bill, or a cycle whose bill is still to come, leaves out a purchase paid on another one and takes one whose date is outside its window. The open cycle also shows a purchase postponed to a bill after it, since the page has no view for those.
- **A postponed charge may cost up to 40% more than the price told** and still join the told purchase (ADR 9004). The limits for other charges stay as they were.

## Consequences

- The dashboard, the reports and the budgets that count by bill move the purchase to the month it is paid. The total of the open cycle on the card's page includes the postponed purchases until their bill closes, so it can be higher than the month's.
- A told purchase, and one being previewed (ADR 9003), count on the next bill until the charge comes: nobody asks which bill it goes to.
- A range picked by hand on that page that starts before the newest bill closed, and the page of a card the bank sends no bills for, go by the purchase date as before. A range picked inside the open cycle is part of that cycle: a purchase the bank moved into or out of the cycle is in or out of the range too.
- A bank that announces no month keeps the cycle's.

## Enforced by

- `backend/tests/test_announced_bill.py`
