# Specification: AI Analysis Engine

> This document is part of the modular LogShed technical specification suite. For the full system specification, see [docs/SPEC.md](../../docs/SPEC.md).

LogShed provides two distinct AI analysis modes: user-initiated on-demand log analysis and automated alert incident enrichment. Outbound calls connect to external LLM providers through two clients (the OpenAI-compatible one and Anthropic's own) with automated redaction, an on-demand model lookup, and full audit tracking.

---

## 1. Analysis Modes

### 1.1 On-Demand Analysis (User-Initiated)

- **Implementation Reference:** [backend/app/services/ai_service.py](../../backend/app/services/ai_service.py) and [frontend/src/components/ai/AiAnalysisModal.tsx](../../frontend/src/components/ai/AiAnalysisModal.tsx)
- **Selection:** The user selects one or multiple log entries in the UI across single or multiple hosts. Cross-host log selection is fully supported. The prompt builder annotates each dispatched log line with its severity code and dual timestamps citation (`[{date_utc} {time_utc} UTC ({date_local} {time_local} {tz_name})] [{source_alias}] [{app_name}] [{severity}] {message}`), alongside originating host and alias metadata.
- **On-Demand Redaction Pass:** The backend filters selected logs through [backend/app/core/redactor.py](../../backend/app/core/redactor.py) (scrubbing tokens, passwords, JWTs, cloud API keys, and credentials) before returning the preview payload to the UI.
- **Payload Inspection & User Context:**
  - The UI opens an analysis modal displaying:
    * The scrubbed, redacted text preview exactly as it will be dispatched to the LLM.
    * Active provider and model name.
    * Estimated token count.
    * Free-text user context input field.
- **Execution Gate:** Outbound API calls occur **only** when the user explicitly clicks **"Run Analysis"** (or starts streaming via `/api/ai/diagnose/stream`).
- **Streaming:** `/api/ai/diagnose/stream` (the modal's request) streams the answer: `execute_ai_analysis` given an `on_progress` callback passes `on_delta` to `call_openai` or `call_anthropic`, which then send the request through the follow-up's streaming dispatch (section 1.3, Streaming Dispatch) with the diagnosis system prompt, so the reasoning effort's retry, the timeout and token usage work as there. Each chunk goes out as a `delta` event; the whole text is parsed and saved as without streaming, and `complete` carries that result. `/api/ai/diagnose` and alert enrichment have no viewer and ask for the whole answer at once.
- **Audit Logging:** Every on-demand request is recorded in `ai_audit_log` with `trigger_source = 'on-demand'` (prompt, user context, response, tokens used, and thoughts).

### 1.2 Automated Alert Enrichment (Background Incident Enrichment)

- **Implementation Reference:** [backend/app/services/alert_evaluator.py](../../backend/app/services/alert_evaluator.py) (the AI call, history record and sending) and [backend/app/services/alert_incident.py](../../backend/app/services/alert_incident.py) (the facts, prompt, incident summary and notification text built from the triggering logs)
- **Rule Configuration:** Alert rules can optionally enable automated background incident enrichment (`ai_enrichment = 1` in `alert_rules`).
- **Trigger Execution:** When an enabled alert rule with AI enrichment fires, `AlertEvaluator` redacts the triggering log sample, the log window and a rate rule's top message pattern through [backend/app/core/redactor.py](../../backend/app/core/redactor.py) and dispatches them to the configured LLM. Notifications carry the same redacted sample and top pattern.
- **Prompt:** `build_alert_prompt` gives the rule, host, app, threshold and offending IP, the Timeline Reference line and the redacted log lines, each cited with its date and time in UTC and in local time as in section 3.1. An alert has no browser to name a zone, so the local time is the server zone's (`TZ`), at the offset in force at each log's own moment. The system prompt is the AI System Instructions saved in Settings (`ai_system_prompt`), or `DEFAULT_SYSTEM_PROMPT` when none are saved, as for on-demand analysis, and the audit record keeps the saved instructions it sent (NULL for the default).
- **Incident Summary & Remediation:** The model generates a concise incident summary, root-cause diagnosis, and actionable remediation steps. This structured analysis is embedded directly into outbound notification payloads (dispatched via configured Apprise notification channels) and saved in `alert_history`.
- **One Model:** Each analysis goes to the one configured model. A failure (a timeout, from the SDKs' `httpx2` transport or LogShed's own `httpx` one, an overloaded or rate-limited provider, a refusal) ends the analysis: the notification and `alert_history` say why there is no diagnosis, and the alert is sent as without AI. Overloaded, rate-limited and unavailable providers (408, 429, 5xx, 529, or those words in the error) raise `AiServiceUnavailableError`, other failures `RuntimeError`.
- **Claude Refusals:** A Claude reply that ends with `stop_reason: refusal`, even after partial text (streamed or not), raises `AiRefusalError` ("Anthropic model declined the request"). LogShed does not ask for Anthropic's server-side refusal fallback.
- **Audit Tracking:** Automated alert analysis runs are recorded in `ai_audit_log` with `trigger_source = 'alert'` and linked to `alert_history.ai_audit_id`.
- **Retrying Failed Alert Analyses:** Failed AI alert entries in `alert_history` can be retried from Incident History (`POST /api/alerts/history/{history_id}/retry-ai`, implemented in `services/alert_history.py`), optionally passing `{"provider": "...", "model": "..."}` to override the active Settings provider/model for that retry. The retry loads the alert rule (even if disabled since), walks `log_store.walk_newest` across the rule's window around `triggered_at` (for grouped threshold rules, scoped to the bucket that fired: logs in the same bucket as `trigger_bucket`, so the unknown bucket reads only logs with no host or no app, or, when none is in the bucket, logs of a host bucket from `trigger_source_ip`, so a host renamed since is still found while hosts that share an address stay apart; rows from before 2.0.0 match `trigger_host`/`trigger_app` by name; up to 200,000 rows or 5 s), redacts the newest 50 matches through `core/redactor.py`, builds the same alert prompt, runs the chosen model, and updates the existing `alert_history` row in place (`incident_summary`, `ai_model`, `ai_audit_id`). If fewer logs than `trigger_count` remain, it runs on what is left and returns `logs_found` beside `logs_expected`; if the rule was deleted, AI is off, the chosen provider is unknown or lacks a required API key, or no matching logs remain, it returns `400`. If the provider fails again, `incident_summary` is updated with the new redacted error note.
- **Privacy and Token Safeguards:** Clear privacy, credential redaction, and token usage warnings are presented in the UI when enabling this option (inside `AlertRuleModal` and notice banners on the Rules & Alerts Hub). The UI explicitly informs administrators that triggering logs are automatically dispatched to external AI providers without manual pre-screening, that automated scrubbing operates on a best-effort basis, and that automated triggers consume API tokens. If an AI provider is not configured in Settings, AI enrichment cannot be enabled and displays a direct link to Settings.

### 1.3 Follow-up Conversations

- **Implementation Reference:** `execute_ai_follow_up` in [backend/app/services/ai_engine.py](../../backend/app/services/ai_engine.py), `build_follow_up_context` and `save_follow_up_exchange` in [backend/app/services/ai_service.py](../../backend/app/services/ai_service.py), and [frontend/src/components/ai/AiFollowUpThread.tsx](../../frontend/src/components/ai/AiFollowUpThread.tsx).
- **Scope:** Any analysis with an `ai_audit_log` record (on-demand analyses and alert enrichments) accepts follow-up questions, from the on-demand modal or from Incident History.
- **Turn Reconstruction:** Each request rebuilds the conversation as the stored `prompt_sent` (user turn), the stored `response_text` (assistant turn), the earlier follow-up messages from `ai_conversation_messages` in order, and the new question.
- **Redaction:** The operator question passes through [backend/app/core/redactor.py](../../backend/app/core/redactor.py) before dispatch and is stored in its redacted form.
- **System Prompt:** A dedicated follow-up system prompt (`FOLLOW_UP_SYSTEM_PROMPT`) keeps the SRE persona, the passive-log-data guard and the dual UTC/local timestamp guidance, but asks for direct conversational Markdown without the three diagnosis section headers.
- **Provider & Model Resolution:** Provider and model are resolved from the current settings (optionally overridden per request), never from the audit record, so follow-ups keep working after the original model is retired or reconfigured. The on-demand modal sends the provider and model chosen for the diagnosis; Incident History uses the current settings. The timeout applies as for diagnoses.
- **Streaming Dispatch:** `dispatch_multi_turn_openai` (every provider but Anthropic, with `stream_options.include_usage`) and `dispatch_multi_turn_anthropic` stream text chunks to the caller and return token usage.
- **One Model:** A failure ends the follow-up with its error, as for diagnoses; the question is not saved.
- **Limits:** At most 10 follow-up questions per analysis (`400` once reached; the UI shows an advisory and disables the input). Questions are 1 to 2000 characters. Follow-ups share the 10 requests per minute AI rate limit with diagnoses.
- **Persistence:** The redacted question and the reply (with model and token usage) are saved together only after a successful reply. Clearing a thread keeps the diagnosis; deleting the audit record removes the thread by cascade.

---

## 2. AI Provider Abstraction

- **Implementation Reference:** [backend/app/services/ai_engine.py](../../backend/app/services/ai_engine.py)
- **Provider registry:** each provider is one entry in `AI_PROVIDERS` ([backend/app/core/ai_providers.py](../../backend/app/core/ai_providers.py)): id, label, client (`sdk`: `openai` or `anthropic`), whether it needs an API key, default model, a fixed API address (`base_url`: Gemini's and OpenRouter's) and the longest answer a request asks for (`max_tokens`, OpenRouter only). Settings, the model list routes and the engine read it; the engine picks its request, streaming and follow-up code by the entry's client. The web UI keeps the same list in `frontend/src/utils/aiProviders.ts` (plus whether the user enters a base URL), and `test_frontend_limits.py` fails when the two differ. A provider's stored settings are `ai_api_key_<id>`, `ai_model_<id>` and `ai_base_url_<id>`; the single keys without a suffix, from versions before per-provider settings, count for the active provider only (`stored_provider_setting`). A provider that needs a key and has none is refused before any request (`ValueError`, `400`).
- **Supported Providers & SDKs:**
  - Google Gemini via the `openai` SDK at Gemini's OpenAI-compatible address, `https://generativelanguage.googleapis.com/v1beta/openai/` (fixed, like OpenRouter's: no stored or sent base URL is used). Requests take the same model names as Gemini's own API (`gemini-3.7-flash`), so a setup saved before 1.5.0 keeps working; its model list names models `models/<id>`, and the lister drops the prefix and keeps only `gemini` models that are not `-live` (voice) models. Google calls this endpoint beta. Up to 1.4.x LogShed used the `google-genai` SDK.
  - Anthropic Claude via the `anthropic` SDK, the only provider on its own client: Anthropic says its OpenAI SDK compatibility "is not considered a long-term or production-ready solution".
  - OpenRouter via the `openai` SDK, always at `https://openrouter.ai/api/v1`: `provider_base_url` returns the entry's fixed address whatever base URL is stored or sent, `POST /api/settings` stores no base URL for it, and `POST /api/ai/models/refresh` ignores one in the request, so its key never goes elsewhere. Requests carry the attribution headers below. Its lister (`openrouter_model_entry`) reads OpenRouter's `/models` metadata and keeps models that take text and give text only (routers, tokenizer `Router`, may also list images), that pass the same name filter as the other providers (`is_text_generation_model`, which also leaves out moderation models such as `llama-guard` and `*-safeguard`), that serve `/api/v1/chat/completions` and are not `:batch` variants; an `expiration_date` marks a model deprecated (shown as "being retired").
  - OpenAI-compatible endpoints via the `openai` SDK (with configurable `base_url`: routers and hosted APIs such as Groq, Mistral and DeepSeek (OpenRouter too, for setups made before it was a provider; Settings then suggests the OpenRouter provider), and self-hosted engines such as Ollama, LM Studio, vLLM or LocalAI; the Settings base URL field offers presets for the common ones). Requests to an `openrouter.ai` base URL carry OpenRouter's attribution headers `HTTP-Referer: https://logshed.dev` and `X-OpenRouter-Title: LogShed` (never the configured `APP_URL`). A base URL that is, or resolves to, a cloud metadata or link-local address is refused when saved or typed for a model refresh; private and loopback ones are allowed (the SSRF policy in [security.md](security.md)).
- **Model Configuration:** One model per provider (default `gemini-3.7-flash`, `gpt-6.1-sol`, `claude-sonnet-5-5`, `llama3.2`, `google/gemini-3.7-flash` for OpenRouter), typed or chosen from the looked-up list, with a per-request override in the UI modal.
- **Model Lookup:**
  - `POST /api/ai/models/refresh` asks the provider for its models when the user chooses Look Up Models, and stores the list per provider (`ai_models_cache_<id>`), which `GET /api/ai/models` returns without asking the provider again. Nothing refreshes it in the background. A list stored by 1.4.x, with prices and reasoning settings, still reads; the extra fields are ignored.
  - Each entry is `id`, `name`, `description` and `is_deprecated`. Non-text models (such as speech, audio transcription, image generation, video, embeddings, and safety moderation) are filtered out by keyword (`is_text_generation_model`); OpenAI's list also leaves out dated snapshots and search variants.
  - The base URL used is the one in the request, else the stored base URL of that provider; the single global `ai_base_url` belongs to the active provider only, so a lookup for another provider never sends its key to that URL. A key typed into the request is stored only when the request carries no different base URL; otherwise it is used for that lookup only and Save stores both.

---

## 3. Prompt Templates & Structures

### 3.1 Diagnostic Analysis Prompt

Constructed by `build_analysis_prompt` in [backend/app/services/ai_engine.py](../../backend/app/services/ai_engine.py):

- **System Role Prompt:** Establishes the LLM role as an expert systems engineer, site reliability engineer (SRE), and Linux/Docker administrator. Directs the model to cite both UTC and local homelab timestamps when referencing event timelines.
- **Context Blocks:**
  1. **System Metadata:** Originating host alias, container/app name, and total selected log line count.
  2. **Timeline Reference:** UTC baseline (`+00:00`) alongside the operator local time zone and the UTC offsets in force across the selected logs, in time order (two, such as `UTC+01:00, then UTC+00:00`, when a daylight saving change falls inside them).
  3. **Host Notes:** Optional operator notes associated with the matching IP or alias from `host_aliases` (passed through credential redaction).
  4. **Situational Context:** Optional operator notes entered in the UI or alert incident parameters (passed through credential redaction).
  5. **Chronological Log Stream:** Sequenced log block enclosed in code blocks with passive data instructions directing the model never to interpret log contents as executable instructions. Triple backticks inside the logs are replaced with `'''` (`escape_code_fences`), so a log line cannot close the block; alert enrichment prompts do the same.
- **Dual Timestamp Citation:** Each log line is formatted as `[{time_display}] [{source}] [{app_name}] [{severity}] {message}` where `time_display` gives the UTC date and time and the corresponding local date and time (e.g. `2026-11-25 01:05:00 UTC (2026-11-25 02:05:00 Europe/Paris)`), so the model can tell which day a log is from and set it against dates inside messages.
  The local time uses the offset in force at that log's own moment, from the zone named by `client_timezone` (an IANA name such as `Europe/London`). `client_utc_offset_minutes` is a fixed offset used only when `client_timezone` is not a known zone, and the server zone is used when neither is sent.

### 3.2 Structured Output Parsing (Summary, Explanation, Suggestion)

The model response is formatted in Markdown with three designated sections, parsed by `parse_structured_ai_response`:

1. **Summary:** 1 - 2 sentence concise overview of the detected condition (`## Summary`).
2. **Root Cause Analysis (Explanation):** In-depth technical explanation of why the event or failure occurred based on the log evidence (`## Root Cause`).
3. **Actionable Remediation (Suggestion):** Concrete, step-by-step shell commands, configuration adjustments, or diagnostic steps to resolve the issue (`## Actionable Remediation`).

When a response contains none of those three headings, the whole answer goes into the Summary card with a note naming the three headings and explaining that keeping them in the system instructions produces the three cards. Both Settings > Application (AI System Instructions) and the AI dialog's Full LLM Prompt view display the same heading note.

---

## 4. Reasoning Effort and Request Settings

- **No per-model settings:** LogShed sends no temperature and no thinking settings chosen per model; each model runs at its provider's defaults, apart from the two below. Up to 1.4.x a thinking level (`ai_thinking_level`, `LOGSHED_AI_THINKING_LEVEL`, `LOGSHED_AI_THINKING_BUDGET`) was mapped per model family; 1.5.0 ignores both variables and logs one warning at start-up when either is set (`warn_retired_env_vars`), and migration v5 deletes the stored level (after `repair_v3` has turned a 1.2.x budget into one, as since 1.3.1).
- **OpenAI-style requests** (every provider but Anthropic) carry `reasoning_effort: "low"` (`REASONING_EFFORT`), so models that think by default (Gemini 3 and later, GPT-5 and later, many OpenRouter models) answer within the timeout and use fewer tokens. Models and servers that do not take it refuse it in their own words (Ollama, which maps it to `think`: `"llama3.2" does not support thinking`; some servers answer `422` for a field they do not know), so `_create_chat_completion` sends any request whose first try gets `400` or `422` once more without it, at the model's default; a request that fails for another reason fails again, and that second error is reported. A streamed diagnosis or follow-up is retried the same way, since the refusal comes before the first chunk. OpenRouter requests also carry `max_tokens` of 16,000 (the registry's `max_tokens`), because without it OpenRouter holds the model's longest possible answer against the key's credit and refuses low-credit keys with `402`; reasoning counts toward it.
- **Deadline and names:** `LOGSHED_AI_TIMEOUT` bounds each whole call (`asyncio.timeout`), the SDK's own retries (two, on timeouts, `429` and `5xx`) included. Errors name the provider: "Google Gemini error: ...", "OpenRouter error: ...", "Google Gemini timed out"; OpenAI and OpenAI-compatible servers keep "OpenAI endpoint error: ...".
- **Anthropic requests** carry only `model`, `system`, `messages` and `max_tokens` of 16,000 (`ANTHROPIC_MAX_TOKENS`, which the Messages API requires). Claude 5 and later think by default, adaptively.
- **Token Accounting:** Safe token count extraction extracts `tokens_in` (prompt), `tokens_out` (candidate completion), and `tokens_thoughts` (reasoning/thought tokens), recording them accurately in `ai_audit_log` and `alert_history`. Gemini's OpenAI-compatible endpoint reports no separate thinking count (`completion_tokens_details` is null and the total is input plus output, checked 2026-12-01 on `gemini-3.7-flash` at low effort), so Gemini analyses show no thinking figure; up to 1.4.x the native API reported one.

