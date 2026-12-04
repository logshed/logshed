import React, { useCallback, useId, useRef, useState } from 'react';
import { AlertCircle, ChevronDown, ChevronUp, RefreshCw, SlidersHorizontal } from 'lucide-react';
import { AiModelInfo, SystemSettings } from '../../types.ts';
import { getAiModels } from '../../api/ai.ts';
import { DEFAULT_AI_MODEL, DEFAULT_PROVIDER_MODELS, aiModelOption } from '../../utils/aiPrompt.ts';
import {
  AI_PROVIDERS,
  DEFAULT_AI_PROVIDER,
  aiProviderOptions,
  getAiProvider,
  providerNeedsApiKey,
} from '../../utils/aiProviders.ts';
import { SelectDropdown, SelectOption } from '../common/SelectDropdown.tsx';
import { LABEL_CLASS, controlClass } from '../common/Field.tsx';

const PROVIDER_OPTIONS: SelectOption[] = aiProviderOptions(2);

interface ProviderLocalState {
  hasKey: boolean;
  model: string;
}

// One entry per provider in the registry; a provider that needs no key counts as having one
const defaultProviderConfigs = (): Record<string, ProviderLocalState> =>
  Object.fromEntries(AI_PROVIDERS.map((p) => [p.id, { hasKey: !p.needsApiKey, model: p.defaultModel }]));

export interface AiModelInitOverrides {
  provider?: string;
  model?: string;
  hasApiKey?: boolean;
}

export interface AiModelSelection {
  provider: string;
  model: string;
  availableModels: AiModelInfo[];
  isLoadingModels: boolean;
  hasApiKeyForProvider: boolean;
  isMissingKey: boolean;
  modelsError: string | null;
  isCustomModel: boolean;
  isOpen: boolean;
  initialized: boolean;
  hasOverride: boolean;
  setIsCustomModel: (value: boolean) => void;
  toggleOpen: () => void;
  handleProviderChange: (newProvider: string) => void;
  handleModelChange: (newModel: string) => void;
  initialize: (
    settings: SystemSettings | null,
    overrides?: AiModelInitOverrides,
    options?: { fetchModels?: boolean }
  ) => void;
  cancelInFlight: () => void;
  reset: () => void;
}

/**
 * Per-request AI provider and model picker state, initialized from Settings and backed by
 * provider model discovery (`GET /api/ai/models`). Used by On-Demand AI diagnosis and History retry.
 */
