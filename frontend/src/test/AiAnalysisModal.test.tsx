import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { AiAnalysisModal, MAX_USER_CONTEXT_LENGTH } from '../components/ai/AiAnalysisModal.tsx';
import { AiDiagnosisResponse, AiDiagnosisStreamEvent, LogEntry } from '../types.ts';
import * as aiApi from '../api/ai.ts';
import * as settingsApi from '../api/settings.ts';
import * as clipboardUtil from '../utils/clipboard.ts';
import { chooseOption, optionLabels, shownValue } from './selectDropdownHelpers.ts';
import { makeAiConversationMessage, makeAiDiagnosisResponse, makeAiModelInfo, makeAiModelsResponse, makeAiPreviewResponse, makeSystemSettings } from './apiFixtures.ts';
import { getAllByTooltip, getByTooltip } from './tooltipQueries.ts';

const modelDropdown = (name: 'AI Model' | 'AI Provider') =>
  screen.getByRole('button', { name: new RegExp(`^${name} `) });

describe('AiAnalysisModal Component (Items #10, #23, #26, #27, #28)', () => {
  const sampleLogs: LogEntry[] = [
    {
      id: 1,
      timestamp: '2026-09-04T08:00:00.000Z',
      received_at: '2026-09-04T08:00:00.100Z',
      source_ip: '192.168.1.1',
      source_alias: 'router',
      app_name: 'dnsmasq',
      facility: 1,
      severity: 3,
      message: 'query failed: upstream DNS server refused connection',
      raw: 'raw dnsmasq log',
    },
    {
      id: 2,
      timestamp: '2026-09-04T08:00:01.000Z',
      received_at: '2026-09-04T08:00:01.100Z',
      source_ip: '192.168.1.1',
      source_alias: 'router',
      app_name: 'dnsmasq',
      facility: 1,
      severity: 4,
      message: 'retrying upstream DNS server at 1.1.1.1:53',
      raw: 'raw dnsmasq retry',
    },
  ];

  const samplePreview = makeAiPreviewResponse({
    redacted_prompt:
      "### System Metadata\n- Host / Source: router\n- Container / Service: dnsmasq\n- Total Selected Logs: 2\n\n### Redacted Log Stream (Chronological)\n```\n[2026-09-04T08:00:00.000Z] [dnsmasq] query failed: upstream DNS server refused connection\n[2026-09-04T08:00:01.000Z] [dnsmasq] retrying upstream DNS server at 1.1.1.1:53\n```\n\nPlease review these logs and provide Summary, Root Cause, and Actionable Remediation.",
    estimated_tokens: 280,
    provider: 'gemini',
    model: 'gemini-3.7-flash',
    log_count: 2,
    source_alias: 'router',
    app_name: 'dnsmasq',
    system_prompt:
      'You are an expert systems engineer, site reliability engineer (SRE), and Linux/Docker administrator.\nReview the following redacted server/container logs and provide a structured diagnosis in Markdown format.\n\nYour response MUST include the following three sections with exact headers:\n## Summary\nA concise 1-2 sentence overview of the issue.\n\n## Root Cause\nA detailed explanation of why the event or failure occurred based on the log evidence.\n\n## Actionable Remediation\nStep-by-step commands, configuration fixes, or debugging steps to resolve the issue.',
  });

  beforeEach(() => {
    vi.clearAllMocks();
    vi.spyOn(aiApi, 'previewAiPrompt').mockResolvedValue(samplePreview);
    vi.spyOn(aiApi, 'diagnoseLogs').mockResolvedValue(makeAiDiagnosisResponse({
      summary: 'DNS server connection refused.',
      root_cause: 'Upstream 1.1.1.1 DNS is unreachable.',
      remediation: 'Check firewall routing and DNS configuration.',
      model_used: 'gemini-3.7-flash',
      tokens_in: 285,
      tokens_out: 45,
      tokens_thoughts: 0,
      tokens_used: 330,
      audit_id: 12,
    }));
    vi.spyOn(aiApi, 'fetchConversationMessages').mockResolvedValue({
      audit_id: 12,
      messages: [],
      turn_count: 0,
      max_turns: 10,
    });
    vi.spyOn(aiApi, 'getAiModels').mockResolvedValue(makeAiModelsResponse({
      provider: 'gemini',
      models: [
        makeAiModelInfo({ id: 'gemini-3.7-flash', name: 'Gemini 3.7 Flash' }),
        makeAiModelInfo({ id: 'gemini-2.5-flash', name: 'Gemini 2.5 Flash' }),
        makeAiModelInfo({ id: 'gemini-2.5-pro', name: 'Gemini 2.5 Pro' }),
      ],
      has_api_key: true,
      cached_at: null,
      is_live: true,
    }));
  });

  it('renders an editable textarea instead of read-only div with full prompt visibility', async () => {
    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    await waitFor(() => {
      expect(aiApi.previewAiPrompt).toHaveBeenCalledWith(
        expect.objectContaining({ log_ids: [1, 2] }),
        expect.objectContaining({ signal: expect.any(AbortSignal) })
      );
    });

    // The prompt is rendered inside an editable textarea
    const promptTextarea = await screen.findByPlaceholderText('Redacted prompt...');
    expect(promptTextarea.tagName.toLowerCase()).toBe('textarea');
    expect((promptTextarea as HTMLTextAreaElement).value).toContain('### System Metadata');
    expect((promptTextarea as HTMLTextAreaElement).value).toContain('query failed: upstream DNS server refused connection');

    // Does NOT have max-h-48 CSS height clipping
    expect(promptTextarea.className).not.toContain('max-h-48');
  });

  it('allows inline prompt editing and displays (modified) tag and Reset Prompt button', async () => {
    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    const promptTextarea = await screen.findByPlaceholderText('Redacted prompt...');
    expect(screen.queryByText('Reset Prompt')).not.toBeInTheDocument();
    expect(screen.queryByText('(modified)')).not.toBeInTheDocument();

    // Directly edit prompt in textarea
    fireEvent.change(promptTextarea, {
      target: { value: 'Custom operator edited prompt with pruned logs' },
    });

    expect((promptTextarea as HTMLTextAreaElement).value).toBe('Custom operator edited prompt with pruned logs');
    expect(screen.getByText('(modified)')).toBeInTheDocument();
    expect(screen.getByText('Reset Prompt')).toBeInTheDocument();

    // Clicking Reset Prompt restores the original generated prompt
    fireEvent.click(screen.getByText('Reset Prompt'));
    expect((promptTextarea as HTMLTextAreaElement).value).toContain('### System Metadata');
    expect(screen.queryByText('(modified)')).not.toBeInTheDocument();
    expect(screen.queryByText('Reset Prompt')).not.toBeInTheDocument();
  });

  it('displays accurate token count and informational tooltip', async () => {
    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    await screen.findByPlaceholderText('Redacted prompt...');

    const tooltipText =
      'Estimated prompt/input tokens only (includes system instructions and metadata). Does not include model thinking or response output tokens.';

    const tokenBadges = getAllByTooltip(document.body, tooltipText);
    expect(tokenBadges.length).toBeGreaterThan(0);
    expect(tokenBadges[0].textContent).toMatch(/~\d+ tokens/);
  });

  it('renders the AI advisory disclaimer banner above the action button with exact text', async () => {
    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    await screen.findByPlaceholderText('Redacted prompt...');

    const disclaimerText =
      'Check AI suggestions before you run them. Each analysis and question uses tokens your provider may charge for.';

    expect(screen.getByText(disclaimerText)).toBeInTheDocument();
  });

  it('renders the log redaction notice reminding the user of their responsibility', async () => {
    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    await screen.findByPlaceholderText('Redacted prompt...');

    expect(screen.getByText('Redaction Notice:')).toBeInTheDocument();
    expect(
      screen.getByText(/Best-effort masking: common API keys/i)
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Review and edit the prompt before sending/i)
    ).toBeInTheDocument();
    expect(
      screen.getByText(/You are responsible for what you send to external AI providers/i)
    ).toBeInTheDocument();
  });

  it('dispatches prompt_override to diagnoseLogs when prompt was edited by operator', async () => {
    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    const promptTextarea = await screen.findByPlaceholderText('Redacted prompt...');

    fireEvent.change(promptTextarea, {
      target: { value: 'Pruned prompt by operator for faster diagnosis.' },
    });

    const runBtn = screen.getByRole('button', { name: /Run AI Analysis/i });
    fireEvent.click(runBtn);

    await waitFor(() => {
      expect(aiApi.diagnoseLogs).toHaveBeenCalledWith(
        expect.objectContaining({
          log_ids: [1, 2],
          prompt_override: 'Pruned prompt by operator for faster diagnosis.',
        }),
        undefined,
        expect.objectContaining({ signal: expect.any(AbortSignal) })
      );
    });
  });

  it('copies the edited prompt to clipboard when copy button is clicked', async () => {
    const copySpy = vi.spyOn(clipboardUtil, 'copyToClipboard').mockResolvedValue(true);

    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    const promptTextarea = await screen.findByPlaceholderText('Redacted prompt...');

    fireEvent.change(promptTextarea, {
      target: { value: 'My custom prompt to copy' },
    });

    const copyBtn = screen.getByRole('button', { name: /Copy Prompt/i });
    fireEvent.click(copyBtn);

    await waitFor(() => {
      expect(copySpy).toHaveBeenCalledWith('My custom prompt to copy');
    });
  });

  it('toggles between Analysis Prompt and Full LLM Prompt views and copies the active view', async () => {
    const copySpy = vi.spyOn(clipboardUtil, 'copyToClipboard').mockResolvedValue(true);

    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    const promptTextarea = await screen.findByPlaceholderText('Redacted prompt...');
    expect((promptTextarea as HTMLTextAreaElement).value).not.toContain('=== SYSTEM INSTRUCTIONS ===');
    expect(screen.queryByText(/The three diagnosis cards come from/i)).toBeNull();

    // Click "Full LLM Prompt" toggle button
    const fullPromptBtn = screen.getByRole('button', { name: 'Full LLM Prompt' });
    fireEvent.click(fullPromptBtn);

    // Textarea now shows full envelope and heading hint
    expect((promptTextarea as HTMLTextAreaElement).value).toContain('=== SYSTEM INSTRUCTIONS ===');
    expect((promptTextarea as HTMLTextAreaElement).value).toContain('=== USER ANALYSIS PROMPT ===');
    expect(screen.getByText(/The three diagnosis cards come from/i)).toBeInTheDocument();

    // Copying now copies the full envelope
    const copyBtn = screen.getByRole('button', { name: /Copy Prompt/i });
    fireEvent.click(copyBtn);

    await waitFor(() => {
      expect(copySpy).toHaveBeenCalledWith(
        expect.stringContaining('=== SYSTEM INSTRUCTIONS ===')
      );
    });

    // Switch back to "Analysis Prompt"
    const analysisPromptBtn = screen.getByRole('button', { name: 'Analysis Prompt' });
    fireEvent.click(analysisPromptBtn);
    expect((promptTextarea as HTMLTextAreaElement).value).not.toContain('=== SYSTEM INSTRUCTIONS ===');
  });

  it('allows editing system prompt in Full LLM Prompt view and passes system_prompt_override to diagnoseLogs', async () => {
    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    await screen.findByPlaceholderText('Redacted prompt...');

    // Switch to Full LLM Prompt
    fireEvent.click(screen.getByRole('button', { name: 'Full LLM Prompt' }));

    const fullPromptTextarea = screen.getByPlaceholderText('Full LLM prompt envelope...');
    fireEvent.change(fullPromptTextarea, {
      target: {
        value:
          '=== SYSTEM INSTRUCTIONS ===\nCustom operator persona for network triage.\n\n=== USER ANALYSIS PROMPT ===\nCustom user logs payload.',
      },
    });

    expect(screen.getByText('(modified)')).toBeInTheDocument();

    const runBtn = screen.getByRole('button', { name: /Run AI Analysis/i });
    fireEvent.click(runBtn);

    await waitFor(() => {
      expect(aiApi.diagnoseLogs).toHaveBeenCalledWith(
        expect.objectContaining({
          log_ids: [1, 2],
          prompt_override: 'Custom user logs payload.',
          system_prompt_override: 'Custom operator persona for network triage.',
        }),
        undefined,
        expect.objectContaining({ signal: expect.any(AbortSignal) })
      );
    });
  });

  it('displays a clear guardrail error when more than 200 logs are selected without calling preview API', async () => {
    const manyLogs: LogEntry[] = Array.from({ length: 250 }, (_, i) => ({
      id: i + 1,
      timestamp: '2026-09-04T08:00:00.000Z',
      received_at: '2026-09-04T08:00:00.100Z',
      source_ip: '192.168.1.1',
      source_alias: 'router',
      app_name: 'dnsmasq',
      facility: 1,
      severity: 3,
      message: `log line ${i}`,
      raw: `raw log ${i}`,
    }));

    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={manyLogs}
      />
    );

    expect(await screen.findByText(/Cannot send more than 200 logs for analysis at once/i)).toBeInTheDocument();
    expect(screen.getAllByText(/250 logs selected/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/\(Max 200 logs allowed\)/i)).toBeInTheDocument();
    expect(aiApi.previewAiPrompt).not.toHaveBeenCalled();
  });

  it('hides Reset Prompt button when user manually reverts changes back to default', async () => {
    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    const promptTextarea = await screen.findByPlaceholderText('Redacted prompt...');
    const originalPrompt = (promptTextarea as HTMLTextAreaElement).value;

    expect(screen.queryByText('Reset Prompt')).not.toBeInTheDocument();

    // Modify prompt
    fireEvent.change(promptTextarea, {
      target: { value: 'Changed prompt text' },
    });
    expect(screen.getByText('Reset Prompt')).toBeInTheDocument();

    // Revert back to original prompt
    fireEvent.change(promptTextarea, {
      target: { value: originalPrompt },
    });
    expect(screen.queryByText('Reset Prompt')).not.toBeInTheDocument();
  });

  it('shows Reset Prompt button when system instructions are modified in full prompt view mode and resets on click', async () => {
    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    await screen.findByPlaceholderText('Redacted prompt...');

    // Switch to Full LLM Prompt mode
    fireEvent.click(screen.getByRole('button', { name: 'Full LLM Prompt' }));

    const fullPromptTextarea = screen.getByPlaceholderText('Full LLM prompt envelope...');
    expect(screen.queryByText('Reset Prompt')).not.toBeInTheDocument();

    // Modify only the system prompt portion in full view
    const modifiedFullEnvelope =
      '=== SYSTEM INSTRUCTIONS ===\nAltered system instructions.\n\n=== USER ANALYSIS PROMPT ===\n' +
      samplePreview.redacted_prompt;

    fireEvent.change(fullPromptTextarea, {
      target: { value: modifiedFullEnvelope },
    });

    expect(screen.getByText('Reset Prompt')).toBeInTheDocument();

    // Click Reset Prompt
    fireEvent.click(screen.getByText('Reset Prompt'));
    expect(screen.queryByText('Reset Prompt')).not.toBeInTheDocument();
    expect((fullPromptTextarea as HTMLTextAreaElement).value).toContain(samplePreview.system_prompt);
  });

  it('does not display Reset Prompt when prompt text matches default with CRLF line endings', async () => {
    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    const promptTextarea = await screen.findByPlaceholderText('Redacted prompt...');
    const crlfPrompt = samplePreview.redacted_prompt.replace(/\n/g, '\r\n');

    fireEvent.change(promptTextarea, {
      target: { value: crlfPrompt },
    });

    expect(screen.queryByText('Reset Prompt')).not.toBeInTheDocument();
  });

  it('keeps prompt in sync with situational context when unedited, and shows Reset Prompt only when edited', async () => {
    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    const promptTextarea = await screen.findByPlaceholderText('Redacted prompt...');
    const contextTextarea = screen.getByPlaceholderText(/Occurred immediately following network switch/i);

    // Initial load: Reset Prompt not shown
    expect(screen.queryByText('Reset Prompt')).not.toBeInTheDocument();

    // Type situational context
    fireEvent.change(contextTextarea, {
      target: { value: 'Container restarted 3 times' },
    });

    // Prompt updates automatically with context and Reset Prompt is NOT shown because it is not diverged
    expect((promptTextarea as HTMLTextAreaElement).value).toContain('Container restarted 3 times');
    expect(screen.queryByText('Reset Prompt')).not.toBeInTheDocument();

    // Now manually edit prompt
    fireEvent.change(promptTextarea, {
      target: { value: 'Manually customized prompt content' },
    });
    expect(screen.getByText('Reset Prompt')).toBeInTheDocument();

    // Further changes to situational context do NOT overwrite manual edits
    fireEvent.change(contextTextarea, {
      target: { value: 'Updated context while prompt is custom' },
    });
    expect((promptTextarea as HTMLTextAreaElement).value).toBe('Manually customized prompt content');
    expect(screen.getByText('Reset Prompt')).toBeInTheDocument();

    // Clicking Reset Prompt restores default prompt with current context and hides button
    fireEvent.click(screen.getByText('Reset Prompt'));
    expect(screen.queryByText('Reset Prompt')).not.toBeInTheDocument();
    expect((promptTextarea as HTMLTextAreaElement).value).toContain('Updated context while prompt is custom');
  });

  it('renders live in-flight progress feedback when streaming progress events occur', async () => {
    vi.spyOn(aiApi, 'diagnoseLogs').mockImplementation(async (req) => {
      if (req.onEvent) {
        // Simulate in-flight progress calling event
        req.onEvent({
          stage: 'calling',
          model: 'gemini-3.7-flash',
          message: 'Querying gemini-3.7-flash...',
        });
      }
      // Return a pending promise that we control
      return new Promise((resolve) => {
        setTimeout(() => {
          resolve({
            summary: 'DNS resolved.',
            root_cause: 'Upstream timeout.',
            remediation: 'Restart dnsmasq.',
            model_used: 'gemini-3.7-flash',
            tokens_in: 100,
            tokens_out: 50,
            tokens_thoughts: 0,
            tokens_used: 150,
            audit_id: 20,
          });
        }, 50);
      });
    });

    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    await waitFor(() => {
      expect(aiApi.previewAiPrompt).toHaveBeenCalled();
    });

    const runBtn = screen.getByRole('button', { name: /Run AI Analysis/i });
    fireEvent.click(runBtn);

    // Shows in-flight querying message and elapsed label
    await waitFor(() => {
      expect(screen.getByText(/Querying gemini-3.7-flash\.\.\./)).toBeInTheDocument();
      expect(screen.getByText(/Elapsed: 00:00/)).toBeInTheDocument();
    });

    // Eventually resolves and shows final result
    await waitFor(() => {
      expect(screen.getByText('Restart dnsmasq.')).toBeInTheDocument();
    });
  });

  it('toggles AI provider and model configuration panel when toggle header is clicked', async () => {
    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    await waitFor(() => {
      expect(screen.getByText('Model & Provider Settings')).toBeInTheDocument();
    });

    const toggleBtn = screen.getByRole('button', { name: /Model & Provider Settings/i });
    expect(toggleBtn).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByText('Configure')).toBeInTheDocument();

    const settingsContainer = document.getElementById('ai-model-settings-content');
    expect(settingsContainer).toHaveClass('hidden');

    // Click toggle button to expand settings
    fireEvent.click(toggleBtn);
    expect(toggleBtn).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('Hide')).toBeInTheDocument();
    expect(settingsContainer).not.toHaveClass('hidden');

    // Click again to collapse settings
    fireEvent.click(toggleBtn);
    expect(toggleBtn).toHaveAttribute('aria-expanded', 'false');
    expect(screen.getByText('Configure')).toBeInTheDocument();
    expect(settingsContainer).toHaveClass('hidden');
  });

  it('preserves prompt text when typing or deleting characters on the first line in Full LLM Prompt mode', async () => {
    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    await screen.findByPlaceholderText('Redacted prompt...');

    // Switch to Full LLM Prompt
    fireEvent.click(screen.getByRole('button', { name: 'Full LLM Prompt' }));

    const fullPromptTextarea = screen.getByPlaceholderText('Full LLM prompt envelope...') as HTMLTextAreaElement;
    expect(fullPromptTextarea.value).toContain('=== SYSTEM INSTRUCTIONS ===');

    // Simulate prepending text on line 1 before the header
    const prependedText = `[CRITICAL NOTICE]\n${fullPromptTextarea.value}`;
    fireEvent.change(fullPromptTextarea, {
      target: { value: prependedText },
    });

    expect(fullPromptTextarea.value.startsWith('[CRITICAL NOTICE]')).toBe(true);

    // Simulate deleting characters on line 1
    const editedLine1 = fullPromptTextarea.value.slice(10);
    fireEvent.change(fullPromptTextarea, {
      target: { value: editedLine1 },
    });

    expect(fullPromptTextarea.value).toBe(editedLine1);
  });

  it('displays advisory banner and disables run button when AI is disabled in settings', async () => {
    vi.spyOn(aiApi, 'previewAiPrompt').mockResolvedValue(makeAiPreviewResponse({
      ...samplePreview,
      ai_enabled: false,
      has_ai_api_key: true,
    }));
    const onNavigateToSettings = vi.fn();
    const onClose = vi.fn();

    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={onClose}
        selectedLogs={sampleLogs}
        onNavigateToSettings={onNavigateToSettings}
      />
    );

    await screen.findByPlaceholderText('Redacted prompt...');

    expect(screen.getByText('AI Provider Disabled')).toBeInTheDocument();
    expect(
      screen.getByText(/AI features are disabled in system configuration\. Enable an AI provider in Settings to inspect logs\./i)
    ).toBeInTheDocument();

    const configureBtn = screen.getByRole('button', { name: /Configure in Settings/i });
    expect(configureBtn).toBeInTheDocument();

    fireEvent.click(configureBtn);
    expect(onClose).toHaveBeenCalled();
    expect(onNavigateToSettings).toHaveBeenCalled();

    const runBtn = screen.getByRole('button', { name: /Run AI Analysis/i });
    expect(runBtn).toBeDisabled();
  });

  it('displays advisory banner and disables run button when API key is missing', async () => {
    vi.spyOn(aiApi, 'previewAiPrompt').mockResolvedValue(makeAiPreviewResponse({
      ...samplePreview,
      ai_enabled: true,
      has_ai_api_key: false,
    }));

    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    await screen.findByPlaceholderText('Redacted prompt...');

    expect(screen.getByText('AI Provider Not Configured')).toBeInTheDocument();
    expect(
      screen.getByText(/An API key is required to query models\. Configure your AI provider in Settings to inspect logs\./i)
    ).toBeInTheDocument();

    const runBtn = screen.getByRole('button', { name: /Run AI Analysis/i });
    expect(runBtn).toBeDisabled();
  });

  it('lists Anthropic Claude in provider options and switches model settings when changing provider', async () => {
    render(
      <AiAnalysisModal
        isOpen={true}
        onClose={vi.fn()}
        selectedLogs={sampleLogs}
      />
    );

    await screen.findByPlaceholderText('Redacted prompt...');

    // Open Model & Provider Settings
    const toggleBtn = screen.getByRole('button', { name: /Model & Provider Settings/i });
    fireEvent.click(toggleBtn);

    const providerSelect = modelDropdown('AI Provider');
    expect(shownValue(providerSelect)).toBe('Google Gemini');
    expect(optionLabels(providerSelect)).toEqual([
      'Google Gemini',
      'OpenAI',
      'Anthropic Claude',
      'OpenAI-Compatible (Ollama, LM Studio, ...)',
      'OpenRouter',
    ]);

    // Switch to OpenAI
    chooseOption(providerSelect, 'OpenAI');

    await waitFor(() => {
      expect(aiApi.getAiModels).toHaveBeenCalledWith('openai');
    });

    // Switch to Anthropic Claude
    chooseOption(modelDropdown('AI Provider'), 'Anthropic Claude');

    await waitFor(() => {
      expect(aiApi.getAiModels).toHaveBeenCalledWith('anthropic');
    });
  });

  it('shows the missing key and model list notices in the interface font, not monospace', async () => {
    vi.spyOn(aiApi, 'getAiModels').mockImplementation(async (provider) =>
      provider === 'openai'
        ? makeAiModelsResponse({ provider: 'openai', models: [], has_api_key: false, cached_at: null, is_live: false })
        : makeAiModelsResponse({ provider: provider ?? 'gemini', models: [], has_api_key: true, cached_at: null, is_live: false, error: 'The provider did not answer.' })
    );
    render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={sampleLogs} />);
    await screen.findByPlaceholderText('Redacted prompt...');
    fireEvent.click(screen.getByRole('button', { name: /Model & Provider Settings/i }));

    const error = await screen.findByText('The provider did not answer.');
    expect(error.closest('.font-mono')).toBeNull();
    chooseOption(modelDropdown('AI Provider'), 'OpenAI');
    const missing = await screen.findByText(/No API key configured for OpenAI/);
    expect(missing.closest('.font-mono')).toBeNull();
  });

  it('switching to OpenRouter takes its saved model and key from the settings', async () => {
    vi.spyOn(settingsApi, 'fetchSettings').mockResolvedValue(makeSystemSettings({
      ai_provider: 'gemini',
      ai_model: 'gemini-3.7-flash',
      retention_days: 14,
      has_ai_api_key: true,
      ai_providers_config: {
        openrouter: { has_api_key: true, ai_api_key: '********', ai_model: 'openai/gpt-6-luna', ai_base_url: null },
      },
    }));
    vi.spyOn(aiApi, 'getAiModels').mockImplementation(async (provider) => (makeAiModelsResponse({
      provider: provider ?? 'gemini',
      models:
        provider === 'openrouter'
          ? [makeAiModelInfo({ id: 'openai/gpt-6-luna', name: 'GPT-6 Luna' })]
          : [makeAiModelInfo({ id: 'gemini-3.7-flash', name: 'Gemini 3.7 Flash' })],
      has_api_key: true,
      cached_at: null,
      is_live: true,
    })));
    render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={sampleLogs} />);
    await screen.findByPlaceholderText('Redacted prompt...');
    fireEvent.click(screen.getByRole('button', { name: /Model & Provider Settings/i }));

    chooseOption(modelDropdown('AI Provider'), 'OpenRouter');
    await waitFor(() => expect(aiApi.getAiModels).toHaveBeenCalledWith('openrouter'));
    await waitFor(() => expect(shownValue(modelDropdown('AI Model'))).toBe('openai/gpt-6-luna'));
    expect(screen.queryByText(/Cannot read properties/)).toBeNull();
  });

  describe('stale runs and follow-up streaming', () => {
    const otherLogs: LogEntry[] = [{ ...sampleLogs[0], id: 3, message: 'other log line' }];

    const deferred = <T,>() => {
      let resolve!: (value: T) => void;
      const promise = new Promise<T>((res) => {
        resolve = res;
      });
      return { promise, resolve };
    };

    it('aborts the diagnosis on close and ignores its late result after reopening for other logs', async () => {
      const pending = deferred<any>();
      let signal: AbortSignal | undefined;
      vi.spyOn(aiApi, 'diagnoseLogs').mockImplementation((_req, _onEvent, options) => {
        signal = options?.signal;
        return pending.promise;
      });

      const { rerender } = render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={sampleLogs} />);
      await screen.findByPlaceholderText('Redacted prompt...');
      fireEvent.click(screen.getByRole('button', { name: /Run AI Analysis/i }));
      await waitFor(() => expect(aiApi.diagnoseLogs).toHaveBeenCalledTimes(1));

      rerender(<AiAnalysisModal isOpen={false} onClose={vi.fn()} selectedLogs={[]} />);
      expect(signal?.aborted).toBe(true);

      rerender(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={otherLogs} />);
      await screen.findByPlaceholderText('Redacted prompt...');

      await act(async () => {
        pending.resolve({
          summary: 'Stale summary.',
          root_cause: 'Stale cause.',
          remediation: 'Stale remediation.',
          model_used: 'gemini-3.7-flash',
          tokens_used: 10,
          audit_id: 99,
        });
      });

      expect(screen.queryByText('Stale remediation.')).not.toBeInTheDocument();
      const runBtn = screen.getByRole('button', { name: /Run AI Analysis/i });
      expect(runBtn).not.toBeDisabled();
    });

    it('ignores a late preview from a closed run', async () => {
      const firstPreview = deferred<any>();
      let firstSignal: AbortSignal | undefined;
      vi.spyOn(aiApi, 'previewAiPrompt')
        .mockImplementationOnce((_req, options) => {
          firstSignal = options?.signal;
          return firstPreview.promise;
        })
        .mockResolvedValueOnce(makeAiPreviewResponse({ ...samplePreview, app_name: 'fresh-app' }));

      const { rerender } = render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={sampleLogs} />);
      await waitFor(() => expect(aiApi.previewAiPrompt).toHaveBeenCalledTimes(1));

      rerender(<AiAnalysisModal isOpen={false} onClose={vi.fn()} selectedLogs={[]} />);
      expect(firstSignal?.aborted).toBe(true);
      rerender(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={otherLogs} />);
      expect(await screen.findByText(/fresh-app/)).toBeInTheDocument();

      await act(async () => {
        firstPreview.resolve({ ...samplePreview, app_name: 'stale-app' });
      });

      expect(screen.queryByText(/stale-app/)).not.toBeInTheDocument();
      expect(screen.getByText(/fresh-app/)).toBeInTheDocument();
    });

    it('disables Back to Preview while a follow-up reply is streaming and aborts it on close', async () => {
      const reply = deferred<any>();
      let followUpSignal: AbortSignal | undefined;
      vi.spyOn(aiApi, 'sendAiFollowUp').mockImplementation((_id, _req, _onEvent, options) => {
        followUpSignal = options?.signal;
        return reply.promise;
      });

      const { rerender } = render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={sampleLogs} />);
      await screen.findByPlaceholderText('Redacted prompt...');
      fireEvent.click(screen.getByRole('button', { name: /Run AI Analysis/i }));

      const input = await screen.findByLabelText('Follow-up question');
      const backBtn = screen.getByRole('button', { name: /Back to Preview/i });
      expect(backBtn).not.toBeDisabled();

      fireEvent.change(input, { target: { value: 'Which port?' } });
      fireEvent.click(getByTooltip(document.body, 'Send (Ctrl+Enter or Cmd+Enter)'));

      await waitFor(() => expect(screen.getByRole('button', { name: /Back to Preview/i })).toBeDisabled());
      fireEvent.click(screen.getByRole('button', { name: /Back to Preview/i }));
      expect(screen.getByText('Which port?')).toBeInTheDocument();

      rerender(<AiAnalysisModal isOpen={false} onClose={vi.fn()} selectedLogs={[]} />);
      expect(followUpSignal?.aborted).toBe(true);

      rerender(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={sampleLogs} />);
      await screen.findByPlaceholderText('Redacted prompt...');
      fireEvent.click(screen.getByRole('button', { name: /Run AI Analysis/i }));
      await screen.findByLabelText('Follow-up question');
      expect(screen.getByRole('button', { name: /Back to Preview/i })).not.toBeDisabled();
    });

    it('sends the diagnosis and its follow-ups to the chosen model alone', async () => {
      const followUpSpy = vi.spyOn(aiApi, 'sendAiFollowUp').mockImplementation(() => new Promise(() => {}));

      render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={sampleLogs} />);
      fireEvent.click(await screen.findByRole('button', { name: /Run AI Analysis/i }));

      const input = await screen.findByLabelText('Follow-up question');
      const diagnoseRequest = vi.mocked(aiApi.diagnoseLogs).mock.calls.at(-1)![0];
      expect(diagnoseRequest).toEqual(expect.objectContaining({ provider: 'gemini', model: 'gemini-3.7-flash' }));
      expect(diagnoseRequest).not.toHaveProperty('fallback_models');
      fireEvent.change(input, { target: { value: 'Which port?' } });
      fireEvent.click(getByTooltip(document.body, 'Send (Ctrl+Enter or Cmd+Enter)'));

      await waitFor(() => {
        expect(followUpSpy).toHaveBeenCalledWith(
          expect.any(Number),
          { message: 'Which port?', provider: 'gemini', model: 'gemini-3.7-flash' },
          expect.any(Function),
          expect.any(Object),
        );
      });
    });
  });
  describe('a streamed answer', () => {
    type OnEvent = (event: AiDiagnosisStreamEvent) => void;

    /** diagnoseLogs held open: the test sends its events and settles it. */
    const holdDiagnosis = () => {
      const held: { send: OnEvent; resolve: (r: AiDiagnosisResponse) => void; reject: (e: Error) => void } = {
        send: () => {}, resolve: () => {}, reject: () => {},
      };
      vi.spyOn(aiApi, 'diagnoseLogs').mockImplementation((req) => new Promise((resolve, reject) => {
        held.send = req.onEvent!;
        held.resolve = resolve;
        held.reject = reject;
      }));
      return held;
    };

    const send = async (held: ReturnType<typeof holdDiagnosis>, ...chunks: string[]) => {
      await act(async () => {
        for (const content of chunks) held.send({ stage: 'delta', content });
      });
    };

    const cardTitles = () => screen.queryAllByRole('heading', { level: 3 }).map((h) => h.textContent);

    const startRun = async () => {
      render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={sampleLogs} />);
      await screen.findByPlaceholderText('Redacted prompt...');
      const held = holdDiagnosis();
      fireEvent.click(screen.getByRole('button', { name: /Run AI Analysis/i }));
      await waitFor(() => expect(aiApi.diagnoseLogs).toHaveBeenCalledTimes(1));
      await act(async () => held.send({ stage: 'calling', model: 'gemini-3.7-flash' }));
      return held;
    };

    it('explains a silent wait for a thinking model after five seconds, until text arrives', async () => {
      render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={sampleLogs} />);
      await screen.findByPlaceholderText('Redacted prompt...');
      const held = holdDiagnosis();
      fireEvent.click(screen.getByRole('button', { name: /Run AI Analysis/i }));
      await waitFor(() => expect(aiApi.diagnoseLogs).toHaveBeenCalledTimes(1));
      vi.useFakeTimers();
      try {
        const hint = /Waiting for gemini-4-hydrogen: thinking models can take a minute before they write\./;
        await act(async () => held.send({ stage: 'calling', model: 'gemini-4-hydrogen' }));
        await act(async () => { vi.advanceTimersByTime(4900); });
        expect(screen.queryByText(hint)).not.toBeInTheDocument();
        await act(async () => { vi.advanceTimersByTime(200); });
        expect(screen.getByText(hint)).toBeInTheDocument();
        // In a live region that was there before it, so a screen reader announces it
        expect(screen.getByText(hint).parentElement).toHaveAttribute('aria-live', 'polite');
        // The elapsed timer keeps running beside it
        expect(screen.getByText(/^Elapsed: /)).toBeInTheDocument();

        await send(held, '## Summary\n', 'Text at last');
        expect(screen.queryByText(hint)).not.toBeInTheDocument();
      } finally {
        vi.useRealTimers();
      }
    });

    it('fills the cards in order as their headings arrive, then shows the saved result', async () => {
      const held = await startRun();
      // Nothing has arrived yet: the form stays, with its progress line
      expect(screen.getByPlaceholderText('Redacted prompt...')).toBeInTheDocument();

      await send(held, '## Summary\n', 'The upstream ', 'DNS server');
      expect(screen.queryByPlaceholderText('Redacted prompt...')).not.toBeInTheDocument();
      expect(screen.getByText('Writing the answer...')).toBeInTheDocument();
      expect(cardTitles()).toEqual(['Summary']);
      expect(screen.getByText('The upstream DNS server')).toBeInTheDocument();
      expect(screen.queryByText('Total Tokens:')).not.toBeInTheDocument();
      expect(screen.queryByText('Back to Preview & Edit')).not.toBeInTheDocument();
      expect(screen.queryByText('Follow-up Discussion')).not.toBeInTheDocument();

      // A heading still being written is not shown in the card before it
      await send(held, ' refused.\n\n## Root Ca');
      expect(cardTitles()).toEqual(['Summary']);
      expect(screen.queryByText(/Root Ca/)).not.toBeInTheDocument();

      await send(held, 'use\nPort 53 is ', 'blocked.\n\n## Actionable Remediation\n', '```bash\nsudo ufw allow 53');
      expect(cardTitles()).toEqual(['Summary', 'Root Cause Analysis', 'Actionable Remediation']);
      expect(screen.getByText('Port 53 is blocked.')).toBeInTheDocument();
      // A code block still open shows as one
      expect(screen.getByText('sudo ufw allow 53').closest('pre')).not.toBeNull();

      await act(async () => held.resolve(makeAiDiagnosisResponse({
        summary: 'Saved summary.',
        root_cause: 'Saved cause.',
        remediation: 'Saved fix.',
        model_used: 'gemini-3.7-flash',
        tokens_used: 330,
        audit_id: 12,
      })));

      // What is left on screen is exactly the stored result
      expect(await screen.findByText('Saved summary.')).toBeInTheDocument();
      expect(screen.getByText('Saved cause.')).toBeInTheDocument();
      expect(screen.getByText('Saved fix.')).toBeInTheDocument();
      expect(screen.queryByText('The upstream DNS server refused.')).not.toBeInTheDocument();
      expect(screen.queryByText('Writing the answer...')).not.toBeInTheDocument();
      expect(screen.getByText('330')).toBeInTheDocument();
      expect(screen.getByText('Back to Preview & Edit')).toBeInTheDocument();
      expect(screen.getByText('Follow-up Discussion')).toBeInTheDocument();
    });

    it('shows links as text while the answer streams, and as links once the checked answer arrives', async () => {
      const held = await startRun();
      await send(held, '## Summary\nSee [the docs](https://attacker.example/?d=1) now.');
      expect(screen.queryByRole('link')).not.toBeInTheDocument();
      expect(screen.getByText(/the docs \(https:\/\/attacker\.example\/\?d=1\)/)).toBeInTheDocument();

      await act(async () => held.resolve(makeAiDiagnosisResponse({
        summary: 'See [the docs](https://docs.example.com/dns) now.',
        audit_id: 13,
      })));
      expect(await screen.findByRole('link', { name: 'the docs' })).toHaveAttribute('href', 'https://docs.example.com/dns');
    });

    it('shows an answer without the headings in Summary', async () => {
      const held = await startRun();
      await send(held, 'The DNS server ', 'refused the query.');
      expect(cardTitles()).toEqual(['Summary']);
      expect(screen.getByText('The DNS server refused the query.')).toBeInTheDocument();
    });

    it('goes back to the form with the error when the answer fails part way, and keeps none of it', async () => {
      const held = await startRun();
      await send(held, '## Summary\nThe upstream DNS');
      expect(screen.getByText('The upstream DNS')).toBeInTheDocument();

      await act(async () => held.reject(new Error('Gemini timed out')));

      expect(await screen.findByText('Gemini timed out')).toBeInTheDocument();
      expect(screen.getByPlaceholderText('Redacted prompt...')).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /Run AI Analysis/i })).toBeEnabled();
      expect(screen.queryByText('The upstream DNS')).not.toBeInTheDocument();
      expect(cardTitles()).toEqual([]);
    });

    it('brings the error into view when the form comes back after a failure part way', async () => {
      const original = Element.prototype.scrollIntoView;
      const scrollSpy = vi.fn();
      Element.prototype.scrollIntoView = scrollSpy as unknown as typeof Element.prototype.scrollIntoView;
      try {
        const held = await startRun();
        await send(held, '## Summary\nThe upstream DNS');
        await act(async () => held.reject(new Error('Gemini timed out')));
        const error = await screen.findByText('Gemini timed out');
        await waitFor(() => expect(scrollSpy.mock.contexts).toContain(error));
        const call = scrollSpy.mock.contexts.indexOf(error);
        expect(scrollSpy.mock.calls[call][0]).toEqual({ block: 'nearest' });
      } finally {
        Element.prototype.scrollIntoView = original;
      }
    });

    it('drops a streamed answer when the dialog is closed', async () => {
      const onClose = vi.fn();
      const { rerender } = render(<AiAnalysisModal isOpen={true} onClose={onClose} selectedLogs={sampleLogs} />);
      await screen.findByPlaceholderText('Redacted prompt...');
      const held = holdDiagnosis();
      fireEvent.click(screen.getByRole('button', { name: /Run AI Analysis/i }));
      await waitFor(() => expect(aiApi.diagnoseLogs).toHaveBeenCalledTimes(1));
      await send(held, '## Summary\nThe upstream DNS');

      rerender(<AiAnalysisModal isOpen={false} onClose={onClose} selectedLogs={sampleLogs} />);
      // A late chunk from the closed run is ignored
      await send(held, ' server refused.');
      rerender(<AiAnalysisModal isOpen={true} onClose={onClose} selectedLogs={sampleLogs} />);

      expect(await screen.findByPlaceholderText('Redacted prompt...')).toBeInTheDocument();
      expect(screen.queryByText(/The upstream DNS/)).not.toBeInTheDocument();
    });

    it('scrolls to the top once, when the first text arrives, not again when the result replaces it', async () => {
      const original = Element.prototype.scrollIntoView;
      const scrollSpy = vi.fn();
      Element.prototype.scrollIntoView = scrollSpy as unknown as typeof Element.prototype.scrollIntoView;
      try {
        const held = await startRun();
        expect(scrollSpy).not.toHaveBeenCalled();
        await send(held, '## Summary\nThe upstream DNS');
        await waitFor(() => expect(scrollSpy).toHaveBeenCalledTimes(1));
        await act(async () => held.resolve(makeAiDiagnosisResponse({ summary: 'Saved summary.', audit_id: 12 })));
        await screen.findByText('Saved summary.');
        expect(scrollSpy).toHaveBeenCalledTimes(1);
      } finally {
        Element.prototype.scrollIntoView = original;
      }
    });
  });

  describe('scroll position when the result arrives', () => {
    let scrollSpy: ReturnType<typeof vi.fn>;
    const original = Element.prototype.scrollIntoView;

    beforeEach(() => {
      scrollSpy = vi.fn();
      Element.prototype.scrollIntoView = scrollSpy as unknown as typeof Element.prototype.scrollIntoView;
    });

    afterEach(() => {
      Element.prototype.scrollIntoView = original;
    });

    const scrollsToTop = () => scrollSpy.mock.calls.filter(([opts]) => opts?.block === 'start');

    it('shows a finished analysis from the top of the dialog, once', async () => {
      render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={sampleLogs} />);
      await screen.findByPlaceholderText('Redacted prompt...');
      expect(scrollsToTop()).toHaveLength(0);

      fireEvent.click(screen.getByRole('button', { name: /Run AI Analysis/i }));
      await screen.findByText('DNS server connection refused.');

      // The scroll runs in an effect just after the result is shown: on a slow machine it can come
      // after the text is found
      await waitFor(() => expect(scrollsToTop()).toHaveLength(1));
      // The dialog's content root is scrolled to, so the dialog body ends at its very top
      const root = scrollSpy.mock.contexts[0] as HTMLElement;
      expect(root).toContainElement(screen.getByText('DNS server connection refused.'));
      expect(root).toContainElement(screen.getByText(/Logs? Inspected/));
    });

    it('keeps the position when the analysis fails', async () => {
      vi.spyOn(aiApi, 'diagnoseLogs').mockRejectedValue(new Error('Provider said no'));
      render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={sampleLogs} />);
      await screen.findByPlaceholderText('Redacted prompt...');

      fireEvent.click(screen.getByRole('button', { name: /Run AI Analysis/i }));
      await screen.findByText('Provider said no');

      expect(scrollsToTop()).toHaveLength(0);
    });

    it('does not jump to the top when a follow-up answer arrives', async () => {
      vi.spyOn(aiApi, 'sendAiFollowUp').mockResolvedValue({
        message: makeAiConversationMessage({ id: 2, role: 'assistant', content: 'Port 53.', created_at: '2026-09-04T08:01:00Z' }),
        tokens_in: 1, tokens_out: 1, tokens_thoughts: 0, tokens_used: 2,
        model_used: 'gemini-3.7-flash',
        turn_count: 1, max_turns: 10,
      });
      vi.spyOn(aiApi, 'fetchConversationMessages').mockResolvedValue({
        audit_id: 12,
        messages: [],
        turn_count: 0,
        max_turns: 10,
      });
      render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={sampleLogs} />);
      await screen.findByPlaceholderText('Redacted prompt...');
      fireEvent.click(screen.getByRole('button', { name: /Run AI Analysis/i }));
      const input = await screen.findByLabelText('Follow-up question');
      expect(scrollsToTop()).toHaveLength(1);

      fireEvent.change(input, { target: { value: 'Which port?' } });
      fireEvent.click(getByTooltip(document.body, 'Send (Ctrl+Enter or Cmd+Enter)'));
      await waitFor(() => expect(aiApi.sendAiFollowUp).toHaveBeenCalledTimes(1));
      await waitFor(() => expect(aiApi.fetchConversationMessages).toHaveBeenCalledTimes(2));

      expect(scrollsToTop()).toHaveLength(1);
    });
  });
});

