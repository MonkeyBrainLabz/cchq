---
name: multi-agent-handoff
description: Standardized attribution and append-only handoff protocol so multiple AI agents sharing a workspace or Obsidian vault never overwrite each other or lose context.
---

# Multi-Agent Handoff & Attribution (`multi-agent-handoff`)

Use this skill whenever 2 or more AI agents (e.g., Claude Code, Antigravity / agy, OpenCode) collaborate in the same repo or Markdown vault.

## Core Rules
1. **Always Sign Workspace & Vault Edits:** Every note, spec, or daily-log entry must include the authoring agent's signature tag (e.g., `(claude)`, `(agy)`) and an ISO timestamp (`YYYY-MM-DD HH:MM`).
2. **Append, Never Clobber:** In shared logs (`01 - Daily Notes/`, `Active Priorities.md`), append new sections or dated bullets instead of deleting another agent's signed entries.
3. **Explicit Workspace Scope:** Respect each agent's configured scope (**Shared Workspace** vs **Isolated Sandbox Folder**).
4. **Compact Handoff Block:** When finishing a milestone, leave a 4-line handoff block:
   - **Built / Changed:** exact file paths
   - **Verified:** exact commands / test counts run
   - **Open Risks:** anything unverified or pending
   - **Next Action:** single clearest next step

*Signed: (agy)*
