---
description: "PR Review -- Branch Analysis against main with structured report"
allowed-tools: ["Bash", "Read", "Grep", "Glob"]
---

# PR Review — Branch Analysis

Analyze a PR branch diff against main and produce a structured review report.

## Branch
$ARGUMENTS

If no branch is provided, ask the user which branch to review.

## Process

1. **Resolve branch ref**
   ```bash
   # Try local first, fall back to remote
   git rev-parse --verify "$ARGUMENTS" 2>/dev/null \
     || git rev-parse --verify "origin/$ARGUMENTS" 2>/dev/null
   ```

2. **Gather PR metadata**
   ```bash
   # Commit history
   git log --oneline main..<branch>

   # Changed files summary
   git diff --stat main..<branch>
   ```

3. **Get full source diff** (skip spec/docs-only files for code review)
   ```bash
   git diff main..<branch> -- 'src/'
   ```
   If the diff is large, read changed files individually from the branch:
   ```bash
   git show <branch>:<filepath>
   ```

4. **Review each changed source file** against these focus areas:

   **Correctness & Logic**
   - Bugs, off-by-one, null/None edge cases, race conditions
   - SQL: NULL handling in WHERE/JOIN, missing indexes for new queries
   - Enum comparisons across type boundaries (str vs Enum)

   **Security**
   - No secrets, credentials, or internal error details leaked to API responses
   - Input validation at boundaries (path traversal, injection, header injection)
   - Defense-in-depth checks (resolve paths, sanitize filenames)

   **Code Quality (project conventions from CLAUDE.md)**
   - Files < 500 lines, functions < 50 lines, classes < 100 lines
   - Type hints on all functions, double quotes, PEP 8, 100-char lines
   - Pydantic v2 at boundaries (`ConfigDict`, `field_validator`, `model_dump`)
   - Google-style docstrings, Loguru logging (no print)
   - FastAPI best practices: `Query()`/`Path()` annotations with constraints, proper `response_model`

   **Structure (VSA)**
   - Feature-centric slices, no cross-feature imports
   - Tests co-located in `tests/` within feature directory
   - Shared code only in `shared/`

   **Testing**
   - New endpoints/methods have test coverage
   - Edge cases and error paths tested
   - Mocks don't mask the logic being tested (e.g., sort tests should verify actual sorting)

   **Performance**
   - No N+1 queries, efficient pagination
   - Proper async usage

5. **Write report** to `_output/_tasks/<branch-name>-pr-review.md`

## Output Format

```markdown
# PR Review: <branch> → main

**Branch:** `origin/<branch>`
**Commits:** N (brief description)
**Files changed:** N (+X / -Y)

---

## Critical

### 1. Short title of issue

**File:** `path/to/file.py`
**Lines:** N–M

Description of the issue with code snippet showing the problem.

**Fix:** Concrete suggestion with code snippet.

---

## Medium

### N. Short title

**File:** `path/to/file.py`
**Lines:** N–M

Description and fix.

---

## Low

### N. Short title

**File:** `path/to/file.py`
**Lines:** N–M

Description and fix.

---

## Summary

| Severity | Count |
|----------|-------|
| Critical | N     |
| Medium   | N     |
| Low      | N     |

**Blocking issues:** list critical items that must be fixed before merge.
**Should fix before merge:** list medium items worth addressing.
```

## Rules

- Every finding MUST include file path and line numbers
- Every Critical/Medium finding MUST include a concrete fix suggestion
- Do NOT review spec/docs files for code issues — only source code under `src/`
- Do NOT run linters or tests — this is a static review of the diff only
- If a file exceeds project limits (500 lines), flag it
- Check for unused imports introduced by the diff