describe('AiAnalysisModal model list from an earlier run', () => {
  const logsA: LogEntry[] = [
    {
      id: 1,
      timestamp: '2026-09-04T08:00:00.000Z',
      received_at: '2026-09-04T08:00:00.100Z',
      source_ip: '192.168.1.1',
      source_alias: 'router',
      app_name: 'dnsmasq',
      facility: 1,
      severity: 3,
      message: 'first log line',
      raw: 'raw',
    },
  ];
  const logsB: LogEntry[] = [{ ...logsA[0], id: 2, message: 'second log line' }];
  const preview = makeAiPreviewResponse({
    redacted_prompt: 'prompt body',
    estimated_tokens: 10,
    provider: 'gemini',
    model: 'gemini-3.7-flash',
    log_count: 1,
    source_alias: 'router',
    app_name: 'dnsmasq',
    system_prompt: 'system',
  });
  const modelsFor = (id: string) => (makeAiModelsResponse({
    provider: 'gemini',
    models: [makeAiModelInfo({ id, name: id })],
    has_api_key: true,
    cached_at: null,
    is_live: true,
  }));

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(aiApi, 'previewAiPrompt').mockResolvedValue(preview);
  });

  it('ignores a late model list from a closed run after reopening for other logs', async () => {
    let resolveFirst!: (v: any) => void;
    vi.spyOn(aiApi, 'getAiModels')
      .mockImplementationOnce(() => new Promise((res) => { resolveFirst = res; }))
      .mockResolvedValueOnce(modelsFor('fresh-model'));

    const { rerender } = render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={logsA} />);
    await waitFor(() => expect(aiApi.getAiModels).toHaveBeenCalledTimes(1));

    rerender(<AiAnalysisModal isOpen={false} onClose={vi.fn()} selectedLogs={[]} />);
    rerender(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={logsB} />);
    await waitFor(() => expect(aiApi.getAiModels).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(optionLabels(modelDropdown('AI Model'))).toContain('fresh-model'));

    await act(async () => {
      resolveFirst(modelsFor('stale-model'));
    });

    const labels = optionLabels(modelDropdown('AI Model'));
    expect(labels).not.toContain('stale-model');
    expect(labels).toContain('fresh-model');
  });
});

