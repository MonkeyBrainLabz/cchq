# Writing a module

A module adds a tab to the Command Center. Three ways to get one:

- Ask your agent: "read MODULES.md and make me a module that ...".
- **Theme & Modules > Add module** creates a working starter for you to edit.
- Drop a folder you got from somewhere else into `user-modules/` (**Open modules folder**).

It is one folder:

```
user-modules/notes-count/
  module.json   {"name": "Notes Count", "entry": "tab.js"}      # "style": "style.css" is optional
  tab.js        draws the tab
  api.py        optional backend
```

- `user-modules/` is yours and is never committed. `modules/` ships with the project (see `modules/revenue/`).
- The folder name is the module id: lowercase letters, digits and dashes.
- A new module or a `tab.js` change only needs a page reload. Restart the server after changing `api.py`.
- Turn modules on and off under **Theme & Modules**.

## tab.js

```js
(function () {
  const { escapeHtml, $ } = window.CC;
  window.CC.register("notes-count", {
    async render(area) {
      const data = await window.CC.get("notes-count", "total");
      area.innerHTML = `<div class="card">Notes: ${escapeHtml(data.total)}</div>`;
    },
  });
})();
```

`window.CC` gives you `get(id, route)`, `post(id, route, body)`, `escapeHtml`, `toast(msg)`, `config()` and `$`.
Always escape anything you put into `innerHTML`.

## api.py

```python
from pathlib import Path

def total(ctx, query):
    vault = Path(ctx.cfg["paths"]["vaultDir"])
    return 200, {"ok": True, "total": len(list(vault.rglob("*.md")))}

GET = {"total": total}   # /api/mod/notes-count/total
POST = {}                # handler(ctx, body) -> (status, dict)
```

`ctx.cfg` is your config and `ctx.data_root` is the project folder. Stick to the Python standard library.
The server applies its normal login and cross-site checks before your code runs.

**A module's `api.py` runs with full access to your computer. Only install modules you trust.**

## Working with your own agent

The built-in chat is optional. Keep your module's data in plain files (Markdown or JSON) and any agent you already
use (in a terminal, an editor, Discord, or anything else) can read and update them. If a module needs rules for
writing, add a small `cli.py` next to `api.py` that imports the same functions, and tell your agent to call it.
