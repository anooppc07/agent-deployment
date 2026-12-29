---
name: request-rules
description: Checks whether a service request is within the request rules (type, number of items, notice period). Use when someone gives a request type, an item count or a notice period and asks whether it is allowed, or asks what the limits are.
---
# Request rules check

1. Read the limits for the request type (standard, priority, bulk) in `references/limits.md`.
2. When the request has numbers, run `scripts/check_request.py` to compare them with the limits:
   `python scripts/check_request.py --type <standard|priority|bulk> --items <items> --notice <working days>`
   It prints JSON: `allowed`, `max_items`, `min_notice_days` and `problems`.
3. Answer in two or three sentences: allowed or not, the limit that applies (quote it as in `references/limits.md`),
   and what to change if it is not allowed.
4. If the type, the item count or the notice period is missing, ask for it. Do not assume a value.

Never submit, change or approve a request: say only whether it is within the rules.
