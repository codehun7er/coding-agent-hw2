# Doctor report for session s20261127-210137-c4af97

## Cost by run

| run | status | requests | input tok | cached | output tok | usage | workspace calls | MCP calls | skill loads | errors | denials |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `r20261127-210137-847592` | completed | 3 | 2425 | unknown | 267 | complete | 2 | 1 | 0 | 2 | 0 |

Agent total: 2425 input, 267 output tokens (complete). Doctor: 2376 input, 156 output tokens (complete).

## Frequency

Skill loads: none

MCP calls: tracker/list_issues x1

## Findings (2)

### 1. unverified_finish (warning)

- run: `r20261127-210137-847592`
- events: `s20261127-210137-c4af97-e00015`, `s20261127-210137-c4af97-e00020`
- counts: `{"successful_changes": 1, "successful_checks_after_last_change": 0, "last_change": "write_file"}`
- interpretation: The agent changed files and finished without a successful test run or read-back after its last change, so its summary is not backed by a check in the journal.
- suggestion: Add a final verification step to the skill that fits this task (run the tests or read the saved file back), and ask the model to quote the check in its answer.

### 2. output_after_source_failure (warning)

- run: `r20261127-210137-847592`
- events: `s20261127-210137-c4af97-e00009`, `s20261127-210137-c4af97-e00015`
- counts: `{"server": "tracker", "writes_before_recovery": 1}`
- interpretation: The MCP source tracker failed and the agent then wrote a file before any successful read from that source; check that the file does not contain data the agent could not have read.
- suggestion: Tell the skill to stop and report the outage instead of producing the artifact, or to write only an explicit 'source unavailable' note.

## Limitations

- Token usage is reported per model request, so the cost of a single tool result cannot be separated; the doctor names repeated calls but does not estimate wasted tokens.

## Model review

unverified_finish: Supported. The journal shows a write_file and then completion, but no successful test run or read-back after the last change; you can’t measure verification from the input.  
Concrete change: add a mandatory final check step to the skill (for example, read the saved file back or run a relevant test) and require the assistant to cite that check in its closing message.

output_after_source_failure: Supported. The tracker backend returned HTTP 503, and the agent wrote the report before any successful read from that source, so the report may contain only a placeholder rather than sourced tracker data.  
Concrete change: update the policy to stop after a source outage and explicitly record “source unavailable,” instead of drafting an apparently complete artifact from missing data.

