import React from 'react';

export interface SegmentItem<T extends string> {
  value: T;
  label: string;
  icon?: React.ReactNode;
}

export interface SegmentedControlProps<T extends string> {
  /** Names the group for screen readers ("Console view"). */
  label: string;
  items: SegmentItem<T>[];
  active: T;
  onSelect: (value: T) => void;
  className?: string;
  'data-testid'?: string;
}

/**
 * Two or three views of the same content side by side in a toolbar (Logs / Patterns): a group of
 * toggle buttons, the chosen one filled. For sub-pages of a screen use `Tabs`, and for a choice in
 * a form `SelectDropdown`.
 */
export function SegmentedControl<T extends string>({ label, items, active, onSelect, className, ...rest }: SegmentedControlProps<T>) {
  return (
    <div
      role="group"
      aria-label={label}
      data-testid={rest['data-testid']}
      className={`inline-flex items-center h-7.5 rounded-sm border border-line bg-canvas p-0.5 shrink-0 ${className ?? ''}`}
    >
      {items.map((item) => (
        <button
          key={item.value}
          type="button"
          onClick={() => onSelect(item.value)}
          aria-pressed={active === item.value}
          className={`inline-flex items-center gap-1 h-full px-2 rounded-xs text-xs font-medium transition cursor-pointer focus-visible:outline-2 focus-visible:outline-accent-500 ${
            active === item.value ? 'bg-accent-700 text-on-fill' : 'text-fg-muted hover:text-fg'
          }`}
        >
          {item.icon}
          <span>{item.label}</span>
        </button>
      ))}
    </div>
  );
}
