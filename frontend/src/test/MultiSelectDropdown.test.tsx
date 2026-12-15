import { useState } from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { describe, it, expect } from 'vitest';
import { MultiSelectDropdown } from '../components/common/MultiSelectDropdown.tsx';

const APPS = ['filterlog', 'nginx', 'nginx-proxy', 'sshd'];

function Harness({
  initial = [],
  allowCustomInput = true,
  singleSelect = false,
}: {
  initial?: string[];
  allowCustomInput?: boolean;
  singleSelect?: boolean;
}) {
  const [selected, setSelected] = useState<string[]>(initial);
  return (
    <>
      <MultiSelectDropdown
        label="Apps"
        options={APPS}
        selected={selected}
        onChange={setSelected}
        allowCustomInput={allowCustomInput}
        singleSelect={singleSelect}
      />
      <output data-testid="selected">{selected.join(',')}</output>
    </>
  );
}

const open = () => fireEvent.click(screen.getByRole('button', { name: /^Apps/ }));
const search = () => screen.queryByPlaceholderText('Search or add apps...');
const typeAndEnter = (text: string) => {
  fireEvent.change(search()!, { target: { value: text } });
  fireEvent.keyDown(search()!, { key: 'Enter' });
};
const selected = () => screen.getByTestId('selected').textContent;

describe('MultiSelectDropdown: Enter in the search box', () => {
  it('ticks the option whose whole name was typed, clears the search and keeps the list open', () => {
    render(<Harness />);
    open();
    typeAndEnter('FilterLog');
    expect(selected()).toBe('filterlog');
    expect(search()).toHaveValue('');
    // Open for the next pick
    typeAndEnter('sshd');
    expect(selected()).toBe('filterlog,sshd');
  });

  it('ticks the only option a partly typed name leaves, rather than adding the typed text', () => {
    render(<Harness />);
    open();
    typeAndEnter('filterl');
    expect(selected()).toBe('filterlog');
  });

  it('ticks the exact name even when a longer name also matches', () => {
    render(<Harness />);
    open();
    typeAndEnter('nginx');
    expect(selected()).toBe('nginx');
  });

  it('adds typed text that no option matches as a new value', () => {
    render(<Harness />);
    open();
    typeAndEnter('cron*');
    expect(selected()).toBe('cron*');
  });

  it('adds the typed text, as before, when it matches more than one option', () => {
    render(<Harness />);
    open();
    typeAndEnter('ngin');
    expect(selected()).toBe('ngin');
  });

  it('leaves an option that is already ticked ticked', () => {
    render(<Harness initial={['filterlog']} />);
    open();
    typeAndEnter('filterl');
    expect(selected()).toBe('filterlog');
    expect(search()).toHaveValue('');
  });

  it('ticks the only match in a list that takes no typed values, and does nothing when none match', () => {
    render(<Harness allowCustomInput={false} />);
    open();
    typeAndEnter('ssh');
    expect(selected()).toBe('sshd');
    typeAndEnter('cron');
    expect(selected()).toBe('sshd');
  });

  it('picks the only match in a one-value list and closes it', () => {
    render(<Harness singleSelect />);
    open();
    typeAndEnter('filt');
    expect(selected()).toBe('filterlog');
    expect(search()).toBeNull();
  });

  it('keeps the (+N) overflow count in a non-shrinking span so long first names do not clip it', () => {
    render(<Harness initial={['changedetection.io', 'nginx']} />);
    const trigger = screen.getByRole('button', { name: /Apps:.*changedetection\.io \(\+1\)/ });
    const countSpan = trigger.querySelector('span.shrink-0:last-child');
    expect(countSpan?.textContent?.trim()).toBe('(+1)');
    const nameSpan = trigger.querySelector('span.text-ellipsis');
    expect(nameSpan?.textContent).toBe('changedetection.io');
  });
});

describe('MultiSelectDropdown: trigger focus', () => {
  const ringOnlyOnKeyboardFocus = (button: HTMLElement) => {
    const classes = button.className.split(/\s+/);
    expect(classes).toEqual(expect.arrayContaining(['focus-visible:border-accent-500', 'focus-visible:ring-1', 'focus-visible:ring-accent-500/20']));
    expect(classes.filter((c) => c.startsWith('focus:') && c !== 'focus:outline-hidden')).toEqual([]);
  };

  it('marks only keyboard focus on the filter and form triggers, so a mouse pick leaves no bright border behind', () => {
    render(<Harness />);
    ringOnlyOnKeyboardFocus(screen.getByRole('button', { name: /^Apps/ }));
    render(
      <>
        <span id="src-label">Sources</span>
        <MultiSelectDropdown variant="form" labelledBy="src-label" label="Sources" options={APPS} selected={[]} onChange={() => {}} />
      </>,
    );
    ringOnlyOnKeyboardFocus(screen.getByRole('button', { name: /^Sources/ }));
  });
});