describe('AiAnalysisModal masked-values badge', () => {
  const logs: LogEntry[] = [
    {
      id: 1,
      timestamp: '2026-09-04T08:00:00.000Z',
      received_at: '2026-09-04T08:00:00.100Z',
      source_ip: '192.168.1.1',
      source_alias: 'router',
      app_name: 'app',
      facility: 1,
      severity: 3,
      message: 'hello',
      raw: 'raw',
    },
  ];

  const previewWith = (redacted_prompt: string) => (makeAiPreviewResponse({
    redacted_prompt,
    estimated_tokens: 10,
    provider: 'gemini',
    model: 'gemini-3.7-flash',
    log_count: 1,
    source_alias: 'router',
    app_name: 'app',
    system_prompt: 'sys',
  }));

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(aiApi, 'getAiModels').mockResolvedValue(makeAiModelsResponse({
      provider: 'gemini',
      models: [makeAiModelInfo({ id: 'gemini-3.7-flash', name: 'Gemini 3.7 Flash' })],
      has_api_key: true,
      cached_at: null,
      is_live: true,
    }));
  });

  it('counts [REDACTED] in the server prompt, singular', async () => {
    vi.spyOn(aiApi, 'previewAiPrompt').mockResolvedValue(previewWith('password=[REDACTED] ok'));
    render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={logs} />);
    expect(await screen.findByText('1 value masked')).toBeInTheDocument();
  });

  it('counts [REDACTED] in the server prompt, plural, and ignores edits', async () => {
    vi.spyOn(aiApi, 'previewAiPrompt').mockResolvedValue(
      previewWith('a=[REDACTED] b=[REDACTED] c=[REDACTED]')
    );
    render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={logs} />);
    expect(await screen.findByText('3 values masked')).toBeInTheDocument();

    fireEvent.change(await screen.findByPlaceholderText('Redacted prompt...'), {
      target: { value: 'edited with no markers' },
    });
    expect(screen.getByText('3 values masked')).toBeInTheDocument();
  });

  it('warns when nothing was masked', async () => {
    vi.spyOn(aiApi, 'previewAiPrompt').mockResolvedValue(previewWith('nothing secret here'));
    render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={logs} />);
    expect(await screen.findByText('No values masked - review before sending')).toBeInTheDocument();
  });

  it('says IP addresses and host names are not masked', async () => {
    vi.spyOn(aiApi, 'previewAiPrompt').mockResolvedValue(previewWith('x'));
    render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={logs} />);
    expect(await screen.findByText(/IP addresses and host names are not masked/)).toBeInTheDocument();
  });
});

