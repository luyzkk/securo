# 9008. A WhatsApp group is a way in and out: the leftover goes there, and a purchase is told there

- Status: Accepted
- Date: 2026-12-30
- Origin: the owner of this fork (luyzkk/securo)
- Extends: [9001](9001-month-leftover-and-its-alert.md), [9004](9004-telling-a-purchase-before-the-bank.md), [0016](0016-outbound-calls-and-no-telemetry.md)

## Context

The leftover (ADR 9001) and telling a purchase at the counter (ADR 9004) both live on a screen that has to be opened. The household that uses this instance wants neither step: the leftover should arrive a couple of times a day where they already talk, and a purchase should be told by writing one line there, by either of them. A bank connection that is down makes this the only way a card's purchases get in on the day they are made.

WhatsApp offers two ways for a program to write in a group. The official API takes groups only for a verified business account and does not take a number that is in use in the ordinary app. The other is to link to a number as a device, the way WhatsApp Web does: unofficial, liable to be blocked, and it sees every conversation of that number. The owner chose the second, on their own number, knowing both.

## Decision

1. **Off by default, one switch** (ADR 0004): `WHATSAPP_ENABLED`. Off, the route is not mounted, the job is not scheduled and none of the modules is imported. The gateway is a Compose service behind the `whatsapp` profile.
2. **Securo never speaks WhatsApp.** A self-hosted gateway (WAHA) holds the session, on the internal network with no published port. Securo knows two things of it (`backend/app/services/whatsapp_gateway.py`): the request that sends a text to the group, with the gateway's API key, and how to read an event the gateway posts to `POST /api/webhooks/whatsapp`.
3. **The webhook is signed, not signed in.** The gateway signs the raw body with HMAC-SHA512 and `WHATSAPP_WEBHOOK_KEY`; nothing is parsed before the signature is checked, and an instance without a key refuses everything. The route is closed to access tokens and sits in the write-gate allowlist with this reason.
4. **One group, one workspace.** `WHATSAPP_GROUP_ID` and `WHATSAPP_WORKSPACE_ID` are instance settings: the group speaks for that workspace, as its owner. Being in the group is the permission; an event from any other conversation of the number is dropped before its text is looked at, and no message's text is logged.
5. **Securo's own messages begin with a mark** (🤖). With the person's own number the group shows them as written by that person; the mark tells them apart, and an event that the gateway says was sent through its API, or whose text begins with the mark, is never answered.
6. **A purchase is told in one line**, read without guessing (`backend/app/services/whatsapp_purchase_text.py`): a first word that means a purchase (`comprei`, `gastei`, `paguei`, `bought`, `spent`, `paid`), a price, optionally installments and a day, an account and a category named as they are named in Securo (a category also by how its name begins, when only one begins so), and the rest is the name the purchase keeps. A place may have a category's word in its name ("mercado exemplo, alimentação"), so a category named in full among other words before the first comma, where what was bought is said, gives way to one named in full alone (the card may stand beside it) or after that comma; without one to give way to, it is whichever the message names. An account or a category said a second time is a word of something else. A word that only begins the name of a category is not it after `usando`, up to the comma: that is how it was paid (`via` is left out: it also begins the name of a place). What is missing is asked for again and nothing is stored; two accounts or two categories left after that are asked about by name (first read as "the category is missing", which the first real messages showed was no help); so is a day that cannot be read or is ahead, a price that may be the whole or each part ("3x 100": "3x de 100" is each part, "300 em 3x" the whole), and any number left that nothing explains, in digits or in words ("mil e 500", "cinquenta reais"), or a day said in words that are not read ("semana passada", "sexta"): the price is the one number that remains once the account, the installments and the day are read. How many parts may be said in a word up to twelve ("em três vezes"). A message counts on the day it was written, as the gateway tells it, when it arrives up to thirty days late. Accounts that take no purchase on the screen, and categories that are hidden, ignored or treated as transfers, are not offered.
7. **It is recorded as the screen records it**, through `told_purchase_service.tell`, so the bank's charge joins it later (ADR 9004). When the bank already brought charges that may be it, nothing is stored and they are listed: the person answers with the number of the one it is, which then takes the name and the category, or says it is another purchase. That one question stays open for an hour, in `app_settings`, and a newer one replaces it; when the charge picked is no longer there, the group is told so and the question stays. The answer says what was understood and the leftover of the month it counts in; once the purchase is stored it is never answered as failed, whatever fails after.
8. **A message is handled once.** The ids of the last messages handled are kept in `app_settings`, written before the message is handled: a failure is told in the group instead of being retried, so a purchase is never recorded twice by a redelivery.
9. **The leftover goes out at set hours** (`WHATSAPP_DIGEST_HOURS`, the workspace's timezone, default 8 and 20): this month and the two after it, as on the dashboard, and how many purchases wait to be identified (ADR 9002). The job checks every five minutes and remembers the hour it sent for, so a gateway that was down gets it later the same hour. Writing `sobra` in the group gets the same text at once.
10. **A new outbound call** (ADR 0016), added to that record's table by this one:

| Call | Where | Happens only when |
| --- | --- | --- |
| WhatsApp gateway on the instance's own network, which relays to WhatsApp | `backend/app/services/whatsapp_gateway.py` | `WHATSAPP_ENABLED`; at the hours set, and in answer to a message written in the group |

## Consequences

- The gateway is third-party software with the whole WhatsApp account of that number in its hands, running where Securo runs. Whoever administers that machine can read it. The image is named in Compose and should be pinned by digest where it runs. It is told to fetch no media and to skip statuses, channels and broadcast lists, but the texts of every chat of the number still reach it.
- WhatsApp may block a number linked this way. Securo keeps working without it: the screen tells purchases and shows the leftover as before.
- The texts are in Portuguese or English by the owner's language; other languages fall back to English.
- A message with a second number is refused, so the name of a purchase cannot have one ("2 pizzas", "loja 7"), nor a word that says a number or a day ("duas pizzas", "feira de domingo"). The reader was reviewed three times and each round found a way of writing it read wrong; refusing whatever it does not read is what closes that, at the price of asking again more often. The answer always repeats the price, the parts, the account, the category and the day it took. A fraction written with a bar ("1/2 kg") reads as a date. The answer repeats what was understood, and the purchase is undone on the screen, under the purchases waiting for the bank.
- Notifications (ADR 0041) do not go to the group yet: it is not registered as a channel, and answering "what was this purchase?" (ADR 9002) there is not built.
- The Helm chart does not carry the gateway.

## Enforced by

`backend/tests/test_whatsapp_purchase_text.py` (what a message says and what it leaves unsaid) and `backend/tests/test_whatsapp_group.py` (the switch, the signature, which events are read, recording once, the charge already there, the hours).
