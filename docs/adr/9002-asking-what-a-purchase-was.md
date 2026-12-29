# 9002. A category can mean "to identify": its new purchases are asked about, and the answer is the category they move to

- Status: Accepted
- Date: 2026-12-29
- Origin: the owner of this fork (luyzkk/securo), who pays through a wallet that charges a credit card
- Extends: [0041](0041-in-app-notifications.md)

## Context

A purchase paid through a wallet reaches the card with the wallet's name, and the wallet's own bank connection reports a top-up, not the store. No rule and no agent can tell a grocery run from a taxi out of that text: only the person who paid knows, and knows it best in the days right after.

Rules can already gather those purchases in one category. What was missing is the question while it is fresh, and a place to answer it without hunting for the row in the transactions list. The category suggestions of [0076](0076-an-agent-for-what-the-rules-miss.md) are the opposite case: they propose an answer from the text, and here the text has none.

## Decision

- **The workspace picks one category that asks.** Off until then. Which purchases land there is the rules' job, so nothing here names a bank or a wallet. The choice is kept in `app_settings` under `purchase_questions:<workspace id>` as the category and `since`, the day it was chosen: earlier purchases are never asked about. Choosing another category starts over from that day; a deleted category asks nothing. No table and no migration, so the fork adds nothing to the original project's migration line.
- **Waiting is a reading, not a record.** `waiting` in `backend/app/services/purchase_question_service.py` returns the money-out rows that sit in the category from `since` to today, leaving out ignored rows, transfers and rows split by category. Moving the purchase anywhere, from any screen, answers it.
- **A purchase in installments is one question**, asked by the earliest installment that waits. The answer moves the later ones too. Banks give the purchase no id, so they are matched by account, purchase day, number of installments and an amount within the cents the division leaves over, one row per installment.
- **The answer is a category**, set with `transaction_service.bulk_update_category`, like a change made by hand in the transactions list. It is refused when the purchase no longer waits (404) and when it names the category that asks (400).
- **Notification** (ADR 0041, a condition): `purchase_unidentified`, module `rules`, writers only, one per purchase with `transaction_id`, `name`, `date` (the day it was bought, also for a later installment), `amount`, `currency` and `installments`. It resolves when the purchase leaves the category. An answer and a change of category update it at once (`purchase_questions_changed`); everything else follows the hourly evaluation.
- **Routes** in `backend/app/api/purchase_questions.py`, behind the `rules` module and its write gate, closed to access tokens (ADR 0012).
- **Screen.** `PurchaseQuestionsQueue` heads the waiting list of the rules page and counts in its badge; `PurchaseQuestionsRow` below the rules chooses the category.

## Consequences

- The notice comes with the bank: after the sync that brings the purchase, and up to an hour after it.
- A bank that brings installments month by month delivers the later ones after the answer. The rule files each in the asking category and it is asked about again, once a month.
- Some banks date each installment by itself instead of by the purchase. Its later ones cannot be told from those of an older purchase, so only the first is asked about and moved; the others stay in the asking category until moved by hand.
- A purchase made before `since` is not asked about, even when the bank reports it later.
- "Reset and reapply" on the rules page overwrites categories set by hand, answers included, and those purchases are asked about again.
- The setting is not in the workspace backup: after a restore the category is chosen again.
- One category per workspace. Two wallets share it.
- Only the app shows the notice for now. Channels outside it (`notification_channels.py`) can carry the same kind later.

## Enforced by

- `backend/tests/test_purchase_questions.py`: nothing asked while off or about older purchases, one notice per new purchase, what is left out, the answer and its installments, the refusals, the workspace boundary and the viewer.
- `backend/tests/test_operator_close_account.py`: closing an account deletes the setting.
- `backend/tests/test_notifications.py`: the kind is offered to writers.
- `frontend/src/components/purchase-questions-queue.test.tsx`, `frontend/src/components/purchase-questions-row.test.tsx`, `frontend/src/hooks/use-purchase-questions.test.tsx`, `frontend/src/lib/notification-text.test.ts`.