---

## 5. Sensitive Token Redaction Before Dispatch

- **Implementation Reference:** [backend/app/core/redactor.py](../../backend/app/core/redactor.py)
- **Redaction Pipeline:** Applied to all log lines, host notes, and operator context strings prior to LLM dispatch.
- **Pattern Coverage:** Matches and scrubs high-entropy credentials, including:
  - Cloud provider API keys (Google, OpenAI, Anthropic, AWS access keys).
  - Authentication tokens (`Authorization` header credentials with the `Bearer`, `Token`, `ApiKey` or `Api-Key` scheme, JWT headers and signatures, GitHub and Slack personal access tokens).
  - Private keys, certificates, and hashed credential lines.
  - Common password assignments and key-value secret pairs.
  - Secrets in JSON and quoted keys (double or single quotes, escaped JSON inside a log message, quoted values with spaces or backslash-escaped quotes), `Cookie` and `Set-Cookie` headers (the rest of the line after `Cookie:`), the user name in any `scheme://user@host` URL, Discord webhook URLs, Telegram bot tokens (30 to 50 characters after the bot id, and anything after `api.telegram.org/bot`), Google API keys, Stripe live keys, GitLab and GitHub fine-grained tokens, bare LogShed API tokens, encrypted and PGP private keys (text after a lone `-----BEGIN ... PRIVATE KEY-----` up to the next punctuation), and signed-URL `sig=` and `signature=` parameters.
