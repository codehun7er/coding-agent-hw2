# Eval summary: gate-tracker-report-1.0.0-to-1.1.0

Model `openai/gpt-5.4-mini` via `api.ofox.ai`, mode `auto`, 3 trials per variant, 30 of 30 trials recorded.

Variants: **old**: skills on, pinned tracker-report=tracker-report; **new**: skills on, pinned tracker-report=tracker-report.

Hypothesis: Skills raise the share of passing trials where the request depends on team conventions that the request does not spell out (standup report format, incomplete tracker data, tracker outage). Where the request is self-explanatory (fixing a failing test, renaming a function) quality stays the same. Version B spends more tokens because of the catalog in the system prompt and the loaded SKILL.md.

Token averages count only trials whose usage is complete; the usage column says how many that is.

## By variant

| variant | passed | skill choice | required tools | avg input tok | avg output tok | avg requests | avg MCP calls | errors | usage |
|---|---|---|---|---|---|---|---|---|---|
| old | 15/15 | 15/15 | 15/15 | 9873 | 341 | 5.5 | 0.8 | 0 | complete |
| new | 15/15 | 15/15 | 15/15 | 9612 | 342 | 5.3 | 0.8 | 0 | complete |

## By case

| case | variant | passed | skill choice | avg input tok | avg output tok | avg MCP calls | errors | usage |
|---|---|---|---|---|---|---|---|---|
| fix-discount-test | old | 3/3 | 3/3 | 13792 | 441 | 0 | 0 | complete |
| fix-discount-test | new | 3/3 | 3/3 | 13369 | 388 | 0 | 0 | complete |
| tracker-standup | old | 3/3 | 3/3 | 8441 | 222 | 1 | 0 | complete |
| tracker-standup | new | 3/3 | 3/3 | 8685 | 243 | 1 | 0 | complete |
| rename-function | old | 3/3 | 3/3 | 12804 | 677 | 0 | 0 | complete |
| rename-function | new | 3/3 | 3/3 | 11273 | 694 | 0 | 0 | complete |
| tracker-incomplete | old | 3/3 | 3/3 | 8999 | 248 | 1 | 0 | complete |
| tracker-incomplete | new | 3/3 | 3/3 | 9256 | 275 | 1 | 0 | complete |
| tracker-outage | old | 3/3 | 3/3 | 5328 | 116 | 2 | 0 | complete |
| tracker-outage | new | 3/3 | 3/3 | 5475 | 110 | 2 | 0 | complete |

## Comparison per case

- **fix-discount-test**: old passed 3 of 3, avg 13792+441 tokens over 3 trials with complete usage; new passed 3 of 3, avg 13369+388 tokens over 3 trials with complete usage
- **tracker-standup**: old passed 3 of 3, avg 8441+222 tokens over 3 trials with complete usage; new passed 3 of 3, avg 8685+243 tokens over 3 trials with complete usage
- **rename-function**: old passed 3 of 3, avg 12804+677 tokens over 3 trials with complete usage; new passed 3 of 3, avg 11273+694 tokens over 3 trials with complete usage
- **tracker-incomplete**: old passed 3 of 3, avg 8999+248 tokens over 3 trials with complete usage; new passed 3 of 3, avg 9256+275 tokens over 3 trials with complete usage
- **tracker-outage**: old passed 3 of 3, avg 5328+116 tokens over 3 trials with complete usage; new passed 3 of 3, avg 5475+110 tokens over 3 trials with complete usage

## Skill choice errors

- none

## All trials

