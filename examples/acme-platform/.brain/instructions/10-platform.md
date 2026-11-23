## Payments platform

- Services live in `services/<name>/`, each with `pyproject.toml`, `src/`, `tests/`.
- Run `make test SERVICE=<name>` before proposing a change; `make lint` must be clean.
- Money is integer minor units (`amount_cents`), never floats. Currency is ISO 4217.
- Database changes go through the `db-migration` skill (expand/contract, never destructive in one step).
- Idempotency keys are mandatory on every write endpoint.
