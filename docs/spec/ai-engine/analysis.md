# AI analysis

LogShed provides two distinct AI analysis modes: user-initiated on-demand log analysis and automated alert incident enrichment. Outbound calls connect to external LLM providers through two clients (the OpenAI-compatible one and Anthropic's own) with automated redaction, an on-demand model lookup, and full audit tracking.

## Analysis Modes

### On-Demand Analysis (User-Initiated)

- **Implementation Reference:** [backend/app/services/ai_service.py](../../../backend/app/services/ai_service.py) and [frontend/src/components/ai/AiAnalysisModal.tsx](../../../frontend/src/components/ai/AiAnalysisModal.tsx)
- **Selection:** The user selects one or multiple log entries in the UI across single or multiple hosts. Cross-host log selection is fully supported. The prompt builder annotates each dispatched log line with its severity code and dual timestamps citation (`[{date_utc} {time_utc} UTC ({date_local} {time_local} {tz_name})] [{source_alias}] [{app_name}] [{severity}] {message}`), alongside originating host and alias metadata.
- **On-Demand Redaction Pass:** The backend filters selected logs through [backend/app/core/redactor.py](../../../backend/app/core/redactor.py) (scrubbing tokens, passwords, JWTs, cloud API keys, and credentials) before returning the preview payload to the UI.
- **Payload Inspection & User Context:**
  - The UI opens an analysis modal displaying:
    * The scrubbed, redacted text preview exactly as it will be dispatched to the LLM.
    * Active provider and model name.
    * Estimated token count.
    * Free-text user context input field.
- **Execution Gate:** Outbound API calls occur **only** when the user explicitly clicks **"Run Analysis"** (or starts streaming via `/api/ai/diagnose/stream`).
- **Streaming:** `/api/ai/diagnose/stream` (the modal's request) streams the answer: `execute_ai_analysis` given an `on_progress` callback passes `on_delta` to `call_openai` or `call_anthropic`, which then send the request through the follow-up's streaming dispatch ([Follow-up Conversations](#follow-up-conversations), Streaming Dispatch) with the diagnosis system prompt, so the reasoning effort's retry, the timeout and token usage work as there. Each chunk goes out as a `delta` event; the whole text is parsed and saved as without streaming, and `complete` carries that result. `/api/ai/diagnose` and alert enrichment have no viewer and ask for the whole answer at once.
- **Audit Logging:** Every on-demand request is recorded in `ai_audit_log` with `trigger_source = 'on-demand'` (prompt, user context, response, tokens used, and thoughts).

### Automated Alert Enrichment (Background Incident Enrichment)

- **Implementation Reference:** [backend/app/services/alert_evaluator.py](../../../backend/app/services/alert_evaluator.py) (the AI call, history record and sending) and [backend/app/services/alert_incident.py](../../../backend/app/services/alert_incident.py) (the facts, prompt, incident summary and notification text built from the triggering logs)
- **Rule Configuration:** Alert rules can optionally enable automated background incident enrichment (`ai_enrichment = 1` in `alert_rules`).
- **Trigger Execution:** When an enabled alert rule with AI enrichment fires, `AlertEvaluator` redacts the triggering log sample, the log window and a rate rule's top message pattern through [backend/app/core/redactor.py](../../../backend/app/core/redactor.py) and dispatches them to the configured LLM. Notifications carry the same redacted sample and top pattern.
- **Prompt:** `build_alert_prompt` gives the rule, host, app, threshold and offending IP, the Timeline Reference line and the redacted log lines, each cited with its date and time in UTC and in local time as in [Diagnostic Analysis Prompt](#diagnostic-analysis-prompt). An alert has no browser to name a zone, so the local time is the server zone's (`TZ`), at the offset in force at each log's own moment. The system prompt is the AI System Instructions saved in Settings (`ai_system_prompt`), or `DEFAULT_SYSTEM_PROMPT` when none are saved, as for on-demand analysis, and the audit record keeps the saved instructions it sent (NULL for the default).
- **Incident Summary & Remediation:** The model generates a concise incident summary, root-cause diagnosis, and actionable remediation steps. This structured analysis is embedded directly into outbound notification payloads (dispatched via configured Apprise notification channels) and saved in `alert_history`.
- **Prompt Size:** The log text of an alert prompt is held to 100,000 characters, as in on-demand analysis (`truncate_logs_to_budget`): the newest logs stay, after a notice that older ones were left out. The prompt of a new-pattern alert has the same limit, in whole patterns, and says how many it left out.
- **One Model:** Each analysis goes to the one configured model. A failure (a timeout, from the SDKs' `httpx2` transport or LogShed's own `httpx` one, an overloaded or rate-limited provider, a refusal) ends the analysis: the notification and `alert_history` say why there is no diagnosis, and the alert is sent as without AI. Overloaded, rate-limited and unavailable providers (408, 429, 5xx, 529, or those words in the error) raise `AiServiceUnavailableError`, other failures `RuntimeError`.
- **Claude Refusals:** A Claude reply that ends with `stop_reason: refusal`, even after partial text (streamed or not), raises `AiRefusalError` ("Anthropic model declined the request"). LogShed does not ask for Anthropic's server-side refusal fallback.
- **Audit Tracking:** Automated alert analysis runs are recorded in `ai_audit_log` with `trigger_source = 'alert'` and linked to `alert_history.ai_audit_id`.
- **Retrying Failed Alert Analyses:** Failed AI alert entries in `alert_history` can be retried from Incident History (`POST /api/alerts/history/{history_id}/retry-ai`, implemented in `services/alert_history.py`), optionally passing `{"provider": "...", "model": "..."}` to override the active Settings provider/model for that retry. The retry loads the alert rule (even if disabled since), walks `log_store.walk_newest` across the rule's window around `triggered_at` (for grouped threshold rules, scoped to the bucket that fired: logs in the same bucket as `trigger_bucket`, so the unknown bucket reads only logs with no host or no app, or, when none is in the bucket, logs of a host bucket from `trigger_source_ip`, so a host renamed since is still found while hosts that share an address stay apart; rows from before 2.0.0 match `trigger_host`/`trigger_app` by name; up to 200,000 rows or 5 s), redacts the newest 50 matches through `core/redactor.py`, builds the same alert prompt, runs the chosen model, and updates the existing `alert_history` row in place (`incident_summary`, `ai_model`, `ai_audit_id`). If fewer logs than `trigger_count` remain, it runs on what is left and returns `logs_found` beside `logs_expected`; if the rule was deleted, AI is off, the chosen provider is unknown or lacks a required API key, or no matching logs remain, it returns `400`. If the provider fails again, `incident_summary` is updated with the new redacted error note.
- **Privacy and Token Safeguards:** Clear privacy, credential redaction, and token usage warnings are presented in the UI when enabling this option (inside `AlertRuleModal` and notice banners on the Rules & Alerts Hub). The UI explicitly informs administrators that triggering logs are automatically dispatched to external AI providers without manual pre-screening, that automated scrubbing operates on a best-effort basis, and that automated triggers consume API tokens. If an AI provider is not configured in Settings, AI enrichment cannot be enabled and displays a direct link to Settings.

### Follow-up Conversations

- **Implementation Reference:** `execute_ai_follow_up` in [backend/app/services/ai_engine.py](../../../backend/app/services/ai_engine.py), `build_follow_up_context` and `save_follow_up_exchange` in [backend/app/services/ai_service.py](../../../backend/app/services/ai_service.py), and [frontend/src/components/ai/AiFollowUpThread.tsx](../../../frontend/src/components/ai/AiFollowUpThread.tsx).
- **Scope:** Any analysis with an `ai_audit_log` record (on-demand analyses and alert enrichments) accepts follow-up questions, from the on-demand modal or from Incident History.
- **Turn Reconstruction:** Each request rebuilds the conversation as the stored `prompt_sent` (user turn), the stored `response_text` (assistant turn), the earlier follow-up messages from `ai_conversation_messages` in order, and the new question.
- **Redaction:** The operator question passes through [backend/app/core/redactor.py](../../../backend/app/core/redactor.py) before dispatch and is stored in its redacted form.
- **System Prompt:** A dedicated follow-up system prompt (`FOLLOW_UP_SYSTEM_PROMPT`) keeps the SRE persona, the passive-log-data guard and the dual UTC/local timestamp guidance, but asks for direct conversational Markdown without the three diagnosis section headers.
- **Provider & Model Resolution:** Provider and model are resolved from the current settings (optionally overridden per request), never from the audit record, so follow-ups keep working after the original model is retired or reconfigured. The on-demand modal sends the provider and model chosen for the diagnosis; Incident History uses the current settings. The timeout applies as for diagnoses.
- **Streaming Dispatch:** `dispatch_multi_turn_openai` (every provider but Anthropic, with `stream_options.include_usage`) and `dispatch_multi_turn_anthropic` stream text chunks to the caller and return token usage.
- **One Model:** A failure ends the follow-up with its error, as for diagnoses; the question is not saved.
- **Limits:** At most 10 follow-up questions per analysis (`400` once reached; the UI shows an advisory and disables the input). Questions are 1 to 2000 characters. Follow-ups share the 10 requests per minute AI rate limit with diagnoses.
- **Persistence:** The redacted question and the reply (with model and token usage) are saved together only after a successful reply. Clearing a thread keeps the diagnosis; deleting the audit record removes the thread by cascade.

## Prompt Templates & Structures

### Diagnostic Analysis Prompt

Constructed by `build_analysis_prompt` in [backend/app/services/ai_engine.py](../../../backend/app/services/ai_engine.py):

- **System Role Prompt:** Establishes the LLM role as an expert systems engineer, site reliability engineer (SRE), and Linux/Docker administrator. Directs the model to cite both UTC and local homelab timestamps when referencing event timelines.
- **Context Blocks:**
  1. **System Metadata:** Originating host alias, container/app name, and total selected log line count.
  2. **Timeline Reference:** UTC baseline (`+00:00`) alongside the operator local time zone and the UTC offsets in force across the selected logs, in time order (two, such as `UTC+01:00, then UTC+00:00`, when a daylight saving change falls inside them).
  3. **Host Notes:** Optional operator notes associated with the matching IP or alias from `host_aliases` (passed through credential redaction).
  4. **Situational Context:** Optional operator notes entered in the UI or alert incident parameters (passed through credential redaction).
  5. **Chronological Log Stream:** Sequenced log block enclosed in code blocks with passive data instructions directing the model never to interpret log contents as executable instructions. Triple backticks inside the logs are replaced with `'''` (`escape_code_fences`), so a log line cannot close the block; alert enrichment prompts do the same.
- **Dual Timestamp Citation:** Each log line is formatted as `[{time_display}] [{source}] [{app_name}] [{severity}] {message}` where `time_display` gives the UTC date and time and the corresponding local date and time (e.g. `2026-11-25 01:05:00 UTC (2026-11-25 02:05:00 Europe/Paris)`), so the model can tell which day a log is from and set it against dates inside messages.
  The local time uses the offset in force at that log's own moment, from the zone named by `client_timezone` (an IANA name such as `Europe/London`). `client_utc_offset_minutes` is a fixed offset used only when `client_timezone` is not a known zone, and the server zone is used when neither is sent.

### Structured Output Parsing (Summary, Explanation, Suggestion)

The model response is formatted in Markdown with three designated sections, parsed by `parse_structured_ai_response`:

1. **Summary:** 1 - 2 sentence concise overview of the detected condition (`## Summary`).
2. **Root Cause Analysis (Explanation):** In-depth technical explanation of why the event or failure occurred based on the log evidence (`## Root Cause`).
3. **Actionable Remediation (Suggestion):** Concrete, step-by-step shell commands, configuration adjustments, or diagnostic steps to resolve the issue (`## Actionable Remediation`).

When a response contains none of those three headings, the whole answer goes into the Summary card with a note naming the three headings and explaining that keeping them in the system instructions produces the three cards. Both Settings > Application (AI System Instructions) and the AI dialog's Full LLM Prompt view display the same heading note.

## Audit Logging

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