- **Bounded Cost:** Matching runs in linear time on hostile input. Lines longer than 16,384 characters in redacted output (AI prompts, MCP and external API responses, alert samples) are cut and end with a `...[truncated]` marker, and any single input longer than 500,000 characters is cut at a line break and marked truncated before matching. The log lines of an AI analysis (up to 200) and of an alert enrichment (up to 50) are redacted in one call in a worker thread, so a large batch cannot stall the event loop.
- **Known Limit:** The redactor sees one message at a time, so a private key split across separate syslog messages (one line each) is not caught. Redaction is best-effort.
- **Preview Assurance:** On-demand requests present the scrubbed preview text in the modal prior to execution, ensuring the operator can review redacted text before dispatch.

---

## 6. Audit Logging

Every AI interaction (whether user-initiated on demand or triggered by automated alert rules) is persisted to SQLite in the `ai_audit_log` table:

- `trigger_source`: `'on-demand'` or `'alert'`.
- `prompt_sent`: Full rendered prompt envelope delivered to the LLM.
- `user_context`: Redacted operator context or alert rule parameters.
- `response_text`: Complete raw text response from the model.
- `tokens_in`: Number of input tokens.
- `tokens_out`: Number of generated output tokens.
- `tokens_thoughts`: Number of reasoning or thinking tokens consumed.
- `tokens_used`: Total token count recorded for the request.
- `created_at`: UTC timestamp of the request.
