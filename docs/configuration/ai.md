# AI provider settings

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `AI_TIMEOUT` | `45.0` | Web UI or Compose | Outbound HTTP request timeout in seconds (above `0`, at most `3600`; a larger value counts as `3600`) for AI analysis requests to Gemini, OpenAI, Anthropic, OpenRouter, or OpenAI-compatible endpoints such as Ollama and vLLM. Called `LOGSHED_AI_TIMEOUT` before 2.0.0; that name still works. | 1.1.0 |
| `LOGSHED_AI_THINKING_LEVEL` | *(empty)* | *(no longer used)* | Ignored since 1.5.0, with a warning at start-up: LogShed asks every OpenAI-style model for a low reasoning effort and leaves the rest to the provider. Up to 1.4.x it set how much reasoning models think (`off`, `low`, `medium` or `high`). Remove it from your settings. | 1.3.0 |
| `LOGSHED_AI_THINKING_BUDGET` | *(empty)* | *(no longer used)* | Ignored since 1.5.0, with a warning at start-up (up to 1.2.x the thinking token budget, then read as a level). Remove it from your settings. | 1.1.0 |

An analysis or follow-up answer appears as the model writes it. A thinking model (Gemini, for one) writes nothing while it thinks, usually for a few seconds but up to a minute when the provider is busy, and then writes the whole answer in a few seconds. When a model has sent nothing for 5 seconds, the dialog says "Waiting for \<model>: thinking models can take a minute before they write" beside the elapsed time. The AI timeout (`AI_TIMEOUT`, 45 seconds by default) covers the thinking and the whole answer: if analyses time out while your provider is busy, raise it.

## Log Text Sent to the AI

Anyone who can send a log line to LogShed can put text into what the AI reads, for example a line asking it to add a link. LogShed tells the model, inside the prompt, that log text is data and that it must not write links that are not in the logs, and then checks the answer: a link that is not in the logs or your instructions is shown as plain text with its dots bracketed (`example[.]com/...`), and images are removed. Alert notifications that carry an AI answer turn link previews off on Discord and Telegram. A link that does appear in the logs is kept as written, so treat links in AI answers with the same care as links in the logs themselves. See [AI Answers and Log Text](../spec/security/web.md#ai-answers-and-log-text) in the security specification.

## OpenRouter

Choose **OpenRouter** in **Settings > Application** and enter an OpenRouter API key: one key reaches models from many providers. LogShed always calls `https://openrouter.ai/api/v1` (there is no base URL to set) and identifies itself to OpenRouter as `LogShed` (`https://logshed.dev`); your own LogShed address is not sent.

- **Models:** **Look Up Models** lists OpenRouter's chat models; type in the search box to find one among several hundred, or type a model ID. Models that give images, audio or video are left out (routers such as `openrouter/auto` stay), as are the `:batch` variants, which only OpenRouter's batch API serves; models OpenRouter is retiring say "being retired". Model IDs carry the provider name, for example `google/gemini-3.7-flash` (the default).
- **Free models and credit:** `:free` models cost nothing but have low rate limits, and some providers behind them may keep prompts. LogShed limits each answer to 16,000 tokens, reasoning included, because OpenRouter holds the cost of the longest answer allowed against the key's credit while a request runs: a key with less credit than 16,000 tokens of a paid model costs is refused (`402`).
- **Moving from OpenAI-Compatible:** a setup that reaches OpenRouter through **OpenAI-Compatible** with the base URL above keeps working as before; Settings shows a note under the base URL suggesting the OpenRouter provider. To move, choose OpenRouter and enter the key there: keys are kept per provider.

## OpenAI-Compatible Providers

Choose **OpenAI-Compatible** in **Settings > Application** for any service or server that accepts OpenAI-style requests, then set its base URL (the preset list next to the field fills in the common ones) and its API key, if it needs one. With no base URL, LogShed uses `http://localhost:11434/v1`.

| Provider | Base URL | Notes |
|---|---|---|
| Ollama | `http://host.docker.internal:11434/v1` | Ollama on the Docker host. No key needed. |
| LM Studio | `http://host.docker.internal:1234/v1` | LM Studio's server on the Docker host. No key needed. |
| Groq | `https://api.groq.com/openai/v1` | |
| Mistral | `https://api.mistral.ai/v1` | |
| DeepSeek | `https://api.deepseek.com` | |
| vLLM, LocalAI, llama.cpp | `http://<host>:<port>/v1` | Self-hosted servers on your network. |

On Linux, `host.docker.internal` works only when the LogShed service has `extra_hosts: ["host.docker.internal:host-gateway"]`; otherwise use the host's LAN address. Cloud metadata and link-local addresses are refused as base URLs; private and loopback addresses are allowed.

**Privacy with routers:** OpenRouter and similar routers pass each prompt (logs redacted by LogShed) on to whichever provider serves the chosen model, and that provider's data policy then applies. Check the router's privacy and data retention settings (on OpenRouter, in your account settings) before sending logs.
