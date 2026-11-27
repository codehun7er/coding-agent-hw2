---
name: release-notes
description: >-
  Write release notes for a new version from CHANGELOG.md entries: group changes into Added, Changed and
  Fixed, add the version and date header and keep the wording user-facing. Use when the user asks to
  prepare release notes, a changelog entry or an announcement for a release.
metadata:
  version: "1.0.0"
  author: codeagent
---

1. Read CHANGELOG.md and find the entries under "Unreleased".
2. Ask for the version number if the user did not give one.
3. Group entries into Added, Changed and Fixed. Drop internal refactoring that users do not notice.
4. Write each line in the past tense from the user's point of view, one change per line.
5. Add a header `## <version> - <YYYY-MM-DD>` and move the entries out of "Unreleased".
6. Show the result to the user before saving it.
