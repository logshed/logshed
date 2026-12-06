import React from 'react';
import { ChevronDown, ChevronUp, GripVertical } from 'lucide-react';
import { Tooltip } from '../common/Tooltip.tsx';

export interface RuleOrderControlsProps {
  ruleId: number;
  index: number;
  count: number;
  onMove: (index: number, direction: 'up' | 'down') => void;
}

const MOVE_BUTTON_CLASS =
  'w-8 h-8 sm:w-auto sm:h-auto sm:p-0.5 flex items-center justify-center rounded-md sm:rounded-sm text-fg-subtle hover:text-fg active:bg-raised disabled:opacity-20 disabled:hover:text-fg-subtle transition cursor-pointer disabled:cursor-not-allowed';

/** The move up and down buttons around the drag handle at the start of a rule row. */
export const RuleOrderControls: React.FC<RuleOrderControlsProps> = ({ ruleId, index, count, onMove }) => (
  <div className="flex flex-col items-center gap-2 sm:gap-0.5 shrink-0 pt-0.5 text-fg-subtle">
    <Tooltip content="Move up">
      <button
        type="button"
        onClick={() => onMove(index, 'up')}
        disabled={index === 0}
        aria-label={`Move rule ${ruleId} up`}
        className={MOVE_BUTTON_CLASS}
      >
        <ChevronUp className="w-4 h-4 sm:w-3.5 sm:h-3.5" />
      </button>
    </Tooltip>
    <Tooltip content="Drag to reorder">
      <div
        className="hidden sm:flex cursor-grab active:cursor-grabbing p-0.5 text-fg-subtle hover:text-fg-soft"
      >
        <GripVertical className="w-4 h-4" />
      </div>
    </Tooltip>
    <Tooltip content="Move down">
      <button
        type="button"
        onClick={() => onMove(index, 'down')}
        disabled={index === count - 1}
        aria-label={`Move rule ${ruleId} down`}
        className={MOVE_BUTTON_CLASS}
      >
        <ChevronDown className="w-4 h-4 sm:w-3.5 sm:h-3.5" />
      </button>
    </Tooltip>
  </div>
);
