import React, { useEffect, useId, useState, useRef } from 'react';
import {
  Sparkles,
  Shield,
  RefreshCw,
  AlertCircle,
  Info,
  RotateCcw,
  Clock,
  ChevronDown,
  ChevronUp,
  SlidersHorizontal,
  ExternalLink,
  MessageSquare,
} from 'lucide-react';
import { LogEntry, AiPreviewResponse, AiDiagnosisResponse, AiModelInfo } from '../../types.ts';
import { previewAiPrompt, diagnoseLogs, getAiModels, isAbortError } from '../../api/ai.ts';
import { fetchSettings, getCachedServerTimezone, getCachedServerTzOffset } from '../../api/settings.ts';
import { DEFAULT_AI_MODEL, DEFAULT_PROVIDER_MODELS, aiModelOption } from '../../utils/aiPrompt.ts';
import { AI_PROVIDERS, DEFAULT_AI_PROVIDER, aiProviderOptions, getAiProvider, providerNeedsApiKey } from '../../utils/aiProviders.ts';
import { Modal } from '../common/Modal.tsx';
import { SelectDropdown, SelectOption } from '../common/SelectDropdown.tsx';
import { MarkdownRenderer } from '../common/MarkdownRenderer.tsx';
import { AiFollowUpThread } from './AiFollowUpThread.tsx';
import { AI_USER_CONTEXT_MAX_LENGTH } from '../../utils/fieldLimits.ts';
import { CopyButton } from '../common/CopyButton.tsx';
import { usePromptPreview } from './usePromptPreview.ts';
import { TokenUsage } from './TokenUsage.tsx';
import { buttonClass } from '../common/Button.tsx';
import { splitStreamedDiagnosis } from '../../utils/aiDiagnosis.ts';
import { LABEL_CLASS, controlClass } from '../common/Field.tsx';

// Same limit as AI_USER_CONTEXT_MAX_CHARS in backend/app/models.py
export const MAX_USER_CONTEXT_LENGTH = AI_USER_CONTEXT_MAX_LENGTH;

const PROVIDER_OPTIONS: SelectOption[] = aiProviderOptions(2);

interface ProviderLocalState {
  hasKey: boolean;
  model: string;
}

// One entry per provider in the registry; a provider that needs no key counts as having one
const defaultProviderConfigs = (): Record<string, ProviderLocalState> =>
  Object.fromEntries(AI_PROVIDERS.map((p) => [p.id, { hasKey: !p.needsApiKey, model: p.defaultModel }]));

interface AiAnalysisModalProps {
  isOpen: boolean;
  onClose: () => void;
  selectedLogs: LogEntry[];
  onNavigateToSettings?: () => void;
}

