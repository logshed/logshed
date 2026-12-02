import { useState } from 'react';
import { ListChecks } from 'lucide-react';
import { SilencePreviewRequest, SilencePreviewResponse, SilencePreviewSource } from '../../types.ts';
import { previewSilenceSources } from '../../api/alerts.ts';
import { Button } from '../common/Button.tsx';
import { LastSeen } from '../common/LastSeen.tsx';
import { useServerTimezone } from '../../utils/hooks.ts';

const KIND_LABELS: Record<SilencePreviewSource['kind'], string> = {
  alias: 'alias',
  docker: 'Docker host',
  address: 'address',
  app: 'app, any host',
};

/** A source's name as the rule's notices show it: "nas", "nas / plex" or "plex". */
export function silenceSourceLabel(source: Pick<SilencePreviewSource, 'name' | 'kind' | 'app'>): string {
  if (!source.app) return source.name;
  return source.kind === 'app' ? source.app : `${source.name} / ${source.app}`;
}

interface SilenceSourcesPanelProps {
  /** The rule as the dialog holds it now; a list is shown only while the rule is unchanged. */
  request: SilencePreviewRequest;
  disabled?: boolean;
  run?: (request: SilencePreviewRequest) => Promise<SilencePreviewResponse>;
}

/**
 * "List sources": the sources a quiet-source rule would watch, when each last sent a log, and
 * which are already quiet (watched only from their next log once the rule is saved).
 */
export function SilenceSourcesPanel({ request, disabled = false, run = previewSilenceSources }: SilenceSourcesPanelProps) {
  const timeZone = useServerTimezone();
  const key = JSON.stringify(request);
  const [outcome, setOutcome] = useState<{ key: string; sources?: SilencePreviewSource[]; error?: string; at: number } | null>(null);
  const [isChecking, setIsChecking] = useState(false);
  const shown = outcome && outcome.key === key ? outcome : null;

  const handleList = async () => {
    if (isChecking) return;
    setIsChecking(true);
    try {
      const result = await run(request);
      setOutcome({ key, sources: result.sources, at: Date.now() });
    } catch (err: any) {
      setOutcome({ key, error: err?.message || 'The sources could not be listed.', at: Date.now() });
    } finally {
      setIsChecking(false);
    }
  };

  const sources = shown?.sources;
  const waiting = sources ? sources.filter((s) => s.quiet !== false).length : 0;

  return (
    <div className="bg-canvas border border-line-subtle rounded-lg p-3 space-y-2" data-testid="silence-sources">
      <div className="flex items-center justify-between gap-2">
        <span className="font-semibold text-fg text-xs">Sources watched</span>
        <Button
          size="sm"
          icon={<ListChecks className="w-3 h-3 text-accent-400" aria-hidden="true" />}
          onClick={handleList}
          // Not disabled while listing: a disabled button drops keyboard focus out of the dialog
          disabled={disabled}
          aria-disabled={isChecking || undefined}
          aria-busy={isChecking}
        >
          {isChecking ? 'Listing...' : 'List sources'}
        </Button>
      </div>
      <div role="status" className="space-y-2">
        {!shown && (
          <p className="text-[11px] text-fg-muted">
            See which sources this rule would watch and when each last sent a log.
          </p>
        )}
        {shown?.error && <p className="text-[11px] text-danger-400">{shown.error}</p>}
        {sources && sources.length === 0 && (
          <p className="text-xs text-fg" data-testid="silence-sources-summary">
            No host alias, Docker host or address matches. Add an alias in Settings, or name an address in full.
          </p>
        )}
        {sources && sources.length > 0 && (
          <>
            <p className="text-xs text-fg" data-testid="silence-sources-summary">
              Watches {sources.length.toLocaleString()} {sources.length === 1 ? 'source' : 'sources'}
              {waiting > 0 && `; ${waiting.toLocaleString()} will be watched only from their next log`}.
            </p>
            <ul className="space-y-1 max-h-48 overflow-y-auto" aria-label="Sources this rule watches">
              {sources.map((source) => (
                <li key={`${source.kind}:${silenceSourceLabel(source)}`} className="flex items-center justify-between gap-3 text-[11px]">
                  <span className="truncate text-fg-soft">
                    {silenceSourceLabel(source)} <span className="text-fg-muted">({KIND_LABELS[source.kind]})</span>
                  </span>
                  <span className="flex items-center gap-2 shrink-0">
                    {source.quiet === true && <span className="text-warning-300">already quiet</span>}
                    {source.quiet === null && <span className="text-fg-muted">no time yet</span>}
                    <LastSeen at={source.last_seen} now={shown!.at} timeZone={timeZone} />
                  </span>
                </li>
              ))}
            </ul>
            <p className="text-[11px] text-fg-muted">
              A source already quiet longer than the window, or an app LogShed has no time for yet, is watched from its next log, so a device retired long ago sends no notice.
            </p>
          </>
        )}
      </div>
    </div>
  );
}
