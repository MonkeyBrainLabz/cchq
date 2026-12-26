# For agents working in this project

The person using this may just ask you to "add X". Make it theirs without editing the core.

- **A new tab or tracker:** make a module in `user-modules/<id>/`. Read `MODULES.md`.
- **Their settings:** `config.json` (copy `config.example.json` if missing) and `core/cchq.local.json`. See `core/README.md`.
- **Another agent in the chat:** `core/README.md`, "Your own engine". Never write an API key into a project file.
- `user-modules/`, `config.json` and `*.local.json` are private and gitignored. Keep personal data in them.
- Tests: `python -m unittest tests.test_security`, and `tests.test_core_engine_api` with the engine's requirements installed.
