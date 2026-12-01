// @vitest-environment node
import { describe, it, expect } from 'vitest';
import {
  DEFAULT_SYSTEM_PROMPT,
  SYSTEM_INSTRUCTIONS_HEADER,
  USER_ANALYSIS_PROMPT_HEADER,
  buildFullEnvelope,
  parseFullEnvelope,
  normalizePrompt,
  isTextModel,
  aiModelOption,
} from '../utils/aiPrompt.ts';
import { isOpenRouterUrl } from '../utils/aiProviders.ts';
import { makeAiModelInfo } from './apiFixtures.ts';

describe('aiPrompt utilities', () => {
  it('buildFullEnvelope joins system instructions and user analysis prompt with headers', () => {
    const sys = 'You are a test assistant.';
    const user = 'Here are the logs.';
    const envelope = buildFullEnvelope(sys, user);

    expect(envelope).toContain(SYSTEM_INSTRUCTIONS_HEADER);
    expect(envelope).toContain('You are a test assistant.');
    expect(envelope).toContain(USER_ANALYSIS_PROMPT_HEADER);
    expect(envelope).toContain('Here are the logs.');
  });

  it('buildFullEnvelope falls back to DEFAULT_SYSTEM_PROMPT when system prompt is empty', () => {
    const envelope = buildFullEnvelope('', 'User logs');
    expect(envelope).toContain(DEFAULT_SYSTEM_PROMPT.trim());
    expect(envelope).toContain('User logs');
  });

  it('parseFullEnvelope correctly parses envelope with both headers', () => {
    const customSys = 'Custom instructions for debugging.';
    const customUser = 'Custom logs payload.';
    const envelope = `${SYSTEM_INSTRUCTIONS_HEADER}\n${customSys}\n\n${USER_ANALYSIS_PROMPT_HEADER}\n${customUser}`;

    const parsed = parseFullEnvelope(envelope, DEFAULT_SYSTEM_PROMPT);
    expect(parsed.systemPrompt).toBe(customSys);
    expect(parsed.userPrompt).toBe(customUser);
  });

  it('parseFullEnvelope gracefully handles edited text missing standard headers', () => {
    const rawEdited = 'Just raw user prompt text without delimiter headers';
    const parsed = parseFullEnvelope(rawEdited, 'Fallback System Prompt');
    expect(parsed.systemPrompt).toBe('Fallback System Prompt');
    expect(parsed.userPrompt).toBe(rawEdited);
  });

  it('DEFAULT_SYSTEM_PROMPT uses universal terminology without Americanisms', () => {
    expect(DEFAULT_SYSTEM_PROMPT).toContain('redacted server/container logs');
    expect(DEFAULT_SYSTEM_PROMPT).not.toContain('sanitized');
    expect(DEFAULT_SYSTEM_PROMPT).not.toContain('analyze');
  });

  it('normalizePrompt trims whitespace and normalizes CRLF to LF', () => {
    expect(normalizePrompt('  hello\r\nworld  \n')).toBe('hello\nworld');
    expect(normalizePrompt(null)).toBe('');
    expect(normalizePrompt(undefined)).toBe('');
    expect(normalizePrompt('line1\nline2')).toBe('line1\nline2');
    expect(normalizePrompt('line1\r\nline2')).toBe('line1\nline2');
    expect(normalizePrompt(DEFAULT_SYSTEM_PROMPT.replace(/\n/g, '\r\n'))).toBe(
      normalizePrompt(DEFAULT_SYSTEM_PROMPT)
    );
  });

  it('isTextModel identifies text generation models and filters out non-text models', () => {
    // Valid text models
    expect(isTextModel('gemini-3.7-flash')).toBe(true);
    expect(isTextModel('gemini-3.8-flash')).toBe(true);
    expect(isTextModel('gpt-4o')).toBe(true);
    expect(isTextModel('gpt-4o-mini')).toBe(true);
    expect(isTextModel('llama3.2:3b')).toBe(true);
    expect(isTextModel('mistral-large')).toBe(true);

    // Audio / Speech / Transcribe models
    expect(isTextModel('transcribe')).toBe(false);
    expect(isTextModel('whisper-1')).toBe(false);
    expect(isTextModel('tts-1')).toBe(false);
    expect(isTextModel('speech-to-text')).toBe(false);
    expect(isTextModel('gpt-4o-realtime-preview')).toBe(false);

    // Image / Video models
    expect(isTextModel('image')).toBe(false);
    expect(isTextModel('imagen-3')).toBe(false);
    expect(isTextModel('dall-e-3')).toBe(false);
    expect(isTextModel('stable-diffusion-xl')).toBe(false);
    expect(isTextModel('veo-2')).toBe(false);

    // Embeddings / Moderation
    expect(isTextModel('text-embedding-3-small')).toBe(false);
    expect(isTextModel('text-moderation-latest')).toBe(false);

    // Computer-use models
    expect(isTextModel('gemini-2.5-computer-use-preview-10-2025')).toBe(false);
    expect(isTextModel('claude-3-7-sonnet-computer-use')).toBe(false);

    // Empty or invalid input
    expect(isTextModel('')).toBe(false);
  });
});


describe('model rows', () => {
  it('show the model id', () => {
    expect(aiModelOption(makeAiModelInfo({ id: 'gemini-3.7-flash', name: 'Gemini 3.7 Flash' }))).toEqual({
      value: 'gemini-3.7-flash',
      label: 'gemini-3.7-flash',
    });
  });

  it('say when the provider is retiring a model', () => {
    expect(aiModelOption(makeAiModelInfo({ id: 'z-ai/glm-5.1', name: 'GLM', is_deprecated: true }))).toEqual({
      value: 'z-ai/glm-5.1',
      label: 'z-ai/glm-5.1',
      hint: 'being retired',
    });
  });
});

describe('isOpenRouterUrl', () => {
  it('is true for openrouter.ai and its subdomains only, as the server decides', () => {
    expect(isOpenRouterUrl('https://openrouter.ai/api/v1')).toBe(true);
    expect(isOpenRouterUrl(' https://eu.OpenRouter.ai/api/v1/ ')).toBe(true);
    expect(isOpenRouterUrl('https://notopenrouter.ai/api/v1')).toBe(false);
    expect(isOpenRouterUrl('https://openrouter.ai.example.com/v1')).toBe(false);
    expect(isOpenRouterUrl('')).toBe(false);
    expect(isOpenRouterUrl('not a url')).toBe(false);
  });
});
