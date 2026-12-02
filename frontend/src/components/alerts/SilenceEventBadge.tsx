import React from 'react';
import { CheckCircle2, Hourglass } from 'lucide-react';
import { AlertHistoryItem } from '../../types.ts';

/** "2 sources" for a quiet-source rule's row (its count is of sources, not logs). */
export function silenceCountLabel(item: Pick<AlertHistoryItem, 'trigger_count'>): string {
  return `${item.trigger_count} source${item.trigger_count === 1 ? '' : 's'}`;
}

/** The type badge of a quiet-source rule's history row: sources went quiet, or send logs again. */
export const SilenceEventBadge: React.FC<{ event: 'silence' | 'recovery' }> = ({ event }) =>
  event === 'silence' ? (
    <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-medium text-warning-400 bg-warning-950/60 border border-warning-800/60 shrink-0">
      <Hourglass className="w-2.5 h-2.5 shrink-0" />
      Quiet Source
    </span>
  ) : (
    <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded-sm text-[10px] font-medium text-success-400 bg-success-950/60 border border-success-800/60 shrink-0">
      <CheckCircle2 className="w-2.5 h-2.5 shrink-0" />
      Logs Again
    </span>
  );