export const AiAnalysisModal: React.FC<AiAnalysisModalProps> = ({
  isOpen,
  onClose,
  selectedLogs,
  onNavigateToSettings,
}) => {
  const fieldId = useId();
  const prompt = usePromptPreview();
  const {
    preview,
    isLoadingPreview,
    setIsLoadingPreview,
    previewError,
    setPreviewError,
    promptText,
    systemPrompt,
    fullPromptText,
    promptViewMode,
    userContext,
    maskedValueCount,
    isModified,
    estimatedTokens,
    handleUserContextChange,
    handlePromptChange,
    handleResetPrompt,
    promptToCopy,
  } = prompt;
  const [provider, setProvider] = useState<string>(DEFAULT_AI_PROVIDER);
  const [model, setModel] = useState<string>(DEFAULT_AI_MODEL);

  const [providerConfigs, setProviderConfigs] = useState<Record<string, ProviderLocalState>>(defaultProviderConfigs);

  // Model discovery states
  const [availableModels, setAvailableModels] = useState<AiModelInfo[]>([]);
  const [isLoadingModels, setIsLoadingModels] = useState<boolean>(false);
  const [hasApiKeyForProvider, setHasApiKeyForProvider] = useState<boolean>(true);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const [isCustomModel, setIsCustomModel] = useState<boolean>(false);
  const [isAiSettingsOpen, setIsAiSettingsOpen] = useState<boolean>(false);

  const [isDiagnosing, setIsDiagnosing] = useState<boolean>(false);
  const [elapsedSeconds, setElapsedSeconds] = useState<number>(0);
  const [streamProgress, setStreamProgress] = useState<{
    stage: 'init' | 'calling' | 'complete' | 'error';
    currentModel?: string;
    message?: string;
  }>({
    stage: 'init',
  });
  const [analysisResult, setAnalysisResult] = useState<AiDiagnosisResponse | null>(null);
  // The answer's text as it streams in, until the finished result replaces it
  const [streamText, setStreamText] = useState<string>('');
  const [analysisError, setAnalysisError] = useState<string | null>(null);
  const [isFollowUpSending, setIsFollowUpSending] = useState<boolean>(false);

  const promptTextareaRef = useRef<HTMLTextAreaElement | null>(null);
  const contentRef = useRef<HTMLDivElement | null>(null);
  const analysisErrorRef = useRef<HTMLDivElement | null>(null);

  // Each preview and diagnosis run gets an id and an AbortController, so a run that finishes
  // after the modal was closed (or reopened for other logs) is cancelled and its result ignored.
  const previewRunRef = useRef<number>(0);
  const previewAbortRef = useRef<AbortController | null>(null);
  const diagnoseRunRef = useRef<number>(0);
  const diagnoseAbortRef = useRef<AbortController | null>(null);
  const modelsRunRef = useRef<number>(0);

  const cancelInFlightRuns = () => {
    previewRunRef.current += 1;
    diagnoseRunRef.current += 1;
    modelsRunRef.current += 1;
    previewAbortRef.current?.abort();
    diagnoseAbortRef.current?.abort();
    previewAbortRef.current = null;
    diagnoseAbortRef.current = null;
  };

  useEffect(() => cancelInFlightRuns, []);

  const isStreamingAnswer = !analysisResult && streamText !== '';
  const showResult = analysisResult !== null || isStreamingAnswer;

  // The result replaces the form in the same scrolling dialog body, which keeps its scroll position,
  // so on a phone the user would land part way down the result. Show it from the top instead, once,
  // when the first text arrives (the finished result then replaces it without moving the view).
  useEffect(() => {
    if (showResult) contentRef.current?.scrollIntoView?.({ block: 'start' });
  }, [showResult]);

  // An error is shown next to the Run button. Usually that is where the user is, and 'nearest' does not
  // move the view; after an answer failed part way, the form comes back scrolled to the top, so bring
  // the error into view.
  useEffect(() => {
    if (analysisError) analysisErrorRef.current?.scrollIntoView?.({ block: 'nearest' });
  }, [analysisError]);

  const handleGoToSettings = () => {
    onClose();
    if (onNavigateToSettings) {
      onNavigateToSettings();
    } else {
      window.history.pushState(null, '', '/settings');
      window.dispatchEvent(new PopStateEvent('popstate'));
    }
  };

  const isAiDisabled = preview?.ai_enabled === false;
  const isAiMissingKey = !hasApiKeyForProvider && providerNeedsApiKey(provider);
  const isAiUnavailable = Boolean(isAiDisabled || isAiMissingKey);

  useEffect(() => {
    cancelInFlightRuns();
    setIsDiagnosing(false);
    if (isOpen && selectedLogs.length > 0) {
      loadPreview();
    } else {
      prompt.reset();
      setIsFollowUpSending(false);
      setAnalysisResult(null);
      setStreamText('');
      setAnalysisError(null);
      setStreamProgress({ stage: 'init' });
      setElapsedSeconds(0);
      setIsAiSettingsOpen(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- runs when the dialog opens or the selection changes; loadPreview is a new function each render
  }, [isOpen, selectedLogs]);

  // Timer effect to track elapsed seconds while diagnosing
  useEffect(() => {
    let interval: ReturnType<typeof setInterval> | null = null;
    if (isDiagnosing) {
      setElapsedSeconds(0);
      interval = setInterval(() => {
        setElapsedSeconds((prev) => prev + 1);
      }, 1000);
    } else {
      setElapsedSeconds(0);
    }
    return () => {
      if (interval) clearInterval(interval);
    };
  }, [isDiagnosing]);

  const formatElapsed = (sec: number) => {
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `${m.toString().padStart(2, '0')}:${s.toString().padStart(2, '0')}`;
  };

  // Auto-expand prompt textarea to avoid premature CSS height clipping
  useEffect(() => {
    if (promptTextareaRef.current) {
      promptTextareaRef.current.style.height = 'auto';
      promptTextareaRef.current.style.height = `${Math.max(160, promptTextareaRef.current.scrollHeight)}px`;
    }
  }, [promptText, fullPromptText, systemPrompt, promptViewMode, preview]);

  const loadPreview = async () => {
    const validLogIds = selectedLogs
      .map((l) => l.id)
      .filter((id): id is number => typeof id === 'number' && !isNaN(id));

    if (validLogIds.length === 0) {
      setPreviewError('No valid log IDs selected for AI analysis.');
      return;
    }

    if (validLogIds.length > 200) {
      setPreviewError(
        `Cannot send more than 200 logs for analysis at once (${validLogIds.length} logs selected). Please reduce your selection to 200 logs or fewer.`
      );
      return;
    }

    previewAbortRef.current?.abort();
    const controller = new AbortController();
    previewAbortRef.current = controller;
    const runId = ++previewRunRef.current;
    const isStale = () => runId !== previewRunRef.current;

    try {
      setIsLoadingPreview(true);
      setPreviewError(null);

      const client_timezone = getCachedServerTimezone() || Intl.DateTimeFormat().resolvedOptions().timeZone;
      const client_utc_offset_minutes = getCachedServerTzOffset() ?? -new Date().getTimezoneOffset();

      // Fetch preview and system settings in parallel to initialize provider configs
      const [res, settRes] = await Promise.all([
        previewAiPrompt(
          {
            log_ids: validLogIds,
            client_timezone,
            client_utc_offset_minutes,
          },
          { signal: controller.signal },
        ),
        fetchSettings().catch(() => null),
      ]);
      if (isStale()) return;

      prompt.applyPreview(res);
      const activeP = res.provider || DEFAULT_AI_PROVIDER;
      setProvider(activeP);

      setModel(res.model || DEFAULT_PROVIDER_MODELS[activeP] || DEFAULT_AI_MODEL);

      // Initialize provider configs from system settings
      const configs = defaultProviderConfigs();

      if (settRes?.ai_providers_config) {
        for (const [p, pCfg] of Object.entries(settRes.ai_providers_config)) {
          if (configs[p]) {
            configs[p] = {
              hasKey: pCfg.has_api_key,
              model: pCfg.ai_model || DEFAULT_PROVIDER_MODELS[p] || DEFAULT_AI_MODEL,
            };
          }
        }
      }

      // Ensure active provider matches the preview values
      configs[activeP] = {
        hasKey: res.has_ai_api_key ?? configs[activeP]?.hasKey ?? true,
        model: res.model || configs[activeP]?.model || DEFAULT_PROVIDER_MODELS[activeP] || DEFAULT_AI_MODEL,
      };

      setProviderConfigs(configs);
      loadModels(activeP, res);
    } catch (err: any) {
      if (isStale() || isAbortError(err)) return;
      setPreviewError(err.message || 'Failed to generate redacted AI preview.');
    } finally {
      if (!isStale()) {
        setIsLoadingPreview(false);
        previewAbortRef.current = null;
      }
    }
  };

  const loadModels = async (prov: string, currentPreview?: AiPreviewResponse) => {
    const runId = ++modelsRunRef.current;
    const isStale = () => runId !== modelsRunRef.current;
    try {
      setIsLoadingModels(true);
      setModelsError(null);
      const res = await getAiModels(prov);
      if (isStale()) return;
      const discovered = res.models || [];
      setAvailableModels(discovered);
      const activePrev = currentPreview || preview;
      const resKey = (activePrev && prov === activePrev.provider && activePrev.has_ai_api_key !== undefined)
        ? activePrev.has_ai_api_key
        : res.has_api_key;
      const effectiveHasKey = resKey !== undefined ? resKey : true;
      setHasApiKeyForProvider(effectiveHasKey);
      if (res.error) setModelsError(res.error);

      // Keep providerConfigs updated with live key status
      setProviderConfigs((prev) => ({
        ...prev,
        [prov]: {
          ...prev[prov],
          hasKey: effectiveHasKey,
        },
      }));
    } catch (err: any) {
      if (isStale()) return;
      setModelsError(err.message || 'Failed to load models.');
      setAvailableModels([]);
    } finally {
      if (!isStale()) setIsLoadingModels(false);
    }
  };

  const handleProviderChange = (newProvider: string) => {
    // 1. Save current provider's model
    const updatedConfigs: Record<string, ProviderLocalState> = {
      ...providerConfigs,
      [provider]: {
        hasKey: hasApiKeyForProvider,
        model,
      },
    };
    setProviderConfigs(updatedConfigs);

    // 2. Load target provider's settings
    const target = updatedConfigs[newProvider] || {
      hasKey: !providerNeedsApiKey(newProvider),
      model: DEFAULT_PROVIDER_MODELS[newProvider] || DEFAULT_AI_MODEL,
    };

    setProvider(newProvider);
    setModel(target.model || DEFAULT_PROVIDER_MODELS[newProvider] || DEFAULT_AI_MODEL);
    setHasApiKeyForProvider(target.hasKey);
    setIsCustomModel(false);
    setModelsError(null);
    setAvailableModels([]);

    loadModels(newProvider);
  };

  const handlePrimaryModelChange = (newModel: string) => {
    setModel(newModel);
  };

  const handleRunAnalysis = async () => {
    const validLogIds = selectedLogs
      .map((l) => l.id)
      .filter((id): id is number => typeof id === 'number' && !isNaN(id));

    if (validLogIds.length === 0) {
      setAnalysisError('No valid log IDs selected for AI analysis.');
      return;
    }

    if (validLogIds.length > 200) {
      setAnalysisError(
        `Cannot send more than 200 logs for analysis at once (${validLogIds.length} logs selected). Please reduce your selection to 200 logs or fewer.`
      );
      return;
    }

    if (isAiUnavailable) {
      setAnalysisError(
        isAiDisabled
          ? 'AI features are disabled in Settings. Please enable an AI provider to inspect logs.'
          : 'AI provider is not configured. Please configure an API key in Settings to inspect logs.'
      );
      return;
    }

    diagnoseAbortRef.current?.abort();
    const controller = new AbortController();
    diagnoseAbortRef.current = controller;
    const runId = ++diagnoseRunRef.current;
    const isStale = () => runId !== diagnoseRunRef.current;

    try {
      setIsDiagnosing(true);
      setAnalysisError(null);
      setStreamText('');
      setStreamProgress({
        stage: 'init',
        currentModel: model,
        message: `Initiating diagnosis with ${model}...`,
      });

      const { promptOverride, systemPromptOverride } = prompt.buildOverrides();

      const client_timezone = getCachedServerTimezone() || Intl.DateTimeFormat().resolvedOptions().timeZone;
      const client_utc_offset_minutes = getCachedServerTzOffset() ?? -new Date().getTimezoneOffset();

      const res = await diagnoseLogs({
        log_ids: validLogIds,
        user_context: userContext.trim() || undefined,
        prompt_override: promptOverride,
        system_prompt_override: systemPromptOverride,
        provider,
        model,
        client_timezone,
        client_utc_offset_minutes,
        onEvent: (evt) => {
          if (isStale()) return;
          if (evt.stage === 'delta' && evt.content) {
            const chunk = evt.content;
            setStreamText((prev) => prev + chunk);
          } else if (evt.stage === 'calling') {
            setStreamText('');
            setStreamProgress((prev) => ({
              ...prev,
              stage: 'calling',
              currentModel: evt.model || prev.currentModel,
              message: `Querying ${evt.model}...`,
            }));
          } else if (evt.stage === 'error') {
            setStreamProgress((prev) => ({
              ...prev,
              stage: 'error',
              message: evt.message,
            }));
          }
        },
      }, undefined, { signal: controller.signal });
      if (isStale()) return;
      setAnalysisResult(res);
    } catch (err: any) {
      if (isStale() || isAbortError(err)) return;
      // Nothing was saved, so the partial answer goes and the form comes back with the error
      setAnalysisError(err.message || 'AI diagnosis request failed.');
    } finally {
      if (!isStale()) {
        setIsDiagnosing(false);
        setStreamText('');
        diagnoseAbortRef.current = null;
      }
    }
  };

  return (
    <Modal
      isOpen={isOpen}
      onClose={onClose}
      title="On-Demand AI Root-Cause Analysis"
      maxWidth="max-w-3xl"
    >
      <div ref={contentRef} className="space-y-4 text-xs font-sans scroll-mt-4">
        {/* Host & Target Scope Header */}
        <div className="p-3 bg-canvas rounded-lg border border-line flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Shield className={`w-4 h-4 ${selectedLogs.length > 200 ? 'text-warning-400' : 'text-success-400'}`} />
            <span className="font-semibold text-fg">
              {selectedLogs.length} Log{selectedLogs.length === 1 ? '' : 's'} Selected
            </span>
            {selectedLogs.length > 200 && (
              <span className="text-[11px] text-warning-400 font-mono">
                (Max 200 logs allowed)
              </span>
            )}
            {preview && (
              <span className="text-fg-muted font-mono">
                ({preview.source_alias} • {preview.app_name})
              </span>
            )}
          </div>

          {preview && (
            <div className="flex items-center gap-2 font-mono text-[11px] text-fg-muted">
              <span
                className="px-2 py-0.5 bg-raised rounded-sm border border-line flex items-center gap-1.5 cursor-help"
                title="Estimated prompt/input tokens only (includes system instructions and metadata). Does not include model thinking or response output tokens."
              >
                <span>~{estimatedTokens.toLocaleString()} tokens</span>
                <Info className="w-3.5 h-3.5 text-fg-muted hover:text-fg transition" />
              </span>
            </div>
          )}
        </div>

        {previewError && (
          <div className="p-3 bg-danger-950/60 border border-danger-800 rounded-lg flex items-start gap-2 text-danger-300">
            <AlertCircle className="w-4 h-4 text-danger-400 shrink-0 mt-0.5" />
            <span>{previewError}</span>
          </div>
        )}

        {/* Loading state for preview */}
        {isLoadingPreview && (
          <div className="p-6 text-center text-fg-muted font-mono flex items-center justify-center gap-2">
            <RefreshCw className="w-4 h-4 animate-spin text-accent-400" />
            <span>Scrubbing sensitive tokens & generating AI preview...</span>
          </div>
        )}

        {preview && !showResult && (
          <div className="space-y-3">
            {/* AI Disabled / Unconfigured Advisory Banner */}
            {isAiUnavailable && (
              <div className="p-3.5 bg-warning-950/40 border border-warning-800/60 rounded-xl flex flex-col sm:flex-row sm:items-center justify-between gap-3 text-xs text-warning-200 shadow-xs">
                <div className="flex items-start gap-2.5">
                  <AlertCircle className="w-4 h-4 text-warning-400 shrink-0 mt-0.5" />
                  <div>
                    <p className="font-semibold text-warning-200">
                      {isAiDisabled ? 'AI Provider Disabled' : 'AI Provider Not Configured'}
                    </p>
                    <p className="text-warning-300/80 text-[11px] mt-0.5">
                      {isAiDisabled
                        ? 'AI features are disabled in system configuration. Enable an AI provider in Settings to inspect logs.'
                        : 'An API key is required to query models. Configure your AI provider in Settings to inspect logs.'}
                    </p>
                  </div>
                </div>
                <button
                  type="button"
                  onClick={handleGoToSettings}
                  className="inline-flex items-center gap-1.5 px-3 py-1.5 bg-surface hover:bg-surface-hover border border-warning-800/60 rounded-lg text-xs font-medium text-warning-200 hover:text-fg-max transition cursor-pointer shrink-0 self-start sm:self-auto"
                >
                  <span>Configure in Settings</span>
                  <ExternalLink className="w-3.5 h-3.5 text-accent-400" />
                </button>
              </div>
            )}

            {/* Redacted Preview & Prompt Editor Block */}
            <div>
              <div className="flex flex-wrap items-center justify-between mb-1.5 gap-2">
                <div className="flex items-center gap-2">
                  <span className="text-[11px] font-semibold text-fg-soft uppercase tracking-wider flex items-center gap-1">
                    <Shield className="w-3.5 h-3.5 text-success-400" />
                    <span>Prompt (Editable)</span>
                  </span>
                  {isModified && (
                    <span className="text-[10px] text-accent-400 font-mono">
                      (modified)
                    </span>
                  )}
                  {preview && (
                    maskedValueCount > 0 ? (
                      <span
                        data-testid="masked-count-badge"
                        className="text-[10px] font-medium px-1.5 py-0.5 rounded-sm border bg-success-950/50 text-success-400 border-success-800 whitespace-nowrap"
                      >
                        {maskedValueCount === 1 ? '1 value masked' : `${maskedValueCount} values masked`}
                      </span>
                    ) : (
                      <span
                        data-testid="masked-count-badge"
                        className="text-[10px] font-medium px-1.5 py-0.5 rounded-sm border bg-raised text-fg-muted border-line whitespace-nowrap"
                      >
                        No values masked - review before sending
                      </span>
                    )
                  )}
                </div>

                <div className="flex items-center gap-2.5">
                  {/* View mode toggle pill */}
                  <div className="flex items-center bg-canvas border border-line rounded-sm p-0.5 text-[10px] font-mono">
                    <button
                      type="button"
                      onClick={prompt.showAnalysisView}
                      className={`px-2 py-0.5 rounded transition cursor-pointer ${
                        promptViewMode === 'analysis'
                          ? 'bg-accent-700 text-on-fill font-medium shadow-xs'
                          : 'text-fg-muted hover:text-fg'
                      }`}
                    >
                      Analysis Prompt
                    </button>
                    <button
                      type="button"
                      onClick={prompt.showFullView}
                      className={`px-2 py-0.5 rounded transition cursor-pointer ${
                        promptViewMode === 'full'
                          ? 'bg-accent-700 text-on-fill font-medium shadow-xs'
                          : 'text-fg-muted hover:text-fg'
                      }`}
                    >
                      Full LLM Prompt
                    </button>
                  </div>

                  {isModified && (
                    <button
                      type="button"
                      onClick={handleResetPrompt}
                      className="flex items-center gap-1 text-[11px] text-warning-400 hover:text-warning-300 transition cursor-pointer"
                      title="Reset prompt to original generated text"
                      aria-label="Reset prompt to default"
                    >
                      <RotateCcw className="w-3 h-3" />
                      <span>Reset Prompt</span>
                    </button>
                  )}
                  <CopyButton
                    text={promptToCopy}
                    label="Copy Prompt"
                    title="Copy prompt"
                  />
                </div>
              </div>
              <textarea
                ref={promptTextareaRef}
                value={promptViewMode === 'full' ? fullPromptText : promptText}
                onChange={handlePromptChange}
                placeholder={promptViewMode === 'full' ? 'Full LLM prompt envelope...' : 'Redacted prompt...'}
                className={`${controlClass({ mono: true })} leading-relaxed whitespace-pre-wrap resize-y overflow-y-hidden`}
              />
              {promptViewMode === 'full' && (
                <p className="text-[11px] text-fg-muted mt-1.5">
                  The three diagnosis cards come from the{' '}
                  <code className="font-mono text-fg-soft">## Summary</code>,{' '}
                  <code className="font-mono text-fg-soft">## Root Cause</code> and{' '}
                  <code className="font-mono text-fg-soft">## Actionable Remediation</code> headings. Without them,
                  the answer is shown as one block.
                </p>
              )}

              {/* Log Redaction Notice */}
              <div className="mt-2 p-2.5 bg-warning-950/30 border border-warning-800/40 rounded-lg flex items-start gap-2 text-warning-200/90 text-[11px] leading-relaxed">
                <Shield className="w-4 h-4 text-warning-400 shrink-0 mt-0.5" />
                <span>
                  <strong className="font-semibold text-warning-300">Redaction Notice:</strong> Best-effort masking: common API keys, passwords and tokens are replaced with [REDACTED], but pattern matching cannot catch every secret, and IP addresses and host names are not masked. Review and edit the prompt before sending. You are responsible for what you send to external AI providers.
                </span>
              </div>
            </div>

            {/* Collapsible Provider & Model Configuration Section */}
            <div className="border border-line/80 rounded-lg bg-surface/60 overflow-hidden transition-colors">
              <button
                type="button"
                onClick={() => setIsAiSettingsOpen(!isAiSettingsOpen)}
                className="w-full p-2.5 flex flex-wrap items-center justify-between gap-2 hover:bg-raised/60 transition cursor-pointer text-left select-none"
                aria-expanded={isAiSettingsOpen}
                aria-controls="ai-model-settings-content"
              >
                <div className="flex flex-wrap items-center gap-2 min-w-0">
                  <SlidersHorizontal className="w-3.5 h-3.5 text-accent-400 shrink-0" />
                  <span className="text-[11px] font-semibold text-fg-soft uppercase tracking-wider">
                    Model & Provider Settings
                  </span>
                  <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-mono">
                    <span className="px-1.5 py-0.5 rounded-sm bg-canvas border border-line text-fg-soft truncate max-w-[150px] sm:max-w-[220px]">
                      {model || DEFAULT_AI_MODEL}
                    </span>
                    {!hasApiKeyForProvider && providerNeedsApiKey(provider) && (
                      <span className="px-1.5 py-0.5 rounded-sm bg-warning-500/20 text-warning-300 border border-warning-500/40 text-[10px] flex items-center gap-1">
                        <AlertCircle className="w-3 h-3 text-warning-400" />
                        Key required
                      </span>
                    )}
                  </div>
                </div>

                <div className="flex items-center gap-1.5 text-fg-muted text-[11px] font-mono shrink-0 ml-auto">
                  <span className="text-[10px] text-fg-muted hover:text-fg">
                    {isAiSettingsOpen ? 'Hide' : 'Configure'}
                  </span>
                  {isAiSettingsOpen ? (
                    <ChevronUp className="w-4 h-4 text-fg-muted" />
                  ) : (
                    <ChevronDown className="w-4 h-4 text-fg-muted" />
                  )}
                </div>
              </button>

              {/* Collapsible Content */}
              <div
                id="ai-model-settings-content"
                className={isAiSettingsOpen ? 'p-3 pt-2.5 space-y-3 border-t border-line-subtle' : 'hidden'}
              >
                {/* Missing API Key Warning */}
                {!hasApiKeyForProvider && providerNeedsApiKey(provider) && (
                  <div className="p-2.5 bg-warning-950/40 border border-warning-800/60 rounded-lg flex items-start gap-2 text-warning-300 text-xs">
                    <AlertCircle className="w-4 h-4 text-warning-400 shrink-0 mt-0.5" />
                    <span>
                      No API key configured for {getAiProvider(provider)?.label ?? 'your endpoint'}. Please configure your API key in Settings to load models and run AI analysis.
                    </span>
                  </div>
                )}

                {/* Models Loading Error Notice */}
                {modelsError && (hasApiKeyForProvider || !providerNeedsApiKey(provider)) && (
                  <div className="p-2.5 bg-danger-950/40 border border-danger-800/60 rounded-lg flex items-start gap-2 text-danger-300 text-xs">
                    <AlertCircle className="w-4 h-4 text-danger-400 shrink-0 mt-0.5" />
                    <span>{modelsError}</span>
                  </div>
                )}

                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label id={`${fieldId}-provider-label`} htmlFor={`${fieldId}-provider`} className={LABEL_CLASS}>
                      AI Provider
                    </label>
                    <SelectDropdown
                      variant="panel"
                      fieldClassName="bg-canvas border-line rounded-sm px-2.5 py-1.5 font-mono text-fg"
                      id={`${fieldId}-provider`}
                      labelledBy={`${fieldId}-provider-label`}
                      label="AI Provider"
                      options={PROVIDER_OPTIONS}
                      value={provider}
                      onChange={handleProviderChange}
                    />
                  </div>

                  <div>
                    <div className="flex items-center justify-between mb-1">
                      <label id={`${fieldId}-model-label`} htmlFor={`${fieldId}-model`} className="flex items-center gap-1.5 text-xs font-medium text-fg-soft">
                        <span>AI Model</span>
                        {isLoadingModels && (
                          <RefreshCw className="w-3 h-3 text-accent-400 animate-spin" />
                        )}
                      </label>
                      {isCustomModel && (
                        <button
                          type="button"
                          onClick={() => {
                            setIsCustomModel(false);
                            if (availableModels.length > 0) {
                              handlePrimaryModelChange(availableModels[0].id);
                            }
                          }}
                          className="text-[10px] text-accent-400 hover:text-accent-300 underline cursor-pointer"
                        >
                          Use dropdown
                        </button>
                      )}
                    </div>

                    {availableModels.length > 0 && !isCustomModel ? (
                      <SelectDropdown
                        variant="panel"
                        fieldClassName="bg-canvas border-line rounded-sm px-2.5 py-1.5 font-mono text-fg"
                        id={`${fieldId}-model`}
                        labelledBy={`${fieldId}-model-label`}
                        label="AI Model"
                        searchable
                        options={[
                          ...availableModels.map(aiModelOption),
                          { value: '__custom__', label: 'Custom model name...', pinned: true },
                        ]}
                        value={availableModels.some((m) => m.id === model) ? model : '__custom__'}
                        onChange={(v) => {
                          if (v === '__custom__') {
                            setIsCustomModel(true);
                          } else {
                            handlePrimaryModelChange(v);
                          }
                        }}
                      />
                    ) : (
                      <input
                        id={`${fieldId}-model`}
                        type="text"
                        value={model}
                        onChange={(e) => handlePrimaryModelChange(e.target.value)}
                        placeholder={DEFAULT_PROVIDER_MODELS[provider] ?? DEFAULT_PROVIDER_MODELS.openai_compatible}
                        className={controlClass({ mono: true })}
                      />
                    )}
                  </div>
                </div>
              </div>
            </div>

            {/* Free-text user context input */}
            <div>
              <label className={LABEL_CLASS}>
                Optional Situational Context
              </label>
              <textarea
                value={userContext}
                onChange={(e) => handleUserContextChange(e.target.value)}
                maxLength={MAX_USER_CONTEXT_LENGTH}
                placeholder="e.g. Occurred immediately following network switch firmware upgrade, or after container image pull..."
                rows={2}
                className={controlClass()}
              />
            </div>

            {analysisError && (
              <div ref={analysisErrorRef} className="p-3 bg-danger-950/60 border border-danger-800 rounded-lg text-danger-300">
                {analysisError}
              </div>
            )}

            {/* In-Flight Live Progress Card */}
            {isDiagnosing && (
              <div className="p-3.5 bg-canvas border border-accent-800/60 rounded-lg">
                <div className="flex items-center justify-between">
                  <div className="flex items-center gap-2">
                    <RefreshCw className="w-4 h-4 text-accent-400 animate-spin" />
                    <span className="font-semibold text-fg text-xs">
                      {streamProgress.message || `Running analysis with ${streamProgress.currentModel || model}...`}
                    </span>
                  </div>
                  <div className="flex items-center gap-1.5 font-mono text-[11px] bg-surface border border-line px-2 py-0.5 rounded-sm text-fg-soft">
                    <Clock className="w-3.5 h-3.5 text-accent-400" />
                    <span>Elapsed: {formatElapsed(elapsedSeconds)}</span>
                  </div>
                </div>
              </div>
            )}

            {/* AI Advisory Disclaimer */}
            <div className="p-3 bg-canvas/80 border border-line/80 rounded-lg flex items-start gap-2.5 text-fg-muted text-[11px] leading-relaxed">
              <AlertCircle className="w-4 h-4 text-warning-400/90 shrink-0 mt-0.5" />
              <span>
                AI root-cause analyses and remediation commands are advisory only. Always verify proposed commands and configurations before executing on systems. API calls consume tokens billed to your provider.
              </span>
            </div>

            {/* Run Analysis Action */}
            <div className="pt-2 flex justify-end">
              <button
                onClick={handleRunAnalysis}
                disabled={isDiagnosing || isAiUnavailable}
                className={buttonClass('primary', 'md')}
              >
                {isDiagnosing ? (
                  <>
                    <RefreshCw className="w-3.5 h-3.5 animate-spin" />
                    <span>Running analysis ({formatElapsed(elapsedSeconds)})...</span>
                  </>
                ) : (
                  <>
                    <Sparkles className="w-3.5 h-3.5" />
                    <span>Run AI Analysis</span>
                  </>
                )}
              </button>
            </div>
          </div>
        )}

        {/* Structured AI Analysis Result: filled in as the answer streams, then replaced by the saved result */}
        {showResult && (
          <div className="space-y-4">
            {/* Header info - 2-row layout */}
            <div className="bg-canvas p-3 rounded-lg border border-line space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2 min-w-0">
                  <Shield className="w-4 h-4 text-success-400 shrink-0" />
                  <span className="font-semibold text-fg">
                    {selectedLogs.length} Log{selectedLogs.length === 1 ? '' : 's'} Inspected
                  </span>
                  {preview && (
                    <span className="text-fg-muted font-mono text-[11px]">
                      ({preview.source_alias} • {preview.app_name})
                    </span>
                  )}
                </div>
                <div className="flex items-center gap-1.5 min-w-0 max-w-full font-mono text-[11px] bg-surface border border-line px-2 py-0.5 rounded-sm text-fg-soft">
                  <span className="text-fg-muted text-[10px] uppercase font-semibold">Model:</span>
                  <span className="text-accent-400 font-medium min-w-0 break-all">
                    {analysisResult ? analysisResult.model_used : streamProgress.currentModel || model}
                  </span>
                </div>
              </div>

              {analysisResult ? (
                <div className="flex flex-wrap items-center justify-between pt-1.5 border-t border-line-subtle text-[11px] font-mono text-fg-muted gap-2">
                  <span>
                    Total Tokens: <span className="text-fg-strong font-semibold">{analysisResult.tokens_used.toLocaleString()}</span>
                  </span>
                  <div className="flex flex-wrap items-center gap-2 text-[11px]">
                    <TokenUsage
                      tokensIn={analysisResult.tokens_in}
                      tokensOut={analysisResult.tokens_out}
                      tokensThoughts={analysisResult.tokens_thoughts}
                    />
                  </div>
                </div>
              ) : (
                <div className="flex flex-wrap items-center justify-between pt-1.5 border-t border-line-subtle text-[11px] font-mono text-fg-muted gap-2">
                  <span className="flex items-center gap-1.5">
                    <RefreshCw className="w-3.5 h-3.5 text-accent-400 animate-spin" />
                    <span>Writing the answer...</span>
                  </span>
                  <span className="flex items-center gap-1.5">
                    <Clock className="w-3.5 h-3.5 text-accent-400" />
                    <span>Elapsed: {formatElapsed(elapsedSeconds)}</span>
                  </span>
                </div>
              )}
            </div>

            <DiagnosisCards result={analysisResult} streamText={streamText} />

            {analysisResult && (
              <>
                {/* Follow-up Discussion */}
                {analysisResult.audit_id != null && (
                  <div className="bg-surface/60 p-3 rounded-lg border border-line">
                    <h3 className="text-[11px] font-semibold text-accent-400 uppercase tracking-wider mb-2 flex items-center gap-1.5">
                      <MessageSquare className="w-3.5 h-3.5" />
                      Follow-up Discussion
                    </h3>
                    <AiFollowUpThread
                      auditId={analysisResult.audit_id}
                      provider={provider}
                      model={model}
                      onSendingChange={setIsFollowUpSending}
                    />
                  </div>
                )}

                {/* AI Advisory Disclaimer */}
                <div className="p-3 bg-canvas/80 border border-line/80 rounded-lg flex items-start gap-2.5 text-fg-muted text-[11px] leading-relaxed">
                  <AlertCircle className="w-4 h-4 text-warning-400/90 shrink-0 mt-0.5" />
                  <span>
                    AI root-cause analyses and remediation commands are advisory only. Always verify proposed commands and configurations before executing on systems. API calls consume tokens billed to your provider.
                  </span>
                </div>

                {/* Action Buttons */}
                <div className="flex items-center justify-between pt-2">
                  <button
                    type="button"
                    onClick={() => setAnalysisResult(null)}
                    disabled={isFollowUpSending}
                    title={isFollowUpSending ? 'Wait for the follow-up reply to finish' : undefined}
                    className="text-xs text-fg-muted hover:text-fg underline cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed disabled:hover:text-fg-muted"
                  >
                    Back to Preview & Edit
                  </button>

                  <button
                    type="button"
                    onClick={onClose}
                    className="px-3.5 py-2 text-xs bg-raised-strong hover:bg-raised-max text-fg rounded-lg transition cursor-pointer"
                  >
                    Close
                  </button>
                </div>
              </>
            )}
          </div>
        )}
      </div>
    </Modal>
  );
};

const DIAGNOSIS_CARDS = [
  { key: 'summary', shown: 'hasSummary', title: 'Summary', titleClass: 'text-accent-400' },
  { key: 'root_cause', shown: 'hasRootCause', title: 'Root Cause Analysis', titleClass: 'text-warning-400' },
  { key: 'remediation', shown: 'hasRemediation', title: 'Actionable Remediation', titleClass: 'text-success-400' },
] as const;

/**
 * The diagnosis cards: all three for a finished result; while the answer streams, each from the
 * moment its heading arrives, so the dialog grows downward as the model writes.
 */
const DiagnosisCards: React.FC<{ result: AiDiagnosisResponse | null; streamText: string }> = ({ result, streamText }) => {
  const streamed = result ? null : splitStreamedDiagnosis(streamText);
  return (
    <>
      {DIAGNOSIS_CARDS.map((card) => {
        if (streamed && !streamed[card.shown]) return null;
        const content = result ? result[card.key] : streamed![card.key];
        return (
          <div key={card.key} className="bg-canvas p-3 rounded-lg border border-line">
            <h3 className={`text-[11px] font-semibold ${card.titleClass} uppercase tracking-wider mb-1`}>
              {card.title}
            </h3>
            <MarkdownRenderer content={content} />
          </div>
        );
      })}
    </>
  );
};

export default AiAnalysisModal;
