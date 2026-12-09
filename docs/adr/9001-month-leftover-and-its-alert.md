# 9001. A month's leftover is the dashboard's expected income minus its expected spending, with an alert when it is short

- Status: Accepted
- Date: 2026-12-09
- Origin: the owner of this fork (luyzkk/securo), who ran this number on a spreadsheet
- Extends: [0018](0018-transfers-and-card-accounting.md), [0041](0041-in-app-notifications.md)

## Context

The owner plans each month the way his spreadsheet does: add up what comes in, take out the fixed expenses, and spend what is left, watching the number go down with every purchase until it turns negative. His month is the month a card bill is paid, not the month of the purchase.

Securo had the parts and not the number. The dashboard summary already totals a month's expected income and spending: what posted, what is pending or dated ahead (a card purchase waiting for its bill, an installment) and the recurring entries not generated yet. With `credit_card_accounting_mode` set to `accrual` (ADR 0018), a card purchase counts in the month its bill is due. Budgets alert per category, by calendar month, on what was spent and never on the projection. Nothing said "this month ends short", and nothing said it again as it got worse.

A separate plan (typed income and fixed lines, as on the spreadsheet) was considered and dropped: a fixed expense paid by card would count twice, once as a typed line and once as the purchase, and the typed lines would drift from what the bank reports.

## Decision

- **One number, read from the dashboard.** `month_leftover` in `backend/app/services/month_leftover_service.py` returns a month's expected income and spending from `dashboard_service.get_summary` (`projected_income_primary`, `projected_expenses_primary`) and their difference. It adds no rule of its own about what counts as income or expense, so the leftover and the dashboard cannot disagree. `upcoming` returns the current month and the two after it: a card purchase made today is due in one of them.
- **Salaries and fixed expenses are recurring entries.** They are what makes a month ahead have income and fixed spending before anything posts. Installments and card purchases are real rows and need nothing typed.
- **Notification** (ADR 0041, a condition): `month_overspent`, no module, told to everyone in the workspace like budgets (`writers=False`), each in their display currency. `_check_month_leftover` in `backend/app/services/notification_service.py` wants one per month of `upcoming` whose expected income is above zero and whose leftover is below zero, with `dedup_key` `month_overspent:<month>` and `data` `month`, `income`, `expenses`, `short`, `currency`. `newest` is the shortfall in cents, zero padded: `_reconcile` tells it again when the shortfall grows, reminds after a week like the other conditions, and resolves it when the month is back at zero or above. It reads stored exchange rates only (ADR 0016).
- **A month with no expected income is never told.** Without income there is no plan to be short of, and every workspace that does not keep its pay as a recurring entry would be told about every future month. A workspace with no income in sight at all (`_income_in_sight`: no active recurring income and no money in since the month began) is not read: two cheap queries instead of the summaries.
- **Widget.** `MonthLeftoverWidget` in `frontend/src/components/dashboard-widgets.tsx` (`month-leftover` in `frontend/src/lib/library.ts`, optional) shows the selected month's leftover with its two totals, and the leftover of the next two months, each a link to the dashboard on that month. It reads the same summary queries as the dashboard. A month with no expected income says so and points at recurring entries.

## Consequences

- Where income is in sight, the check reads three dashboard summaries per member, per workspace, every hour (`evaluate-notifications-hourly`). It is the heaviest of the notification checks; a large instance would want a lighter read.
- Any growth of the shortfall tells again, a cent included, and the figure is the dashboard's own estimate where an exchange rate is missing. Both are fine for one household in one currency and would want a minimum step and the `fx_fallback` flag elsewhere.
- The alert follows the hourly evaluation, so it comes up to an hour after the purchase lands, and a purchase lands when the bank sync brings it.
- A shortfall that shrinks and then grows again is told again only once it passes the deepest one already told, or after a week.
- In `cash` mode the number is by purchase date. The owner's method needs `accrual`, and cards without a close day and a due day report an unbilled purchase on its own date (`compute_effective_date`).
- Income counts in the month of its date. A salary paid in the last days of a month to cover the next month's bills counts in the month it was paid.
- This ADR is numbered from 9001 so it never collides with the original project's sequence.

## Enforced by

- `backend/tests/test_month_leftover.py`: the leftover from recurring entries and dated rows, the month a card purchase counts in under each accounting mode, the notification told, told again when deeper, resolved on recovery, and never told without expected income.
- `backend/tests/test_notifications.py`: the kind is offered in every workspace and to viewers.
- `frontend/src/components/dashboard-widgets.test.tsx`, `frontend/src/lib/notification-text.test.ts`, `frontend/src/hooks/use-notifications.test.tsx`.
