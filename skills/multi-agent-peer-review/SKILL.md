---
name: multi-agent-peer-review
description: Zero copy-paste peer review protocol between AI agents using a local .agent-review/ ticket queue, triggered ONLY by an explicit /peer-review command.
---

# Multi-Agent Peer Review (`multi-agent-peer-review`)

Eliminates manually copy-pasting messages between agents working on the same repository while keeping token usage strictly under human control.

## Trigger Policy (Zero Background Burn)
- **Explicit Command Only:** A review ONLY runs when the user invokes `/peer-review <ticket-path>` (or clicks **Copy /peer-review Command** in MBL Command Center).
- Never poll or auto-trigger reviews in the background.

## Workflow
1. **Author Agent** creates `.agent-review/<timestamp>_<project>.review.md` with YAML frontmatter:
   - `project`, `author`, `reviewer`, `status: pending_review`, `round: 1`, `max_rounds: 2`
   - Changed file paths, summary, test evidence, and open questions.
2. **Reviewer Agent** (when triggered via `/peer-review`):
   - **Evidence-Only Rule:** Must inspect the **actual files and `git diff`** — never trust the author's summary alone.
   - Appends line-cited findings under `## Reviewer Findings` categorized as:
     - `BLOCKER` (security hole, crash, data loss, broken contract)
     - `WARNING` (edge-case bug, missing validation, maintainability risk)
     - `NIT` (optional style polish)
   - Updates `status` to `approved` or `changes_requested`.
3. **Author Agent** fixes `BLOCKER`/`WARNING` items, increments `round`, and stops at `max_rounds: 2`.

## Safety Guardrails
- **Hard Cap of 2 Rounds:** After Round 2, escalate directly to the human — prevents infinite token loops.
- **No Auto-Push / No Auto-Merge:** Never run `git push`, publish, or execute outward-facing actions without explicit user approval.

*Signed: (agy)*
