# AI provider settings

LogShed can ask an AI model to explain logs and to add a diagnosis to alerts. You choose the provider: a cloud service, or a model on your own network. You set it all up in the web interface. Only the timeout can also be set with a variable.

To let an assistant such as Claude Desktop or Cursor search your logs instead, [set up the MCP server](../mcp/setup.md). It needs no AI provider in LogShed.

## Set up a provider

> [!WARNING]
> LogShed sends log text to the provider you choose. It masks passwords, tokens and keys it finds, but not host names, IP addresses or user names, and it cannot catch every secret. Check the provider's privacy and data retention terms first.
>
> **Alert rules send logs without asking you each time.** Once AI is on, every rule with **AI Root-Cause Incident Enrichment** ticked sends the logs behind an alert when it fires. Almost all [alert presets](../rules/presets.md) have it ticked. Before you start, untick it in the rules whose logs must stay private.

1. In **Settings > Application**, tick **Enable AI Features**.
2. Choose an **AI Provider**: [Google Gemini](#google-gemini), [OpenAI](#openai), [Anthropic Claude](#anthropic-claude), [OpenRouter](#openrouter) or [OpenAI-Compatible](#openai-compatible-providers).
3. Enter its API key. The sections below say where to get one. The key is stored encrypted.
4. Select **Look Up Models** and choose one, or type a model name.
5. Select **Save**.

## Use it

- **Explain a log:** open it in the **Console** and select **Explain with AI**. To explain several together, tick their rows and select **Run Analysis**.
- **Explain alerts:** turn on [AI Root-Cause Incident Enrichment](../rules/alert-rules.md#ai-root-cause-incident-enrichment) in an alert rule. Its notifications then include a short diagnosis.

## Variables

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `AI_TIMEOUT` | `45.0` | Web interface or Compose | Seconds to wait for a complete AI answer, above `0` and at most `3600`. In the web interface: **Settings > Advanced > Request Timeout (seconds)**. Called `LOGSHED_AI_TIMEOUT` before 2.0.0; that name still works. | 1.1.0 |

**If analyses time out**, raise `AI_TIMEOUT`. Models that think first, such as Gemini, can send nothing for up to a minute when the provider is busy, and the timeout covers that time too. While you wait, the dialog says "Waiting for \<model>: thinking models can take a minute before they write".

## Google Gemini

Create a key in [Google AI Studio](https://aistudio.google.com/apikey), choose **Google Gemini** and enter it.

- **Default model:** `gemini-3.7-flash`.
- **Free use:** Google offers some models free within limits. Under its [terms](https://ai.google.dev/gemini-api/terms), it can use what you send for free to improve its products, and people may read it. This does not apply to paid use, or in the EEA, Switzerland and the UK. Elsewhere, [turn on billing](https://ai.google.dev/gemini-api/docs/billing) before you send logs that should stay private.

## OpenAI

Create a key on the [OpenAI platform](https://platform.openai.com/api-keys), choose **OpenAI** and enter it.

- **Default model:** `gpt-6.1-sol`.
- **Billing:** the API is billed separately from ChatGPT, so a ChatGPT subscription does not cover it.
- **Privacy:** OpenAI does not train its models on API data unless you opt in. See its [data controls](https://developers.openai.com/api/docs/guides/your-data).

## Anthropic Claude

Create a key in the [Claude Console](https://platform.claude.com/settings/keys), choose **Anthropic Claude** and enter it.

- **Default model:** `claude-sonnet-5-5`.
- **Billing:** the API is billed separately from a Claude subscription. You buy credit in the Console before you use it.

## OpenRouter

One OpenRouter key gives you models from many providers. Choose **OpenRouter** and enter the key. There is no base URL to set. OpenRouter sees requests as coming from `LogShed` (`https://logshed.dev`); your own LogShed address is not sent.

- **Models:** **Look Up Models** lists the chat models, and you can search the list. Model IDs start with the provider's name, such as `google/gemini-3.7-flash` (the default). "being retired" marks a model OpenRouter will remove.
- **Free models:** those ending in `:free` cost nothing but have low rate limits.
- **Privacy:** OpenRouter passes your prompt on to whichever provider serves the model, and that provider's data policy applies. Some providers behind free models may keep prompts. Check the privacy settings in your OpenRouter account before you send logs.
- **Error `402`:** your key has too little credit. OpenRouter reserves the cost of the longest answer LogShed allows (16,000 tokens) while a request runs. Add credit or choose a cheaper or free model.

If you already reach OpenRouter through **OpenAI-Compatible**, that keeps working. To switch, choose **OpenRouter** and enter the key again, because each provider has its own.

## OpenAI-compatible providers

Choose **OpenAI-Compatible** for Ollama, LM Studio or any other server that accepts OpenAI-style requests. Set its base URL, and an API key if it needs one. The preset list beside the field fills in the common addresses.

| Provider | Base URL | Notes |
|---|---|---|
| Ollama | `http://host.docker.internal:11434/v1` | Ollama on the Docker host. No key needed. |
| LM Studio | `http://host.docker.internal:1234/v1` | LM Studio's server on the Docker host. No key needed. |
| Groq | `https://api.groq.com/openai/v1` | |
| Mistral | `https://api.mistral.ai/v1` | |
| DeepSeek | `https://api.deepseek.com` | |
| vLLM, LocalAI, llama.cpp | `http://<host>:<port>/v1` | Servers on your network. |

**If LogShed cannot reach a model on the Docker host:**

- On Linux, `host.docker.internal` works only when the LogShed service has `extra_hosts: ["host.docker.internal:host-gateway"]`. Otherwise use the host's LAN address.
- An empty base URL means `http://localhost:11434/v1`. In a container, `localhost` is the container itself, not the Docker host.
- Private and loopback addresses are allowed. Link-local and cloud metadata addresses are refused.

## Links in AI answers

Anyone who can send a log line to LogShed can put text in front of the AI, for example a request to add a harmful link. LogShed tells the model to treat logs as data, then checks the answer: a link that is not in your logs or instructions is shown as plain text, like `example[.]com/...`, and images are removed.

A link that does appear in the logs stays clickable, so be as careful with it as with a link in the logs themselves. The details are in [AI Answers and Log Text](../spec/security/web.md#ai-answers-and-log-text).

## Variables no longer used

| Variable | Default | Where to Configure | Description | Since |
|---|---|---|---|:---:|
| `LOGSHED_AI_THINKING_LEVEL` | *(empty)* | *(no longer used)* | Ignored since 1.5.0, with a warning at start-up. Remove it. | 1.3.0 |
| `LOGSHED_AI_THINKING_BUDGET` | *(empty)* | *(no longer used)* | Ignored since 1.5.0, with a warning at start-up. Remove it. | 1.1.0 |