export function useAiModelSelection(): AiModelSelection {
  const [provider, setProvider] = useState<string>(DEFAULT_AI_PROVIDER);
  const [model, setModel] = useState<string>(DEFAULT_AI_MODEL);
  const [providerConfigs, setProviderConfigs] = useState<Record<string, ProviderLocalState>>(defaultProviderConfigs);
  const [availableModels, setAvailableModels] = useState<AiModelInfo[]>([]);
  const [isLoadingModels, setIsLoadingModels] = useState<boolean>(false);
  const [hasApiKeyForProvider, setHasApiKeyForProvider] = useState<boolean>(true);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const [isCustomModel, setIsCustomModel] = useState<boolean>(false);
  const [isOpen, setIsOpen] = useState<boolean>(false);
  const [initialized, setInitialized] = useState<boolean>(false);

  const modelsRunRef = useRef<number>(0);
  const modelsLoadedForRef = useRef<string | null>(null);
  const initialRef = useRef<{ provider: string; model: string }>({
    provider: DEFAULT_AI_PROVIDER,
    model: DEFAULT_AI_MODEL,
  });

  const loadModels = useCallback(async (prov: string, knownHasApiKey?: boolean) => {
    const runId = ++modelsRunRef.current;
    const isStale = () => runId !== modelsRunRef.current;
    modelsLoadedForRef.current = prov;
    try {
      setIsLoadingModels(true);
      setModelsError(null);
      const res = await getAiModels(prov);
      if (isStale()) return;
      const discovered = res.models || [];
      setAvailableModels(discovered);
      const resKey = knownHasApiKey !== undefined ? knownHasApiKey : res.has_api_key;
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
      modelsLoadedForRef.current = null;
      setModelsError(err?.message || 'Failed to load models.');
      setAvailableModels([]);
    } finally {
      if (!isStale()) setIsLoadingModels(false);
    }
  }, []);

  const initialize = useCallback(
    (
      settings: SystemSettings | null,
      overrides?: AiModelInitOverrides,
      options?: { fetchModels?: boolean }
    ) => {
      const configs = defaultProviderConfigs();
      if (settings?.ai_providers_config) {
        for (const [p, pCfg] of Object.entries(settings.ai_providers_config)) {
          if (configs[p]) {
            configs[p] = {
              hasKey: pCfg.has_api_key,
              model: pCfg.ai_model || DEFAULT_PROVIDER_MODELS[p] || DEFAULT_AI_MODEL,
            };
          }
        }
      }

      const activeP = overrides?.provider || settings?.ai_provider || DEFAULT_AI_PROVIDER;
      const activeModel =
        overrides?.model ||
        (activeP === settings?.ai_provider ? settings?.ai_model : undefined) ||
        configs[activeP]?.model ||
        DEFAULT_PROVIDER_MODELS[activeP] ||
        DEFAULT_AI_MODEL;
      const activeHasKey = overrides?.hasApiKey ?? configs[activeP]?.hasKey ?? true;

      configs[activeP] = {
        hasKey: activeHasKey,
        model: activeModel,
      };

      initialRef.current = { provider: activeP, model: activeModel };
      modelsLoadedForRef.current = null;
      setProvider(activeP);
      setModel(activeModel);
      setHasApiKeyForProvider(activeHasKey);
      setProviderConfigs(configs);
      setIsCustomModel(false);
      setModelsError(null);
      setAvailableModels([]);
      setInitialized(true);

      if (options?.fetchModels) {
        void loadModels(activeP, overrides?.hasApiKey);
      }
    },
    [loadModels]
  );

  const handleProviderChange = useCallback(
    (newProvider: string) => {
      // Save current provider's model before switching
      const updatedConfigs: Record<string, ProviderLocalState> = {
        ...providerConfigs,
        [provider]: {
          hasKey: hasApiKeyForProvider,
          model,
        },
      };
      setProviderConfigs(updatedConfigs);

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
      modelsLoadedForRef.current = null;

      void loadModels(newProvider);
    },
    [providerConfigs, provider, hasApiKeyForProvider, model, loadModels]
  );

  const handleModelChange = useCallback((newModel: string) => {
    setModel(newModel);
  }, []);

  const toggleOpen = useCallback(() => {
    const next = !isOpen;
    setIsOpen(next);
    if (next && modelsLoadedForRef.current !== provider) {
      void loadModels(provider);
    }
  }, [isOpen, provider, loadModels]);

  const cancelInFlight = useCallback(() => {
    modelsRunRef.current += 1;
  }, []);

  const reset = useCallback(() => {
    modelsRunRef.current += 1;
    modelsLoadedForRef.current = null;
    setIsOpen(false);
    setInitialized(false);
    setIsCustomModel(false);
    setIsLoadingModels(false);
    setModelsError(null);
    setAvailableModels([]);
    setHasApiKeyForProvider(true);
  }, []);

  const isMissingKey = !hasApiKeyForProvider && providerNeedsApiKey(provider);
  const hasOverride =
    initialized &&
    (provider !== initialRef.current.provider || model.trim() !== initialRef.current.model.trim());

  return {
    provider,
    model,
    availableModels,
    isLoadingModels,
    hasApiKeyForProvider,
    isMissingKey,
    modelsError,
    isCustomModel,
    isOpen,
    initialized,
    hasOverride,
    setIsCustomModel,
    toggleOpen,
    handleProviderChange,
    handleModelChange,
    initialize,
    cancelInFlight,
    reset,
  };
}

interface AiModelSelectorProps {
  selection: AiModelSelection;
  contentId?: string;
  disabled?: boolean;
}

