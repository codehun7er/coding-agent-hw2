# Doctor report for session s20261127-210144-c78b51

## Cost by run

| run | status | requests | input tok | cached | output tok | usage | workspace calls | MCP calls | skill loads | errors | denials |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `r20261127-210144-c35c5d` | completed | 4 | 5328 | 3072 | 114 | complete | 0 | 2 | 1 | 4 | 0 |

Agent total: 5328 input, 114 output tokens (complete). Doctor used no model (rules only).

## Frequency

Skill loads: tracker-report x1

MCP calls: tracker/list_issues x2

## Findings (1)

### 1. repeated_error (warning)

- run: `r20261127-210144-c35c5d`
- events: `s20261127-210144-c78b51-e00016`, `s20261127-210144-c78b51-e00021`
- counts: `{"tool": "mcp__tracker__list_issues", "times": 2, "error": "MCP tool tracker/list_issues returned an error: Error executing tool list_issues: tracker backend is unavailable (HTTP 503)"}`
- interpretation: mcp__tracker__list_issues failed 2 times with the same error; the model retried without changing what caused the failure.
- suggestion: Read the first mcp__tracker__list_issues error before retrying. If the error is a policy refusal, either add the needed command to the allow-list on purpose or tell the skill to use another tool; if it is a data source error, the relevant skill should stop and report after one retry.

## Limitations

- Token usage is reported per model request, so the cost of a single tool result cannot be separated; the doctor names repeated calls but does not estimate wasted tokens.

