import React from 'react';
import { ChevronDown, ChevronUp, GripVertical } from 'lucide-react';
import { IconButton } from '../common/Button.tsx';
import { Tooltip } from '../common/Tooltip.tsx';

export interface RuleOrderControlsProps {
  ruleId: number;
  index: number;
  count: number;
  onMove: (index: number, direction: 'up' | 'down') => void;
}

const MOVE_BUTTON_LAYOUT = 'w-8 h-8 sm:w-auto sm:h-auto sm:p-0.5';

/** The move up and down buttons around the drag handle at the start of a rule row. */
export const RuleOrderControls: React.FC<RuleOrderControlsProps> = ({ ruleId, index, count, onMove }) => (
  <div className="flex flex-col items-center gap-2 sm:gap-0.5 shrink-0 pt-0.5 text-fg-subtle">
    <IconButton
      size="sm"
      label={`Move rule ${ruleId} up`}
      title="Move up"
      disabled={index === 0}
      onClick={() => onMove(index, 'up')}
      className={MOVE_BUTTON_LAYOUT}
    >
      <ChevronUp className="w-4 h-4 sm:w-3.5 sm:h-3.5" />
    </IconButton>
    <Tooltip content="Drag to reorder">
      <div
        className="hidden sm:flex cursor-grab active:cursor-grabbing p-0.5 text-fg-subtle hover:text-fg-soft"
      >
        <GripVertical className="w-4 h-4" />
      </div>
    </Tooltip>
    <IconButton
      size="sm"
      label={`Move rule ${ruleId} down`}
      title="Move down"
      disabled={index === count - 1}
      onClick={() => onMove(index, 'down')}
      className={MOVE_BUTTON_LAYOUT}
    >
      <ChevronDown className="w-4 h-4 sm:w-3.5 sm:h-3.5" />
    </IconButton>
  </div>
);
