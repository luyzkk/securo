# 9009. Each card's next bills are listed, to check against the bank

- Status: Accepted
- Date: 2026-12-31
- Origin: the owner of this fork (luyzkk/securo)
- Extends: [9005](9005-the-bill-the-bank-announces.md), [9008](9008-a-whatsapp-group-as-a-way-in-and-out.md)

## Context

The owner trusts the month's leftover (ADR 9001) only as far as the cards in it match the bank. The bank's app shows one number per bill; Securo showed the card's whole debt on the dashboard and each cycle only inside the card's page, one at a time. When a connection stops sending purchases, nothing on the dashboard said so: the bill simply stayed lower than the bank's.

## Decision

- **One list, read only.** `card_bills` in `backend/app/services/card_bills_service.py` gives, for each open credit card of the workspace, the bill to pay next and the two after it (`BILLS_AHEAD`): its due date, the day it closes, and whether it is `closed` (waiting to be paid), `open` (where a purchase made today goes) or `upcoming` (holding only what is dated ahead, as installments are). The day it closes is the one the bank says in a published bill, or else the card's own closing day: a bill the bank publishes before it closes is still the open one. Nothing is stored.
- **A bill's total is what the bank bills.** Rows are placed as everywhere else, on the bill chosen by hand or else on the one `effective_date` names (ADR 9005), and counted with `counts_on_bill()` from `backend/app/services/_query_filters.py`: purchases whatever their category, refunds taken off, payments and ignored rows left out. This is the number to hold against the bank's app, not the month's spending, which leaves out categories kept out of reports.
- **A bill is a cycle of the card, not a calendar month.** The bank may publish a bill due a few days off the card's own due day, into the next month too (due on the 31st, published for the 4th). A published bill belongs to the cycle whose own due day is nearest, within 15 days, and a row is on the first bill whose last day it does not pass, that day being the later of the card's own due day and the bank's: the sync dates a billed row on the bank's due date, Securo dates an open one on the card's own.
- **Payments made ahead are not taken off.** The card's page nets them against older debt (issue #668), which takes the card's whole history; this list says under it that each total is the bill's purchases.
- **The bank's own figure stands beside it** once the bank published the bill (`CreditCardBill`): `bank_total`, and the bank's due date for that month. A difference is shown, not explained.
- **How fresh the card is, is said with it**: the day of the newest purchase the bank sent, by a connection or a file of it, and when the bank was last read for a card that comes from a connection. What the person typed or told (ADR 9004) and what Securo wrote itself, a published bill's charges among it, do not count, nor does a later part of a purchase in installments, which the bank sent when the purchase was made: what the bank's app shows after that day is what the bank has not sent.
- **A card without its closing and due days is listed without bills**, and says the days are missing.
- **Route**: `GET /api/card-bills`. It only reads, so a viewer may ask. It is closed to access tokens (ADR 0012).
- **Screen**: `CardBillsWidget` in `frontend/src/components/dashboard-widgets.tsx`, an optional dashboard widget (`card-bills` in `frontend/src/lib/library.ts`). Inside a collection it keeps to that collection's cards.
- **In the WhatsApp group** (ADR 9008), a message that begins with `faturas` or `bills` gets the same list from `bills` in `backend/app/services/whatsapp_service.py`, the bank's reading in the workspace's time.

## Consequences

- The list is as good as what reached Securo. A purchase the bank has not sent and nobody told (ADR 9004) is in the bank's number and not in this one; the newest purchase's day is there to make that visible.
- A purchase the bank postpones counts on the bill the bank announces (ADR 9005), so the open bill here can be lower than the card's open cycle on its page, which lists what was bought in the cycle.
- Two published bills for one cycle would show the later one; no bank the owner uses does that.
- When the bank closes a bill a few days off the card's own closing day, a purchase made in those days is placed by the card's own day until the bank bills it, so for those days it can count on the bill after the one shown as open.

## Enforced by

- `backend/tests/test_card_bills.py`: which bills are listed and their state around the closing day, what counts on a bill, the bank's figure and due date, a bill the bank moved into the next month or published early, the newest purchase the bank sent, the workspace boundary, and the route for a viewer and without a session.
- `backend/tests/test_whatsapp_group.py`: the list in the group, with the bank's figure and when the bank was read, for a card without its days and without cards.
- `frontend/src/components/dashboard-widgets.test.tsx`: the widget's states, the collection's cards, and the empty answers.
