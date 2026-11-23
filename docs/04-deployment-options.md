# Where to deploy: options and a recommendation

The brain is designed so that **day one needs no infrastructure**. Each later phase adds central control only where it pays for itself. The questions at the end decide which cloud and how far to go.

## Phase 0: repo-native (zero infrastructure)

| What | How |
| --- | --- |
| Install | From your private repository or package index (proprietary: never public PyPI), e.g. `pipx install "enterprise-brain @ git+ssh://git@github.com/<your-org>/AI-Ecosystem.git"`. The hook runtime itself needs only the system `python3`. |
| Author | `.brain/` in each repository; `brain import claude` bootstraps from an existing Claude Code setup. |
| Generate | `brain compile`, then commit both `.brain/` and the generated files, so developers need nothing but their harness. |
| Enforce | CI runs `brain check` (drift) and `pytest`; a pre-commit hook runs `brain compile`. |
| Memory | Markdown in `.brain/memory/`, written by agents through `memory_write` and reviewed in PRs. |
| Audit | JSONL under `.brain/audit/` (gitignored), optionally POSTed to `BRAIN_AUDIT_URL`. |

**Good for** pilots, a single team, or proving the "switch harness in an afternoon" story.
**Limits:** each developer's machine can still run hooks you don't control (user-level settings), and memory is per repository.

## Phase 1: organisation brain plus managed distribution

1. **Create an `org-brain` repository** with company-wide instructions, skills, locked policy, model profiles and shared memory. Repositories `extends:` it.
   * Today this works through a path: a git submodule, subtree, or monorepo sibling.
   * A pinned git URL with signature verification is on the roadmap.
2. **Enforce at machine level** through each harness's managed or system layer. This layer outranks user and project settings, so developers can't switch the guardrails off. Push the files with your MDM (Jamf, Intune, Kandji) or a config-management agent.

| Harness | Managed / system layer |
| --- | --- |
| Claude Code | `managed-settings.json` in the OS system location (hooks, permissions, allowed MCP servers) |
| Codex | `requirements.toml` (`[hooks]`, `allow_managed_hooks_only = true`, pinned `[features].hooks = true`) and `/etc/codex/hooks.json` |
| Gemini CLI | `/etc/gemini-cli/settings.json` (system settings layer, merged below project and user) |
| Cursor | MDM-distributed hooks, or cloud-distributed hooks (Enterprise) |
| OpenCode | global config plus the plugin from a managed path |

   Point every managed hook at the same runtime (installed to a fixed path such as `/opt/enterprise-brain/brain_hook.py`) with the org bundle. Generating this "system scope" output is a roadmap item for `brain compile --scope system`.
3. **Run parity evals in CI.** Golden tasks run per harness and model to catch behaviour drift when you change a profile.

**Good for** company-wide rollout and regulated teams. Still no servers.

## Phase 2: hosted brain services

| Service | Purpose | Shape |
| --- | --- | --- |
| **Brain MCP** (`deploy/Dockerfile`) | shared organisational memory and skills catalogue across all repositories; `policy_check` for any agent | stateless container, streamable HTTP, `--readonly` with memory writes going through PRs, or read-write behind a review queue |
| **Model gateway** (LiteLLM, Portkey, Kong AI or similar) | role aliases (`smart`, `fast`, `deep`, `local`), provider-key custody, budgets, rate limits, data-residency routing, request logs | container plus Postgres/Redis |
| **Self-hosted models** (vLLM, SGLang, TGI) | the `local` profile: open-weight models for code that must never leave the VPC | GPU node pool |
| **Audit sink** | one cross-vendor trail for security and compliance | `BRAIN_AUDIT_URL`, pointing at your SIEM (Splunk, Datadog, Elastic, Sentinel) or a small collector |
| **Identity** | per-user attribution and authorisation | an OAuth2 / OIDC proxy in front of brain MCP and the gateway (MCP authorization spec), SSO groups mapped to brains |

`deploy/docker-compose.yml` runs brain MCP, the gateway and optionally Ollama locally as a reference.

### Hosting targets

| Option | Choose when | Notes |
| --- | --- | --- |
| **Cloud Run / App Runner / Azure Container Apps** | you want the least ops; stateless brain MCP and gateway | scale to zero; put IAP / Entra ID / Cognito in front for SSO |
| **ECS Fargate / AKS / EKS / GKE** | you already run Kubernetes or ECS and want one platform | git-sync sidecar keeps `/brain` current; HPA on the gateway |
| **On-prem Kubernetes / OpenShift** | data must stay on-prem, or air-gapped development | pair with vLLM on local GPUs; the brain never needs internet |
| **Developer laptops only** (Phase 0/1) | pilot or small teams | nothing to run |

GPU sizing for the `local` profile, as a rough guide:

* a 30-35B coder model fits on 1x 80 GB GPU (quantised) or 2x 48 GB;
* frontier-size MoE coders (around 480B total parameters) need a multi-GPU node.

Start with a hosted frontier model for `smart` and `deep`, and keep `local` for regulated repositories.

## Recommendation

1. **Now:** Phase 0 on two or three pilot repositories, each using a different harness, to prove the switch. Import the existing Claude Code setup with `brain import claude`.
2. **Next 30 days:** Phase 1. Build the org brain, add the CI drift check, and push managed hook distribution through MDM. This is where the security value lands, and it needs no servers.
3. **Next 90 days:** Phase 2 on the cloud you already use. Run brain MCP plus the gateway as two small containers behind SSO, with the audit sink going to your SIEM. Add vLLM only if a regulated workload needs it.

## Decisions needed (these drive the deployment)

1. Which harnesses are in scope in the next quarter (for example Claude Code plus Codex plus an open-weight path)?
2. Which cloud is primary (AWS, GCP or Azure), and is any code under data-residency or air-gap rules?
3. Should memory writes be PR-reviewed (default) or auto-merged into a shared store?
4. Which identity provider fronts internal services (Okta, Entra ID, Google)?
5. Which SIEM should receive the audit trail?
6. Are open-weight models a requirement (regulated code, cost) or an option?
