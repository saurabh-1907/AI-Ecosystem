# Security policy

## Reporting a vulnerability

Email the security contact configured as `CONTACT_EMAIL` on your deployment (or the repository owner) with
a description, reproduction steps and impact. Please do not open public issues for security reports.
We acknowledge reports within 3 business days and keep you informed until the issue is resolved.

## Supported versions

Only the latest release on the default branch receives security fixes.

## How we keep the product secure

* Every change runs `ruff` (with security rules), `bandit` (SAST), `pip-audit` against the hash-locked
  dependency set, the full test suite on SQLite **and** PostgreSQL, and a Trivy scan of the container image.
* Dependencies are pinned with hashes (`requirements/cloud.lock`); the base image is pinned by digest;
  Dependabot proposes updates weekly.
* Secret scanning runs on every push (GitGuardian / GitHub secret scanning). Real secrets are never committed:
  configuration comes from the environment, and examples contain blank placeholders only.
* The security controls and threat model are documented in [docs/07-engineering-and-security.md](docs/07-engineering-and-security.md).
