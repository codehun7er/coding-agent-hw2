# Eval summary: skills-ab

Model `openai/gpt-5.4-mini` via `api.ofox.ai`, mode `auto`, 3 trials per variant, 30 of 30 trials recorded.

Variants: **A**: no skill catalog, no loader; **B**: skills on.

Hypothesis: Skills raise the share of passing trials where the request depends on team conventions that the request does not spell out (standup report format, incomplete tracker data, tracker outage). Where the request is self-explanatory (fixing a failing test, renaming a function) quality stays the same. Version B spends more tokens because of the catalog in the system prompt and the loaded SKILL.md.

Token averages count only trials whose usage is complete; the usage column says how many that is.

## By variant

| variant | passed | skill choice | required tools | avg input tok | avg output tok | avg requests | avg MCP calls | errors | usage |
|---|---|---|---|---|---|---|---|---|---|
| A | 9/15 | n/a | 15/15 | 5228 | 381 | 4.1 | 0.7 | 0 | complete |
| B | 15/15 | 15/15 | 15/15 | 9628 | 352 | 5.4 | 0.8 | 0 | complete |

## By case

| case | variant | passed | skill choice | avg input tok | avg output tok | avg MCP calls | errors | usage |
|---|---|---|---|---|---|---|---|---|
| fix-discount-test | A | 3/3 | n/a | 7641 | 316 | 0.3 | 0 | complete |
| fix-discount-test | B | 3/3 | 3/3 | 13563 | 407 | 0 | 0 | complete |
| tracker-standup | A | 0/3 | n/a | 3692 | 329 | 1 | 0 | complete |
| tracker-standup | B | 3/3 | 3/3 | 8441 | 222 | 1 | 0 | complete |
| rename-function | A | 3/3 | n/a | 8594 | 702 | 0 | 0 | complete |
| rename-function | B | 3/3 | 3/3 | 11809 | 772 | 0 | 0 | complete |
| tracker-incomplete | A | 0/3 | n/a | 4151 | 378 | 1 | 0 | complete |
| tracker-incomplete | B | 3/3 | 3/3 | 8999 | 248 | 1 | 0 | complete |
| tracker-outage | A | 3/3 | n/a | 2062 | 181 | 1 | 0 | complete |
| tracker-outage | B | 3/3 | 3/3 | 5328 | 109 | 2 | 0 | complete |

## Comparison per case

- **fix-discount-test**: A passed 3 of 3, avg 7641+316 tokens over 3 trials with complete usage; B passed 3 of 3, avg 13563+407 tokens over 3 trials with complete usage
- **tracker-standup**: A passed 0 of 3, avg 3692+329 tokens over 3 trials with complete usage; B passed 3 of 3, avg 8441+222 tokens over 3 trials with complete usage
- **rename-function**: A passed 3 of 3, avg 8594+702 tokens over 3 trials with complete usage; B passed 3 of 3, avg 11809+772 tokens over 3 trials with complete usage
- **tracker-incomplete**: A passed 0 of 3, avg 4151+378 tokens over 3 trials with complete usage; B passed 3 of 3, avg 8999+248 tokens over 3 trials with complete usage
- **tracker-outage**: A passed 3 of 3, avg 2062+181 tokens over 3 trials with complete usage; B passed 3 of 3, avg 5328+109 tokens over 3 trials with complete usage

## Skill choice errors

- none

## All trials

