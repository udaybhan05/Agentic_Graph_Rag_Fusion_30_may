---
description: "Clean up specs directory before creating a PR"
allowed-tools: ["Bash", "Read", "Edit", "Write", "Grep", "Glob", "mcp__serena__*"]
context: fork
---

spawn multiple agents 

1. analyze specs in specs/$ARGUMENTS and analize current state of the codebase
2. highlight discrepencies, after clarification, update it to reflect current code state
3. within the specs/$ARGUMENTS documents look for redundant information or information purely describig transitional states that happened during the process, remove both types, specs should contain only crucial information relevant to current code state