export const AiModelSelector: React.FC<AiModelSelectorProps> = ({
  selection,
  contentId,
  disabled = false,
}) => {
  const fieldId = useId();
  const resolvedContentId = contentId || `${fieldId}-content`;
  const {
    provider,
    model,
    availableModels,
    isLoadingModels,
    hasApiKeyForProvider,
    isMissingKey,
    modelsError,
    isCustomModel,
    isOpen,
    initialized,
    setIsCustomModel,
    toggleOpen,
    handleProviderChange,
    handleModelChange,
  } = selection;

  return (
    <div className="border border-line/80 rounded-lg bg-surface/60 overflow-hidden transition-colors">
      <button
        type="button"
        onClick={toggleOpen}
        className="w-full p-2.5 flex flex-wrap items-center justify-between gap-2 hover:bg-raised/60 transition cursor-pointer text-left select-none"
        aria-expanded={isOpen}
        aria-controls={resolvedContentId}
      >
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <SlidersHorizontal className="w-3.5 h-3.5 text-accent-400 shrink-0" />
          <span className="text-[11px] font-semibold text-fg-soft uppercase tracking-wider">
            Model & Provider Settings
          </span>
          <div className="flex flex-wrap items-center gap-1.5 text-[11px] font-mono">
            <span className="px-1.5 py-0.5 rounded-sm bg-canvas border border-line text-fg-soft truncate max-w-[150px] sm:max-w-[220px]">
              {initialized ? (model || DEFAULT_AI_MODEL) : 'Default from Settings'}
            </span>
            {isMissingKey && (
              <span className="px-1.5 py-0.5 rounded-sm bg-warning-500/20 text-warning-300 border border-warning-500/40 text-[10px] flex items-center gap-1">
                <AlertCircle className="w-3 h-3 text-warning-400" />
                Key required
              </span>
            )}
          </div>
        </div>

        <div className="flex items-center gap-1.5 text-fg-muted text-[11px] font-mono shrink-0 ml-auto">
          <span className="text-[10px] text-fg-muted hover:text-fg">
            {isOpen ? 'Hide' : 'Configure'}
          </span>
          {isOpen ? (
            <ChevronUp className="w-4 h-4 text-fg-muted" />
          ) : (
            <ChevronDown className="w-4 h-4 text-fg-muted" />
          )}
        </div>
      </button>

      {/* Collapsible Content */}
      <div
        id={resolvedContentId}
        className={isOpen ? 'p-3 pt-2.5 space-y-3 border-t border-line-subtle' : 'hidden'}
      >
        {/* Missing API Key Warning */}
        {isMissingKey && (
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
              disabled={disabled}
            />
          </div>

          <div>
            <div className="flex items-center justify-between mb-1">
              <label
                id={`${fieldId}-model-label`}
                htmlFor={`${fieldId}-model`}
                className="flex items-center gap-1.5 text-xs font-medium text-fg-soft"
              >
                <span>AI Model</span>
                {isLoadingModels && (
                  <RefreshCw className="w-3 h-3 text-accent-400 animate-spin" />
                )}
              </label>
              {isCustomModel && (
                <button
                  type="button"
                  disabled={disabled}
                  onClick={() => {
                    setIsCustomModel(false);
                    if (availableModels.length > 0) {
                      handleModelChange(availableModels[0].id);
                    }
                  }}
                  className="text-[10px] text-accent-400 hover:text-accent-300 underline cursor-pointer disabled:opacity-50"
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
                disabled={disabled}
                options={[
                  ...availableModels.map(aiModelOption),
                  { value: '__custom__', label: 'Custom model name...', pinned: true },
                ]}
                value={availableModels.some((m) => m.id === model) ? model : '__custom__'}
                onChange={(v) => {
                  if (v === '__custom__') {
                    setIsCustomModel(true);
                  } else {
                    handleModelChange(v);
                  }
                }}
              />
            ) : (
              <input
                id={`${fieldId}-model`}
                type="text"
                value={model}
                disabled={disabled}
                onChange={(e) => handleModelChange(e.target.value)}
                placeholder={DEFAULT_PROVIDER_MODELS[provider] ?? DEFAULT_PROVIDER_MODELS.openai_compatible}
                className={controlClass({ mono: true })}
              />
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
