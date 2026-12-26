---
name: obsidian-vault-setup
description: Bootstrap a clean, numbered Obsidian Markdown vault with Active Priorities, Daily Notes, Inbox, and VAULT-INDEX so local-first AI agents stay organized from Day 1.
---

# Obsidian Vault Setup (`obsidian-vault-setup`)

Use this skill when a user wants to initialize a clean, local-first Markdown vault compatible with **Obsidian** and **MBL Command Center**.

## Folder Structure
Create these numbered top-level folders inside the chosen vault root:
- `00 - Inbox/` — Quick-capture ideas and unsorted clips
- `01 - Daily Notes/` — Timestamped daily logs and agent handoffs (`YYYY-MM-DD.md`)
- `02 - Projects/` — Active project specs and briefs
- `03 - Leads/` — Client leads, pricing benchmarks, and outreach notes
- `04 - Archive/` — Completed or retired notes
- `05 - Resources/` — Bookmarks, references, and evergreen guides

## Root Files
1. `VAULT-INDEX.md` — Short map of folders and active projects.
2. `Active Priorities.md` — Top 3–5 current priorities with clear next actions.

## Rules
- Never overwrite existing notes; only create missing folders/files.
- Keep everything plain Markdown so it works with Obsidian, Git, and any AI CLI.
- Sign initial scaffold notes with your agent tag.

*Signed: (agy)*
