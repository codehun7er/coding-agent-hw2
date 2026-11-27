---
name: tracker-report
description: >-
  Build the team's standup report from the issue tracker available over MCP: active issues grouped by
  priority with owners, blocked issues flagged and a totals line, saved as Markdown. Use when the user asks
  for a standup, status or progress report, or a summary of open or active tracker issues.
metadata:
  version: "1.1.0"
  author: codeagent
---

Data comes only from the tracker MCP tools. Never invent issues, owners, priorities or statuses.

1. Call the tracker's list_issues with status "active". Active means open, in_progress or blocked; closed issues never appear in the report.
2. If the tracker call fails or times out, do not write a report file. Tell the user the tracker is unavailable, quote the error and stop. One retry is allowed.
3. Write the report to `reports/standup.md` unless the user names another path. Use exactly this layout:

   ```
   # Standup report

   Total: <N> active, <B> blocked

   ## High
   - <ID> <title> (@<assignee>) [<status>]

   ## Medium
   - ...

   ## Low
   - ...

   ## Needs triage
   - ...
   ```

4. Put every active issue on exactly one line under the heading of its priority (high, medium, low). An issue whose priority is missing, empty or not one of those three goes under "Needs triage" and nowhere else.
5. A missing or empty assignee is written as `(@unassigned)`. Keep the status in square brackets as the tracker reports it, so blocked issues read `[blocked]`.
6. A section with no issues contains the single line `- none`. Keep all four sections in this order.
   Inside a section, list issues sorted by ID.
7. `<N>` counts all active issues in the report, `<B>` counts those with status blocked. Right after the totals
   line add `Owners: <name> <count>, ...` with active issues per assignee sorted by name, `unassigned` last.
8. Read the saved file back once and compare the IDs with the tracker answer before you reply. Then reply with the path and the totals line.