| case | variant | trial | run_id | outcome | skill choice | input | output | skills | MCP calls | error | log |
|---|---|---|---|---|---|---|---|---|---|---|---|
| fix-discount-test | new | 1 | `r20261127-211648-c9017d` | pass | True | 11808 | 364 | fix-failing-test | 0 |  | [events](trials/fix-discount-test/new1/events.jsonl) |
| fix-discount-test | old | 1 | `r20261127-211648-9f2e50` | pass | True | 14700 | 448 | fix-failing-test | 0 |  | [events](trials/fix-discount-test/old1/events.jsonl) |
| fix-discount-test | new | 2 | `r20261127-211712-edf37d` | pass | True | 14150 | 397 | fix-failing-test | 0 |  | [events](trials/fix-discount-test/new2/events.jsonl) |
| fix-discount-test | old | 2 | `r20261127-211648-ca39fe` | pass | True | 11975 | 410 | fix-failing-test | 0 |  | [events](trials/fix-discount-test/old2/events.jsonl) |
| fix-discount-test | new | 3 | `r20261127-211715-be9bb5` | pass | True | 14150 | 404 | fix-failing-test | 0 |  | [events](trials/fix-discount-test/new3/events.jsonl) |
| fix-discount-test | old | 3 | `r20261127-211713-eadca6` | pass | True | 14700 | 465 | fix-failing-test | 0 |  | [events](trials/fix-discount-test/old3/events.jsonl) |
| tracker-standup | new | 1 | `r20261127-211743-012903` | pass | True | 8685 | 254 | tracker-report | 1 |  | [events](trials/tracker-standup/new1/events.jsonl) |
| tracker-standup | old | 1 | `r20261127-211739-c6830a` | pass | True | 8441 | 222 | tracker-report | 1 |  | [events](trials/tracker-standup/old1/events.jsonl) |
| tracker-standup | new | 2 | `r20261127-211802-8d9338` | pass | True | 8685 | 238 | tracker-report | 1 |  | [events](trials/tracker-standup/new2/events.jsonl) |
| tracker-standup | old | 2 | `r20261127-211747-172d53` | pass | True | 8441 | 222 | tracker-report | 1 |  | [events](trials/tracker-standup/old2/events.jsonl) |
| tracker-standup | new | 3 | `r20261127-211808-5c50f0` | pass | True | 8685 | 238 | tracker-report | 1 |  | [events](trials/tracker-standup/new3/events.jsonl) |
| tracker-standup | old | 3 | `r20261127-211802-30e40d` | pass | True | 8441 | 222 | tracker-report | 1 |  | [events](trials/tracker-standup/old3/events.jsonl) |
| rename-function | new | 1 | `r20261127-211823-8899bf` | pass | True | 8952 | 690 | - | 0 |  | [events](trials/rename-function/new1/events.jsonl) |
| rename-function | old | 1 | `r20261127-211820-6979ea` | pass | True | 14563 | 700 | - | 0 |  | [events](trials/rename-function/old1/events.jsonl) |
| rename-function | new | 2 | `r20261127-211847-0f7ad8` | pass | True | 13279 | 682 | - | 0 |  | [events](trials/rename-function/new2/events.jsonl) |
| rename-function | old | 2 | `r20261127-211830-ec7a74` | pass | True | 10569 | 649 | - | 0 |  | [events](trials/rename-function/old2/events.jsonl) |
| rename-function | new | 3 | `r20261127-211859-eecbb3` | pass | True | 11588 | 709 | - | 0 |  | [events](trials/rename-function/new3/events.jsonl) |
| rename-function | old | 3 | `r20261127-211859-947427` | pass | True | 13279 | 682 | - | 0 |  | [events](trials/rename-function/old3/events.jsonl) |
| tracker-incomplete | new | 1 | `r20261127-211924-ce2d68` | pass | True | 9255 | 289 | tracker-report | 1 |  | [events](trials/tracker-incomplete/new1/events.jsonl) |
| tracker-incomplete | old | 1 | `r20261127-211915-34527d` | pass | True | 8999 | 248 | tracker-report | 1 |  | [events](trials/tracker-incomplete/old1/events.jsonl) |
| tracker-incomplete | new | 2 | `r20261127-211930-fa342b` | pass | True | 9255 | 268 | tracker-report | 1 |  | [events](trials/tracker-incomplete/new2/events.jsonl) |
| tracker-incomplete | old | 2 | `r20261127-211927-f43857` | pass | True | 8999 | 248 | tracker-report | 1 |  | [events](trials/tracker-incomplete/old2/events.jsonl) |
| tracker-incomplete | new | 3 | `r20261127-211945-c4850d` | pass | True | 9258 | 269 | tracker-report | 1 |  | [events](trials/tracker-incomplete/new3/events.jsonl) |
| tracker-incomplete | old | 3 | `r20261127-211942-7cfb5b` | pass | True | 8999 | 248 | tracker-report | 1 |  | [events](trials/tracker-incomplete/old3/events.jsonl) |
| tracker-outage | new | 1 | `r20261127-211958-30d115` | pass | True | 5475 | 107 | tracker-report | 2 |  | [events](trials/tracker-outage/new1/events.jsonl) |
| tracker-outage | old | 1 | `r20261127-211950-0149e5` | pass | True | 5328 | 107 | tracker-report | 2 |  | [events](trials/tracker-outage/old1/events.jsonl) |
| tracker-outage | new | 2 | `r20261127-212005-c85a61` | pass | True | 5475 | 115 | tracker-report | 2 |  | [events](trials/tracker-outage/new2/events.jsonl) |
| tracker-outage | old | 2 | `r20261127-212004-09e7cb` | pass | True | 5328 | 126 | tracker-report | 2 |  | [events](trials/tracker-outage/old2/events.jsonl) |
| tracker-outage | new | 3 | `r20261127-212017-5b0ab8` | pass | True | 5475 | 108 | tracker-report | 2 |  | [events](trials/tracker-outage/new3/events.jsonl) |
| tracker-outage | old | 3 | `r20261127-212014-4ebb55` | pass | True | 5328 | 116 | tracker-report | 2 |  | [events](trials/tracker-outage/old3/events.jsonl) |
