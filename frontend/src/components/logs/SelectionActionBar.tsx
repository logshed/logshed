import React from 'react';
import { AlertCircle, Download, Sparkles, Trash2 } from 'lucide-react';
import { LogEntry } from '../../types.ts';
import { SELECT_ALL_LIMIT } from './useLogSelection.ts';
import { Button } from '../common/Button.tsx';

interface SelectionActionBarProps {
  selectedLogs: LogEntry[];
  aiEnabled: boolean;
  onDeselectAll: () => void;
  onDelete: () => void;
  onAnalyze: () => void;
  onDownload: () => void;
}

/** The bar under the list while rows are ticked: how many and from which hosts, then the actions. */
export const SelectionActionBar: React.FC<SelectionActionBarProps> = ({
  selectedLogs,
  aiEnabled,
  onDeselectAll,
  onDelete,
  onAnalyze,
  onDownload,
}) => {
  const uniqueHosts = Array.from(new Set(selectedLogs.map((l) => l.source_alias || l.source_ip || 'unknown')));
  const overAiLimit = selectedLogs.length > SELECT_ALL_LIMIT;

  return (
    <div className="bg-surface border-t border-line px-3 sm:px-4 py-2 sm:py-2.5 flex flex-wrap items-center justify-between gap-2 select-none z-20 shadow-2xl">
      <div className="flex items-center gap-2 sm:gap-3 min-w-0">
        <span className="text-xs font-semibold text-fg shrink-0">
          {selectedLogs.length} log{selectedLogs.length === 1 ? '' : 's'} selected
        </span>
        {uniqueHosts.length === 1 ? (
          <span className="text-xs text-fg-muted font-mono truncate">
            Host: <span className="text-accent-400">{uniqueHosts[0]}</span>
          </span>
        ) : (
          <span className="text-xs text-fg-muted font-mono truncate">
            Hosts:{' '}
            <span className="text-accent-400">
              {uniqueHosts.length} hosts ({uniqueHosts.slice(0, 3).join(', ')}
              {uniqueHosts.length > 3 ? '...' : ''})
            </span>
          </span>
        )}
      </div>

      <div className="flex items-center gap-2 shrink-0">
        {aiEnabled && overAiLimit && (
          <span className="text-xs text-warning-400 flex items-center gap-1 font-mono">
            <AlertCircle className="w-3.5 h-3.5 text-warning-400" />
            <span className="hidden sm:inline">Max {SELECT_ALL_LIMIT} logs for AI</span>
          </span>
        )}

        <Button
          variant="secondary"
          onClick={onDeselectAll}
        >
          Deselect All
        </Button>

        <Button onClick={onDownload} icon={<Download className="w-3.5 h-3.5" aria-hidden="true" />}>
          Download ({selectedLogs.length})
        </Button>

        <Button
          variant="danger"
          onClick={onDelete}
          icon={<Trash2 className="w-3.5 h-3.5" />}
        >
          <span>Delete ({selectedLogs.length})</span>
        </Button>

        {aiEnabled && (
          <Button
            variant={overAiLimit ? 'warning' : 'primary'}
            onClick={onAnalyze}
            className="shadow-md"
            icon={<Sparkles className="w-3.5 h-3.5" />}
          >
            <span>Run Analysis ({selectedLogs.length})</span>
          </Button>
        )}
      </div>
    </div>
  );
};
