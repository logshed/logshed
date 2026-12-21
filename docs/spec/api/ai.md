# AI endpoints and stream events

## AI Analysis Engine

| Method | Endpoint | Purpose | Payload / Parameters | Response Model | Status Codes |
| --- | --- | --- | --- | --- | --- |
| `POST` | `/api/ai/preview` | Generate redacted preview and token estimate | `{"log_ids": [101, 102], "user_context": "...", "prompt_override": "...", "client_timezone": "...", "client_utc_offset_minutes": ...}` (`log_ids` 1-200 entries; `user_context` at most 20,000 characters and `prompt_override` at most 200,000, `422` beyond) | `AiPreviewResponse` | `200`, `422` |
| `POST` | `/api/ai/diagnose` | Execute user-confirmed AI diagnosis (rate-limited) | `{"log_ids": [101, 102], "user_context": "...", "prompt_override": "...", "system_prompt_override": "...", "provider": "...", "model": "...", "client_timezone": "...", "client_utc_offset_minutes": ...}` (`user_context` at most 20,000 characters; `prompt_override` and `system_prompt_override` at most 200,000 each, `422` beyond) | `AiDiagnosisResponse` | `200`, `400`, `422`, `429`, `502` (provider failure), `504` (timeout) |
| `POST` | `/api/ai/diagnose/stream` | Stream the diagnosis via SSE as the model writes it (event payloads in [AI Stream Event Payloads](#ai-stream-event-payloads)) | Same payload as `/api/ai/diagnose` | Server-Sent Events (`text/event-stream`) | `200`, `400`, `422`, `429` |
| `GET` | `/api/ai/audit/{audit_id}/messages` | Read the follow-up conversation thread for an AI analysis (on-demand or alert enrichment) | None | `AiConversationHistoryResponse` (`audit_id`, `messages` of `{id, role, content, tokens_used, model, created_at}`, `turn_count`, `max_turns` = 10) | `200`, `404` |
| `DELETE` | `/api/ai/audit/{audit_id}/messages` | Clear the follow-up thread, keeping the diagnosis itself | None | `MessageResponse` (`{"status": "ok", "detail": "Conversation thread cleared successfully."}`) | `200`, `404` |
| `POST` | `/api/ai/audit/{audit_id}/follow-up` | Ask a follow-up question about an AI analysis (shares the AI rate limit with diagnoses; at most 10 questions per analysis). The question is redacted before dispatch; provider and model resolve from current settings unless overridden | `{"message": "...", "provider": "...", "model": "..."}` (`message` 1-2000 characters after trimming; `provider` and `model` optional) | `AiFollowUpResponse` (`message`, `tokens_in`, `tokens_out`, `tokens_thoughts`, `tokens_used`, `model_used`, `turn_count`, `max_turns`) | `200`, `400` (turn limit reached, AI disabled, invalid provider), `404`, `422`, `429`, `502` (provider failure), `504` (timeout) |
| `POST` | `/api/ai/audit/{audit_id}/follow-up/stream` | Stream a follow-up reply via SSE (event payloads in [AI Stream Event Payloads](#ai-stream-event-payloads)) | Same payload as `/api/ai/audit/{audit_id}/follow-up` | Server-Sent Events (`text/event-stream`) | `200`, `400`, `404`, `422`, `429` |
| `GET` | `/api/ai/models` | Read the models last looked up for the configured or requested provider (read-only; never calls the provider) | Query params: `provider` (`gemini`, `openai`, `anthropic`, `openai_compatible`, `openrouter`) | `AiModelsResponse` (each model: `id`, `name`, `description`, `is_deprecated`) | `200` |
| `POST` | `/api/ai/models/refresh` | Look up the provider's models now and store the list, optionally with an unsaved key. A typed `base_url` gets the checks of a saved one (an http(s) URL whose host is not, and does not resolve to, a link-local or cloud metadata address) | Query params: `provider`; optional body `{"api_key": "...", "base_url": "..."}` | `AiModelsResponse` | `200`, `422` |

## AI Stream Event Payloads
`POST /api/ai/diagnose/stream` and `POST /api/ai/audit/{audit_id}/follow-up/stream` return `text/event-stream`. Every event is one `data:` line holding a JSON object whose `stage` field names the event. The server also sends an SSE comment line, `: ping`, every 15 seconds while a model call is quiet, so reverse proxies do not close the connection; clients ignore it.

| `stage` | Fields | Sent |
| --- | --- | --- |
| `init` | `model`, `message` | First event of every stream |
| `calling` | `model`, `message` | Before the model call |
| `delta` | `content` (text chunk) | For each chunk of the answer's text, in order |
| `complete` | `result` (`AiDiagnosisResponse` or `AiFollowUpResponse`) | Last event on success: the saved result, which a client shows in place of the chunks (a diagnosis is split into its three sections) |
| `error` | `message` (redacted text) | Last event on failure |

Closing the connection cancels the running model call.
