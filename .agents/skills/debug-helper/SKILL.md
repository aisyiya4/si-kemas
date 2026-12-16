---
name: debug-helper
description: >-
  Systematic multi-phase agentic debugging and root-cause analysis workflow.
  Activate this skill automatically whenever the user reports a bug, error,
  broken UI layout, unexpected behavior, or asks to hunt for bugs, trace issues,
  or debug code in the application.
---

# Agentic Debug Helper (Systematic Bug Hunter & Root-Cause Analyzer)

Use this structured 5-phase workflow whenever investigating, hunting, or fixing software bugs.

## Phase 1: Context Mapping & Symptom Isolation
1. **Identify the Symptom**: Clarify what is expected vs. what actually happens (e.g., traceback, HTTP status code, broken DOM/CSS layout, or wrong database state).
2. **Locate the Execution Path**:
   - Trace the route/URL (`urls.py`) -> view/controller (`views.py`) -> model/service (`models.py`) -> template/script (`templates/`, `static/`).
   - Search for relevant symbols, IDs, or error messages before making assumptions.

## Phase 2: Hypothesis Generation & Root-Cause Tracing
1. **Formulate Hypotheses**: List the top 2–3 most likely root causes based on the code evidence.
2. **Check Common Bug Patterns**:
   - **Backend / Django**: Missing context variables, unhandled `None` values, mismatched POST field names, N+1 or unfiltered queries, transaction/locking issues, or permission decorators.
   - **Frontend / Templates**: Unbalanced HTML tags (`<div>` nesting depth), Tailwind CSS specificity conflicts (e.g., `flex` vs `hidden`), duplicate DOM IDs, or unbound event listeners after DOM updates.
   - **Data & Edge Cases**: Empty querysets, zero/negative quantities, date/timezone formatting, or duplicate submissions.

## Phase 3: Verification of Root Cause
1. **Inspect & Reproduce**:
   - Run targeted read-only checks (e.g., `python manage.py check`, HTML tag depth scripts, or Django `Client` test requests) to confirm the exact line causing the issue.
2. **Avoid Blind Fixes**: Never apply a surface-level patch without confirming why the bug occurred.

## Phase 4: Surgical Fix & Defensive Hardening
1. **Apply Minimal, Clean Fixes**: Fix the root cause directly while preserving existing design patterns and conventions.
2. **Defensive Guards**: Add appropriate fallbacks (e.g., null checks, client-side + server-side validation, and clean error messages) to prevent regressions.

## Phase 5: End-to-End Validation
1. Run `python manage.py check` and relevant unit tests (`python manage.py test`).
2. Verify HTML/DOM structure balance and script syntax if templates were modified.
3. Summarize the **Root Cause**, **Fix Applied**, and **Verification Result** clearly for the user.
