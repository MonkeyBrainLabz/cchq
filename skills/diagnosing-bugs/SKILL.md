---
name: diagnosing-bugs
description: Diagnosis loop for hard bugs, wrong results and slowdowns (apps, services, scripts). Use when something is broken, throwing, failing, giving wrong output or slow, or when the user says "debug" or "diagnose".
---

# Diagnosing Bugs

Adapted from Matt Pocock's `diagnosing-bugs` skill (MIT, see NOTICE.md in this folder). The point: build a fast, repeatable pass/fail check for the bug BEFORE theorizing. Evidence only, never guess.

## Redact first
Anything you show (commands, logs, captured data) must have secrets replaced by `<REDACTED>`: passwords, tokens, API keys, 2FA codes, app passwords. Read credentials from files or env vars; never paste them into replies or notes.

## Phase 1: Build a feedback loop (this is the skill)
No loop, no theory. Aim for one command, already run once, that goes red on THIS bug and green when fixed. Ways to build one, in order:
1. A failing test at the seam that reaches the bug.
2. CLI run with a fixed input diffed against a known-good result.
3. **Replay a captured trace**: recorded requests, replies or logs fed back through the code.
4. **Fault injection / fuzz loop**: plant known faults in a fake input and check the output; run it many times with random input.
5. Differential run: old exe vs new, or two configs, diff the outputs.
6. Throwaway harness for one function.
7. Last resort: step-by-step script for a human to follow (for hardware or anything only they can touch) and paste back the output.

Tighten it: faster (seconds), sharper (assert the exact symptom, not "didn't crash"), deterministic (pin seeds and time). Flaky bug: raise the reproduction rate (loop it 100x) until it is debuggable. If no loop is possible, say so, list what was tried, and ask the user for access, a captured artifact or permission to add temporary logging. Do not guess.

Done when: one named command, run at least once with its output shown, red-capable, deterministic, fast, and runnable without the user.

## Phase 2: Reproduce and minimise
Confirm the loop shows the symptom the user described (not a nearby one). Then shrink the repro until every remaining element is load-bearing.

## Phase 3: Hypothesise
Write 3 to 5 ranked, falsifiable guesses: "If X is the cause, changing Y will make it vanish." Show the user the list before testing when they are reachable; otherwise proceed with your ranking.

## Phase 4: Instrument
One variable at a time. Debugger or targeted logs at the boundaries that tell hypotheses apart; never log everything. Tag debug output `[DEBUG-xxxx]` so cleanup is one grep. Performance: measure a baseline first.

## Phase 5: Fix and regression test
Write the regression test before the fix when a correct seam exists (the test must hit the real bug pattern). Watch it fail, fix, watch it pass, re-run the Phase 1 loop on the original scenario. No correct seam is itself a finding.

## Phase 6: Cleanup, then report
Re-run the loop, remove all `[DEBUG-` lines, delete throwaway scripts, state which hypothesis was right. Report with evidence (the command and its fresh output). Never claim fixed without running the verification this message.