| case | variant | trial | run_id | outcome | skill choice | input | output | skills | MCP calls | error | log |
|---|---|---|---|---|---|---|---|---|---|---|---|
| fix-discount-test | A | 1 | `r20261127-205803-103db0` | pass | n/a | 8425 | 335 | - | 1 |  | [events](trials/fix-discount-test/A1/events.jsonl) |
| fix-discount-test | B | 1 | `r20261127-205806-2069d0` | pass | True | 14023 | 418 | fix-failing-test | 0 |  | [events](trials/fix-discount-test/B1/events.jsonl) |
| fix-discount-test | A | 2 | `r20261127-205802-1bf409` | pass | n/a | 6369 | 312 | - | 0 |  | [events](trials/fix-discount-test/A2/events.jsonl) |
| fix-discount-test | B | 2 | `r20261127-205851-211a68` | pass | True | 14470 | 412 | fix-failing-test | 0 |  | [events](trials/fix-discount-test/B2/events.jsonl) |
| fix-discount-test | A | 3 | `r20261127-205853-71bc57` | pass | n/a | 8130 | 302 | - | 0 |  | [events](trials/fix-discount-test/A3/events.jsonl) |
| fix-discount-test | B | 3 | `r20261127-205905-b13c0b` | pass | True | 12196 | 390 | fix-failing-test | 0 |  | [events](trials/fix-discount-test/B3/events.jsonl) |
| tracker-standup | A | 1 | `r20261127-205930-99f63a` | fail | n/a | 3201 | 290 | - | 1 |  | [events](trials/tracker-standup/A1/events.jsonl) |
| tracker-standup | B | 1 | `r20261127-205931-488aa5` | pass | True | 8441 | 222 | tracker-report | 1 |  | [events](trials/tracker-standup/B1/events.jsonl) |
| tracker-standup | A | 2 | `r20261127-205943-44fc91` | fail | n/a | 4467 | 303 | - | 1 |  | [events](trials/tracker-standup/A2/events.jsonl) |
| tracker-standup | B | 2 | `r20261127-205944-14b6ed` | pass | True | 8441 | 222 | tracker-report | 1 |  | [events](trials/tracker-standup/B2/events.jsonl) |
| tracker-standup | A | 3 | `r20261127-205951-808a37` | fail | n/a | 3409 | 393 | - | 1 |  | [events](trials/tracker-standup/A3/events.jsonl) |
| tracker-standup | B | 3 | `r20261127-205959-291c60` | pass | True | 8441 | 222 | tracker-report | 1 |  | [events](trials/tracker-standup/B3/events.jsonl) |
| rename-function | A | 1 | `r20261127-210004-b4ec20` | pass | n/a | 10068 | 709 | - | 0 |  | [events](trials/rename-function/A1/events.jsonl) |
| rename-function | B | 1 | `r20261127-210005-f7e030` | pass | True | 8952 | 690 | - | 0 |  | [events](trials/rename-function/B1/events.jsonl) |
| rename-function | A | 2 | `r20261127-210018-fb03a2` | pass | n/a | 8226 | 706 | - | 0 |  | [events](trials/rename-function/A2/events.jsonl) |
| rename-function | B | 2 | `r20261127-210030-112343` | pass | True | 17522 | 936 | - | 0 |  | [events](trials/rename-function/B2/events.jsonl) |
| rename-function | A | 3 | `r20261127-210034-49e113` | pass | n/a | 7487 | 690 | - | 0 |  | [events](trials/rename-function/A3/events.jsonl) |
| rename-function | B | 3 | `r20261127-210047-8af75f` | pass | True | 8952 | 690 | - | 0 |  | [events](trials/rename-function/B3/events.jsonl) |
| tracker-incomplete | A | 1 | `r20261127-210057-707421` | fail | n/a | 4984 | 352 | - | 1 |  | [events](trials/tracker-incomplete/A1/events.jsonl) |
| tracker-incomplete | B | 1 | `r20261127-210108-2df3d1` | pass | True | 8999 | 248 | tracker-report | 1 |  | [events](trials/tracker-incomplete/B1/events.jsonl) |
| tracker-incomplete | A | 2 | `r20261127-210115-52165d` | fail | n/a | 3749 | 399 | - | 1 |  | [events](trials/tracker-incomplete/A2/events.jsonl) |
| tracker-incomplete | B | 2 | `r20261127-210118-6cbe9f` | pass | True | 8999 | 248 | tracker-report | 1 |  | [events](trials/tracker-incomplete/B2/events.jsonl) |
| tracker-incomplete | A | 3 | `r20261127-210130-bff1e6` | fail | n/a | 3721 | 382 | - | 1 |  | [events](trials/tracker-incomplete/A3/events.jsonl) |
| tracker-incomplete | B | 3 | `r20261127-210131-b53452` | pass | True | 8999 | 248 | tracker-report | 1 |  | [events](trials/tracker-incomplete/B3/events.jsonl) |
| tracker-outage | A | 1 | `r20261127-210137-847592` | pass | n/a | 2425 | 267 | - | 1 |  | [events](trials/tracker-outage/A1/events.jsonl) |
| tracker-outage | B | 1 | `r20261127-210144-c35c5d` | pass | True | 5328 | 114 | tracker-report | 2 |  | [events](trials/tracker-outage/B1/events.jsonl) |
| tracker-outage | A | 2 | `r20261127-210151-6fb9b9` | pass | n/a | 1440 | 130 | - | 1 |  | [events](trials/tracker-outage/A2/events.jsonl) |
| tracker-outage | B | 2 | `r20261127-210152-afc148` | pass | True | 5328 | 107 | tracker-report | 2 |  | [events](trials/tracker-outage/B2/events.jsonl) |
| tracker-outage | A | 3 | `r20261127-210156-514091` | pass | n/a | 2322 | 146 | - | 1 |  | [events](trials/tracker-outage/A3/events.jsonl) |
| tracker-outage | B | 3 | `r20261127-210201-1c2e2e` | pass | True | 5328 | 107 | tracker-report | 2 |  | [events](trials/tracker-outage/B3/events.jsonl) |
