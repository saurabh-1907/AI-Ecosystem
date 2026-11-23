# Enterprise Brain model gateway

Generated from `.brain/brain.yaml` `models.profiles`. Run it with LiteLLM:

```bash
pip install 'litellm[proxy]'
litellm --config .brain/runtime/gateway/litellm.config.yaml --port 4000
```

Every profile is exposed as a model alias:

- `smart` -> `anthropic/claude-sonnet-5-5`
- `deep` -> `anthropic/claude-opus-5-5`
- `fast` -> `openai/gpt-6-luna`
- `local` -> `hosted_vllm/Qwen/Qwen3-Coder-480B-A35B-Instruct`

Point harnesses at the gateway (keep provider keys on the gateway, not laptops):

| Harness | How |
| --- | --- |
| Claude Code | `ANTHROPIC_BASE_URL=http://gateway:4000` and `ANTHROPIC_AUTH_TOKEN=<virtual key>`; use the alias as the model |
| Codex | `[model_providers.brain]` with `base_url = "http://gateway:4000/v1"`, `env_key = "BRAIN_GATEWAY_KEY"`, then `model_provider = "brain"` |
| OpenCode | add an OpenAI-compatible provider with `baseURL` = gateway, models = aliases |
| Any OpenAI SDK / open-source runner | `OPENAI_BASE_URL=http://gateway:4000/v1` |

Gemini CLI talks to Gemini models only; route it through the gateway only for
audit/quotas, not for model swapping.
