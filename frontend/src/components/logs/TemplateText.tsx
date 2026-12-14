import React from 'react';
import { Badge } from '../common/Badge.tsx';
import { Tooltip } from '../common/Tooltip.tsx';

const PLACEHOLDER_CHIP =
  'inline-block px-1 mx-0.5 rounded-sm bg-accent-950/70 text-accent-300 border border-accent-800/50 text-[10px] leading-tight align-baseline';

/**
 * Render a Drain template with its `<*>` (one word) and `<**>` (several words) placeholders styled as
 * subtle tinted chips. `chipTooltips={false}` leaves out the `<**>` tooltip, for a template inside an
 * element with a tooltip of its own.
 */
export const TemplateText: React.FC<{ template: string; isOverflow?: boolean; chipTooltips?: boolean }> = ({
  template,
  isOverflow = false,
  chipTooltips = true,
}) => {
  if (isOverflow) {
    return (
      <span className="inline-flex items-center gap-1.5 text-fg-muted italic font-sans">
        <span>Other (ungrouped)</span>
        <Tooltip content="Lines from this app after it reached the 500-pattern cap." tapToOpen={false}>
          <span className="inline-flex">
            <Badge tone="neutral">cap</Badge>
          </span>
        </Tooltip>
      </span>
    );
  }
  const parts = template.split(/(<\*\*>|<\*>)/g);
  return (
    <span className="font-mono text-[11px] leading-snug text-fg group-hover:text-accent-300 transition-colors break-words">
      {parts.map((part, idx) => {
        if (part === '<*>') return <span key={idx} className={PLACEHOLDER_CHIP}>&lt;*&gt;</span>;
        if (part === '<**>') {
          if (!chipTooltips) return <span key={idx} className={PLACEHOLDER_CHIP}>&lt;**&gt;</span>;
          return (
            <Tooltip key={idx} content="Several words: a bracketed name, a quoted value or a file path with spaces in it." tapToOpen={false}>
              <span className={PLACEHOLDER_CHIP}>&lt;**&gt;</span>
            </Tooltip>
          );
        }
        return <React.Fragment key={idx}>{part}</React.Fragment>;
      })}
    </span>
  );
};
