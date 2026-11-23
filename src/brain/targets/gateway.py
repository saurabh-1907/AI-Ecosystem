"""Model gateway adapter (LiteLLM proxy config).

The gateway turns the brain's *model profiles* (``smart``, ``fast``,
``local`` ...) into stable model aliases served over an OpenAI- and
Anthropic-compatible API. Point any harness that supports a custom base URL
at the gateway and swapping GPT -> Claude -> Gemini -> Qwen/Llama on vLLM
or Ollama becomes a one-line change in ``brain.yaml``.
"""

from __future__ import annotations

from typing import Any

from ..frontmatter import dump_yaml
from .base import HEADER_HASH, Context, OutputFile, Target

README = """# Enterprise Brain model gateway

Generated from `.brain/brain.yaml` `models.profiles`. Run it with LiteLLM:

```bash
pip install 'litellm[proxy]'
litellm --config .brain/runtime/gateway/litellm.config.yaml --port 4000
```

Every profile is exposed as a model alias:

{aliases}

Point harnesses at the gateway (keep provider keys on the gateway, not laptops):

| Harness | How |
| --- | --- |
| Claude Code | `ANTHROPIC_BASE_URL=http://gateway:4000` and `ANTHROPIC_AUTH_TOKEN=<virtual key>`; use the alias as the model |
| Codex | `[model_providers.brain]` with `base_url = "http://gateway:4000/v1"`, `env_key = "BRAIN_GATEWAY_KEY"`, then `model_provider = "brain"` |
| OpenCode | add an OpenAI-compatible provider with `baseURL` = gateway, models = aliases |
| Any OpenAI SDK / open-source runner | `OPENAI_BASE_URL=http://gateway:4000/v1` |

Gemini CLI talks to Gemini models only; route it through the gateway only for
audit/quotas, not for model swapping.
"""


class Gateway(Target):
    name = "gateway"
    layout = {
        "models": ".brain/runtime/gateway/litellm.config.yaml",
    }

    def compile(self, ctx: Context) -> list[OutputFile]:
        b = ctx.brain
        model_list: list[dict[str, Any]] = []
        for prof in b.profiles.values():
            spec = prof.per_target.get("gateway")
            if spec is None:
                ctx.dropped(self.name, f"profile {prof.name}", "no gateway entry; not served by the gateway")
                continue
            params: dict[str, Any] = {"model": spec} if isinstance(spec, str) else dict(spec)
            if "api_key_env" in params:
                params["api_key"] = "os.environ/" + str(params.pop("api_key_env"))
            entry: dict[str, Any] = {"model_name": prof.name, "litellm_params": params}
            if prof.description:
                entry["model_info"] = {"description": prof.description}
            model_list.append(entry)
            ctx.ok(self.name, f"profile {prof.name}", f"alias -> {params.get('model')}")
        config = {
            "model_list": model_list,
            "litellm_settings": {"drop_params": True},
            "general_settings": {"master_key": "os.environ/LITELLM_MASTER_KEY"},
        }
        aliases = "\n".join(f"- `{m['model_name']}` -> `{m['litellm_params'].get('model')}`" for m in model_list) or "- (no profiles define a gateway model)"
        return [
            OutputFile.text(".brain/runtime/gateway/litellm.config.yaml", HEADER_HASH + "\n" + dump_yaml(config), self.name),
            OutputFile.text(".brain/runtime/gateway/README.md", README.format(aliases=aliases), self.name),
        ]
