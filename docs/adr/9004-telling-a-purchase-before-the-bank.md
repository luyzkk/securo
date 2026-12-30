# 9004. A purchase can be told before the bank brings it, and the charge joins it

- Status: Accepted
- Date: 2026-12-29
- Origin: the owner of this fork (luyzkk/securo)
- Extends: [9001](9001-month-leftover-and-its-alert.md), [9002](9002-asking-what-a-purchase-was.md)

## Context

A bank often names a purchase by the person behind the store, or by the wallet that paid it. ADR 9002 asks afterwards, when the person has to remember. They know what it was at the counter, and the leftover (ADR 9001) should drop at that moment, not when the bank sends the charge days later.

A manual entry already did half of that. The sync joins a bank charge to one only when their texts agree, and the reason to tell a purchase is that they will not: the charge would come in as a second purchase and count twice.

## Decision

- **A told purchase is an ordinary manual entry with a mark** (`TOLD_KEY` in `raw_data`). Every total, month and bill counts it with no new rule, and there is no migration. `tell` in `backend/app/services/told_purchase_service.py` splits an installment purchase into its rows, the first posted and the others pending.
- **The sync joins the charge by account, day and amount, not by text.** `find_for_charge` accepts up to 3 days apart, the same installment and the same price, in what the account paid. The text only picks between two told alike.
- **It runs last**, on a charge that is not a row already held, the other half of a pending one, a generated recurring bill or a bill due. Those are recognised by more than the amount.
- **Until its charge comes it is never half of a transfer**: the person said it is a purchase, and money of the same amount received in another account says nothing about it.
- **Once one installment joined, the next ones of the same store and price join on any day.** Banks move a billed installment by weeks, and some send its own day as the purchase day.
- **On a credit card a fee is accepted**, up to 10% at once and 25% in installments, because a wallet paid by card adds its own, and up to 40% on a charge the bank puts on a later bill ([9005](9005-the-bill-the-bank-announces.md)).
- **Charges that may be a told purchase are looked at last** (`in_joining_order`): the first installment before the next, the exact price before one with a fee. Otherwise the order the bank lists them in would change the total.
- **What it was is the person's; what was charged is the bank's.** The description and the category stay. The amount, the date, the installment dates, the status and the bill become the bank's.
- **When the bank came first, the person decides.** `tell` stores nothing and answers with the charges it may be. They pick one, which takes the description and the category, with its later installments, or say it is another purchase.
- **What is still waiting is listed** (`waiting`), for connected accounts, by the installments no charge joined, once the day of one has come. Deleting it there takes only those. Nothing expires by itself: a purchase the bank never charges is for the person to judge.
- **Routes**: `GET /api/told-purchases` (a viewer may read) and `POST /api/told-purchases` (needs write access). Both are closed to access tokens (ADR 0012).
- **Screen**: a second button on `MonthLeftoverWidget`, for who can write and outside a collection, opens `frontend/src/components/told-purchase-dialog.tsx`.

## Consequences

- With two purchases of about the same price on the same card within 3 days, a charge can take the wrong one's description. Each charge takes one purchase, so the total stays right. The same goes for a transfer to another account of theirs.
- On a debit card whose purchases the bank also lists on the account, the copy set aside is the card's, which holds the description and the category.
- A purchase whose charge differs by more than the fee, or arrives more than 3 days apart, stays in the waiting list and counts together with the charge until it is deleted. The screen says so.
- A purchase split between people keeps the shares it was given when the bank's amount differs, as with any amount a sync corrects.
- Telling a purchase that is also a recurring bill counts it twice: the charge goes to the bill.
- A bank that does not number its installments brings them as separate purchases, which join nothing.
- Importing a statement file, and the first import of a new connection, do not join told purchases. Only the sync does. The dialog says so on an account with no bank connected.
- A message or a photo can reuse `tell` later; reading either is not part of this decision.

## Enforced by

- `backend/tests/test_told_purchases.py`: real syncs over told purchases, at once and in installments, with and without a fee, on both ways banks date installments, and the charge that came first.
- `frontend/src/components/told-purchase-dialog.test.tsx`, `frontend/src/components/dashboard-widgets.test.tsx`.
