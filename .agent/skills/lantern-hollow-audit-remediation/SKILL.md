---
name: lantern-hollow-audit-remediation
description: Remediate project audit findings from AUDIT.md or Markdown audit reports across backend Python/FastAPI/Alembic, frontend TypeScript/React/JS, configuration, and tests. Use when the user references AUDIT.md or provides a Markdown finding list to remediate.
---

# Lantern Hollow Audit Remediation

## Summary

Read audit findings from AUDIT.md, prioritize high-risk issues first, inspect relevant code and tests before editing, apply minimal scoped fixes, verify each change, and write a Markdown summary report of what was done.

## When to Use

Use this skill when:

  * The user references AUDIT.md or provides a Markdown finding list to remediate.
  * The user asks to apply corrections from an audit on the project codebase.
  * The user wants structured remediation with verification after each fix and a Markdown summary report.

## Steps

1.  **Read and classify findings from AUDIT.md**: Read AUDIT.md thoroughly, extract every finding with its severity, target files or modules, and root cause, and group related items.
2.  **Order remediation by risk**: Address critical and high-risk issues first (authentication, authorization, secrets, data integrity, broken workflows), followed by medium-risk maintainability or reliability fixes, and low-risk style or documentation polish.
3.  **Inspect before editing**: Read the relevant source files, migrations, configuration, and tests to confirm the finding applies and check for side effects or dependent callers.
4.  **Apply minimal, scoped fixes**: Edit only what is needed to fix the finding while keeping existing behavior outside the issue scope intact. Avoid unrequested refactors.
5.  **Verify each fix**: Run targeted unit or integration tests, linters, type checks, or schema and command checks after changes, and confirm no regressions were introduced.
6.  **Write a Markdown summary report**: Produce a clear Markdown summary (in the response or in a dedicated `.md` report file when requested) listing each finding as resolved, deferred, or not applicable, modified files, verification commands run, and any remaining manual actions.

## Gotchas

  * Do not miss findings split across sections, tables, or code blocks in AUDIT.md; read the full file before classifying.
  * Do not fix low-severity style or formatting items before high-severity security or data integrity issues.
  * Do not edit database migrations or auth flows without inspecting existing tests and callers first.
  * Pause and ask before guessing when a fix requires external secrets, environment values, or ambiguous product behavior.
  * Keep diffs tightly scoped to the audit items so changes are easy to review.