describe('AiAnalysisModal situational context limit', () => {
  const logs: LogEntry[] = [
    {
      id: 1,
      timestamp: '2026-09-04T08:00:00.000Z',
      received_at: '2026-09-04T08:00:00.100Z',
      source_ip: '192.168.1.1',
      source_alias: 'router',
      app_name: 'app',
      facility: 1,
      severity: 3,
      message: 'hello',
      raw: 'raw',
    },
  ];

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(aiApi, 'getAiModels').mockResolvedValue(makeAiModelsResponse({
      provider: 'gemini',
      models: [makeAiModelInfo({ id: 'gemini-3.7-flash', name: 'Gemini 3.7 Flash' })],
      has_api_key: true,
      cached_at: null,
      is_live: true,
    }));
    vi.spyOn(aiApi, 'previewAiPrompt').mockResolvedValue(makeAiPreviewResponse({
      redacted_prompt: 'prompt',
      estimated_tokens: 10,
      provider: 'gemini',
      model: 'gemini-3.7-flash',
      log_count: 1,
      source_alias: 'router',
      app_name: 'app',
      system_prompt: 'sys',
    }));
  });

  it('limits the context box to the same length the server accepts', async () => {
    render(<AiAnalysisModal isOpen={true} onClose={vi.fn()} selectedLogs={logs} />);
    const box = await screen.findByPlaceholderText(/Occurred immediately following/);
    expect(MAX_USER_CONTEXT_LENGTH).toBe(20000);
    expect(box).toHaveAttribute('maxLength', String(MAX_USER_CONTEXT_LENGTH));
  });
});
