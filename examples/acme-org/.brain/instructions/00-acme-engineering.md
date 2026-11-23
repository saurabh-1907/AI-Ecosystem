# Acme engineering principles

- Ship small, reviewed changes. Every change lands through a pull request with passing CI.
- Prefer boring, well-understood technology. New infrastructure dependencies need an ADR (`memory_write` kind `decision`).
- Never commit secrets, customer data or production credentials. Use the secret manager; reference secrets by name.
- Tests accompany behaviour changes. A bug fix starts with a failing test.
- When unsure about a past decision, search organisational memory (`memory_search`) before asking or guessing.
