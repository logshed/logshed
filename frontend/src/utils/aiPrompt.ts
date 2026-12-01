import { AiModelInfo } from '../types.ts';
import { AI_PROVIDERS, DEFAULT_AI_PROVIDER } from './aiProviders.ts';

/**
 * Shared AI prompt constants and helper functions.
 */

/** The model each provider uses when none is chosen (from utils/aiProviders.ts). */
export const DEFAULT_PROVIDER_MODELS: Record<string, string> = Object.fromEntries(
  AI_PROVIDERS.map((p) => [p.id, p.defaultModel]),
);

export const DEFAULT_AI_MODEL = DEFAULT_PROVIDER_MODELS[DEFAULT_AI_PROVIDER];

export const DEFAULT_SYSTEM_PROMPT = `You are an expert systems engineer, site reliability engineer (SRE), and Linux/Docker administrator.
Review the following redacted server/container logs and provide a structured diagnosis in Markdown format.

Log timestamps cite both UTC and the operator homelab local time (for example, 01:05:00 UTC (02:05:00 local)). When referencing specific event times or advising the operator to inspect logs on host systems, cite both the UTC time and the corresponding local time to avoid confusion across server and host timezones.

Your response MUST include the following three sections with exact headers:
## Summary
A concise 1-2 sentence overview of the issue.

## Root Cause
A detailed explanation of why the event or failure occurred based on the log evidence.

## Actionable Remediation
Step-by-step commands, configuration fixes, or debugging steps to resolve the issue.`;

export const SYSTEM_INSTRUCTIONS_HEADER = '=== SYSTEM INSTRUCTIONS ===';
export const USER_ANALYSIS_PROMPT_HEADER = '=== USER ANALYSIS PROMPT ===';

/**
 * Normalize prompt text by stripping Windows CRLF line endings and trimming leading/trailing whitespace.
 */
export function normalizePrompt(text: string | null | undefined): string {
  return (text || '').replace(/\r\n/g, '\n').trim();
}

/**
 * Assemble the complete prompt envelope for full LLM dispatch or copying.
 */
export function buildFullEnvelope(systemPrompt: string, userPrompt: string): string {
  const cleanSys = normalizePrompt(systemPrompt || DEFAULT_SYSTEM_PROMPT);
  const cleanUser = normalizePrompt(userPrompt || '');
  return `${SYSTEM_INSTRUCTIONS_HEADER}\n${cleanSys}\n\n${USER_ANALYSIS_PROMPT_HEADER}\n${cleanUser}`;
}

/**
 * Parse an envelope back into system instructions and user analysis prompt.
 */
export function parseFullEnvelope(
  fullText: string,
  fallbackSystemPrompt: string
): { systemPrompt: string; userPrompt: string } {
  const sysIdx = fullText.indexOf(SYSTEM_INSTRUCTIONS_HEADER);
  const userIdx = fullText.indexOf(USER_ANALYSIS_PROMPT_HEADER);

  if (sysIdx !== -1 && userIdx !== -1 && userIdx > sysIdx) {
    const prefix = fullText.slice(0, sysIdx).trim();
    const sysBody = fullText.slice(sysIdx + SYSTEM_INSTRUCTIONS_HEADER.length, userIdx).trim();
    const sys = prefix ? (sysBody ? `${prefix}\n${sysBody}` : prefix) : sysBody;
    const user = fullText.slice(userIdx + USER_ANALYSIS_PROMPT_HEADER.length).trim();
    return {
      systemPrompt: sys || fallbackSystemPrompt,
      userPrompt: user,
    };
  }

  if (userIdx !== -1) {
    const sys = fullText.slice(0, userIdx).trim();
    const user = fullText.slice(userIdx + USER_ANALYSIS_PROMPT_HEADER.length).trim();
    return {
      systemPrompt: sys || fallbackSystemPrompt,
      userPrompt: user,
    };
  }

  // If user stripped the delimiter headers, treat the entire string as the analysis prompt
  return {
    systemPrompt: fallbackSystemPrompt,
    userPrompt: fullText.trim(),
  };
}

export const NON_TEXT_MODEL_KEYWORDS: string[] = [
  'transcribe',
  'transcription',
  'whisper',
  'audio',
  'speech',
  'voice',
  'tts',
  'stt',
  'realtime',
  'image',
  'imagen',
  'dall-e',
  'dalle',
  'flux',
  'diffusion',
  'midjourney',
  'veo',
  'video',
  'canvas',
  'embedding',
  'embed',
  'moderation',
  'rerank',
  'computer-use',
  'computer_use',
];

/**
 * Returns True if modelId is a text-generation/chat model, False if it is an audio/image/embedding model.
 */
export function isTextModel(modelId: string): boolean {
  const low = (modelId || '').toLowerCase();
  if (!low) return false;
  return !NON_TEXT_MODEL_KEYWORDS.some((kw) => low.includes(kw));
}

/** A model as a row of the model dropdowns: its id, with a note when the provider is retiring it (OpenRouter). */
export function aiModelOption(m: AiModelInfo): { value: string; label: string; hint?: string } {
  return { value: m.id, label: m.id, ...(m.is_deprecated ? { hint: 'being retired' } : {}) };
}
