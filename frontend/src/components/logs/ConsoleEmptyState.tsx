import React from 'react';
import { ExternalLink, FilterX, Inbox, Info } from 'lucide-react';
import { CopyButton } from '../common/CopyButton.tsx';
import { Button } from '../common/Button.tsx';

/** The syslog port LogShed uses when SYSLOG_PORT is not set. */
export const DEFAULT_SYSLOG_PORT = 1514;

/** Example command in the first-run card; the host part is a placeholder the user replaces. */
export function onboardingLoggerCommand(port: number = DEFAULT_SYSLOG_PORT): string {
  return `logger -n <logshed-host> -P ${port} "Hello from LogShed"`;
}

/**
 * Why the list is empty: the first page is loading, the filters match nothing, the database has no
 * logs at all (the first-run card), or it is waiting for new logs.
 */
export type ConsoleEmptyKind = 'loading' | 'no-match' | 'first-run' | 'waiting';

interface ConsoleEmptyStateProps {
  kind: ConsoleEmptyKind;
  onResetFilters: () => void;
  /** The listening port from settings; undefined until settings load */
  syslogPort?: number;
  /** The syslog TLS listener's port while it listens; null or undefined while it is off */
  syslogTlsPort?: number | null;
  /** Opens Settings on the Sources tab */
  onOpenSourcesSettings?: () => void;
}

const FirstRunCard: React.FC<Pick<ConsoleEmptyStateProps, 'syslogPort' | 'syslogTlsPort' | 'onOpenSourcesSettings'>> = ({
  syslogPort,
  syslogTlsPort,
  onOpenSourcesSettings,
}) => {
  const command = onboardingLoggerCommand(syslogPort);
  return (
    <div className="flex items-center justify-center min-h-full p-4">
      <div className="max-w-lg w-full bg-surface border border-line rounded-lg p-5 space-y-3 font-sans text-xs text-fg-soft select-text">
        <div className="flex items-center gap-2">
          <Inbox className="w-5 h-5 text-accent-400 shrink-0" />
          <h2 className="text-sm font-semibold text-fg-strong">No logs yet</h2>
        </div>
        <p className="leading-relaxed">
          {syslogPort !== undefined
            ? `LogShed listens for syslog on port ${syslogPort} (UDP and TCP) inside the container.`
            : `LogShed listens for syslog on port ${DEFAULT_SYSLOG_PORT} (UDP and TCP) inside the container by default.`}{' '}
          Point your devices at the host port you mapped to it.
          {syslogTlsPort ? ` Syslog over TLS listens on port ${syslogTlsPort} (TCP).` : ''}
        </p>
        <div className="flex items-center gap-2 bg-canvas border border-line rounded-sm px-3 py-2">
          <code className="flex-1 min-w-0 font-mono text-[11px] text-fg break-all">{command}</code>
          <CopyButton
            text={command}
            title="Copy command"
            className="shrink-0"
          />
        </div>
        {onOpenSourcesSettings && (
          <Button
            variant="primary"
            onClick={onOpenSourcesSettings}
          >
            Set up Docker hosts
          </Button>
        )}
        <p>
          <a
            href="https://docs.logshed.dev/#send-logs-from"
            target="_blank"
            rel="noopener noreferrer"
            className="inline-flex items-center gap-1 text-accent-400 hover:underline"
          >
            <span>Guides for routers, NAS and servers</span>
            <ExternalLink className="w-3 h-3 shrink-0" />
          </a>
        </p>
      </div>
    </div>
  );
};

/** What the Console list shows when it has no rows. */
export const ConsoleEmptyState: React.FC<ConsoleEmptyStateProps> = ({
  kind,
  onResetFilters,
  syslogPort,
  syslogTlsPort,
  onOpenSourcesSettings,
}) => {
  switch (kind) {
    case 'loading':
      return (
        <div className="flex items-center justify-center h-full text-fg-muted font-mono">
          Loading log history...
        </div>
      );
    case 'no-match':
      return (
        <div className="flex flex-col items-center justify-center h-full text-fg-muted font-mono space-y-3 px-4 text-center">
          <FilterX className="w-8 h-8 text-neutral-700" />
          <span>No logs match the current filters.</span>
          <Button
            variant="secondary"
            onClick={onResetFilters}
          >
            Clear filters
          </Button>
        </div>
      );
    case 'first-run':
      return <FirstRunCard syslogPort={syslogPort} syslogTlsPort={syslogTlsPort} onOpenSourcesSettings={onOpenSourcesSettings} />;
    case 'waiting':
      return (
        <div className="flex flex-col items-center justify-center h-full text-fg-muted font-mono space-y-2">
          <Info className="w-8 h-8 text-neutral-700" />
          <span>Waiting for new logs...</span>
        </div>
      );
  }
};
