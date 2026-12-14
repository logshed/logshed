import React from 'react';
import { act, fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { Tooltip, placeTooltip } from '../components/common/Tooltip.tsx';
import { HelpTip } from '../components/common/HelpTip.tsx';
import { Card, CardHeader } from '../components/common/Card.tsx';
import { TextField } from '../components/common/Field.tsx';
import { helpText, tooltipOf } from './tooltipQueries.ts';

const box = () => document.querySelector('[data-testid="tooltip"]');
const viewport = { width: 375, height: 800 };

describe('placeTooltip', () => {
  it('puts the box above the element, over its middle', () => {
    const pos = placeTooltip({ top: 400, bottom: 420, left: 150, width: 20 }, { width: 100, height: 30 }, viewport);
    expect(pos).toEqual({ top: 400 - 6 - 30, left: 110, placement: 'top' });
  });

  it('flips below when there is no room above', () => {
    const pos = placeTooltip({ top: 20, bottom: 40, left: 150, width: 20 }, { width: 100, height: 30 }, viewport);
    expect(pos.placement).toBe('bottom');
    expect(pos.top).toBe(46);
  });

  it('keeps 8 px inside the left and right edges of the viewport', () => {
    expect(placeTooltip({ top: 400, bottom: 420, left: 0, width: 20 }, { width: 200, height: 30 }, viewport).left).toBe(8);
    expect(placeTooltip({ top: 400, bottom: 420, left: 360, width: 15 }, { width: 200, height: 30 }, viewport).left).toBe(375 - 8 - 200);
  });
});

describe('Tooltip', () => {
  it('shows at once on mouse hover and hides when the mouse leaves, with no title left', () => {
    render(
      <Tooltip content="Delete this log">
        <button type="button">Delete</button>
      </Tooltip>
    );
    const button = screen.getByRole('button', { name: 'Delete' });
    expect(button).not.toHaveAttribute('title');
    fireEvent.pointerEnter(button, { pointerType: 'mouse' });
    expect(box()).toHaveTextContent('Delete this log');
    // The box is for sighted users; screen readers get the text as the description
    expect(box()).toHaveAttribute('aria-hidden', 'true');
    expect(button).toHaveAccessibleDescription('Delete this log');
    fireEvent.pointerLeave(button, { pointerType: 'mouse' });
    expect(box()).toBeNull();
  });

  it('shows on focus from Tab, not on focus moved by a click or a script, and Esc hides it and still reaches the page', () => {
    const onKeyDown = vi.fn();
    render(
      <div onKeyDown={onKeyDown}>
        <Tooltip content="Search now (Enter)">
          <button type="button" aria-label="Search now">
            <svg />
          </button>
        </Tooltip>
      </div>
    );
    const button = screen.getByRole('button', { name: 'Search now' });
    act(() => button.focus());
    expect(box()).toBeNull();
    act(() => button.blur());

    fireEvent.keyDown(document.body, { key: 'Tab' });
    act(() => button.focus());
    expect(box()).toHaveTextContent('Search now (Enter)');
    // The same Esc goes on to the dialog or dropdown around it, as it did with the browser's title
    fireEvent.keyDown(button, { key: 'Escape' });
    expect(box()).toBeNull();
    expect(onKeyDown).toHaveBeenCalledTimes(1);
    expect(document.activeElement).toBe(button);
  });

  it('does not open on a tap on a control, which runs it, but opens and closes on a tap on plain text', () => {
    const onClick = vi.fn();
    render(
      <>
        <Tooltip content="Edit rule">
          <button type="button" aria-label="Edit rule" onClick={onClick}>
            <svg />
          </button>
        </Tooltip>
        <Tooltip content="Logs LogShed could not queue">
          <span>Lost: 3</span>
        </Tooltip>
      </>
    );
    const button = screen.getByRole('button', { name: 'Edit rule' });
    fireEvent.pointerEnter(button, { pointerType: 'touch' });
    fireEvent.pointerUp(button, { pointerType: 'touch' });
    fireEvent.click(button);
    expect(onClick).toHaveBeenCalled();
    expect(box()).toBeNull();

    const lost = screen.getByText('Lost: 3');
    fireEvent.pointerUp(lost, { pointerType: 'touch' });
    expect(box()).toHaveTextContent('Logs LogShed could not queue');
    fireEvent.pointerDown(document.body, { pointerType: 'touch' });
    expect(box()).toBeNull();
  });

  it('hides on a mouse press on the element itself, so a click or a drag does not carry it along', () => {
    render(
      <Tooltip content="Drag to resize">
        <div role="separator" aria-label="Resize" />
      </Tooltip>
    );
    const handle = screen.getByRole('separator');
    fireEvent.pointerEnter(handle, { pointerType: 'mouse' });
    expect(box()).not.toBeNull();
    fireEvent.pointerDown(handle, { pointerType: 'mouse' });
    expect(box()).toBeNull();
  });

  it('does not name a control whose text a component inside it draws', () => {
    const Name: React.FC<{ value: string }> = ({ value }) => <span>{value}</span>;
    render(
      <Tooltip content="No logs from nas for the selected app">
        <button type="button" onClick={() => {}}>
          <Name value="nas" />
        </button>
      </Tooltip>
    );
    const chip = screen.getByRole('button', { name: 'nas' });
    expect(chip).toHaveAccessibleDescription('No logs from nas for the selected app');
  });

  it('names an icon-only control that has no name of its own, as its title did', () => {
    render(
      <>
        <Tooltip content="Move up">
          <button type="button" onClick={() => {}}>
            <svg />
          </button>
        </Tooltip>
        <Tooltip content="Browse presets">
          <button type="button">
            <svg />
            <span>Presets</span>
          </button>
        </Tooltip>
      </>
    );
    // No name and no text: the tooltip is its name, and not read a second time as its description
    const move = screen.getByRole('button', { name: 'Move up' });
    expect(move).not.toHaveAccessibleDescription();
    // Visible text stays the name; the tooltip describes it
    expect(screen.getByRole('button', { name: 'Presets' })).toHaveAccessibleDescription('Browse presets');
  });

  it('returns its child unchanged when there is no text', () => {
    render(
      <Tooltip content={undefined}>
        <button type="button">Plain</button>
      </Tooltip>
    );
    const button = screen.getByRole('button', { name: 'Plain' });
    fireEvent.pointerEnter(button, { pointerType: 'mouse' });
    expect(box()).toBeNull();
    expect(button).not.toHaveAttribute('aria-describedby');
  });

  it('keeps the same element when its button becomes disabled', () => {
    const { rerender } = render(
      <Tooltip content="Every counter is already 0">
        <button type="button">Reset counters</button>
      </Tooltip>
    );
    const before = screen.getByRole('button', { name: 'Reset counters' });
    rerender(
      <Tooltip content="Every counter is already 0">
        <button type="button" disabled>
          Reset counters
        </button>
      </Tooltip>
    );
    expect(screen.getByRole('button', { name: 'Reset counters' })).toBe(before);
    fireEvent.pointerEnter(before, { pointerType: 'mouse' });
    expect(box()).toHaveTextContent('Every counter is already 0');
  });
});

describe('HelpTip', () => {
  it('is a ? button named after its topic, with the help as its description', () => {
    render(<HelpTip topic="Syslog Host Aliases">Give an address a name.</HelpTip>);
    const button = screen.getByRole('button', { name: 'About Syslog Host Aliases' });
    expect(button).toHaveAccessibleDescription('Give an address a name.');
    expect(screen.queryByText('Give an address a name.')).toBeNull();
  });

  it('a mouse click does not keep it open once the mouse leaves', () => {
    render(<HelpTip topic="Backups">Archives beside the database.</HelpTip>);
    const button = screen.getByRole('button', { name: 'About Backups' });
    fireEvent.pointerEnter(button, { pointerType: 'mouse' });
    expect(box()).toHaveTextContent('Archives beside the database.');
    fireEvent.pointerDown(button, { pointerType: 'mouse' });
    fireEvent.click(button, { detail: 1 });
    fireEvent.pointerLeave(button, { pointerType: 'mouse' });
    expect(box()).toBeNull();
  });

  it('Enter keeps it open; a second Enter, a press elsewhere or Esc closes it', () => {
    render(<HelpTip topic="Backups">Archives beside the database.</HelpTip>);
    const button = screen.getByRole('button', { name: 'About Backups' });
    // A click with detail 0 is Enter or Space on the button
    fireEvent.click(button);
    expect(box()).not.toBeNull();
    fireEvent.click(button);
    expect(box()).toBeNull();

    fireEvent.click(button);
    fireEvent.pointerDown(document.body, { pointerType: 'touch' });
    expect(box()).toBeNull();

    fireEvent.click(button);
    fireEvent.keyDown(button, { key: 'Escape' });
    expect(box()).toBeNull();
  });

  it('a press that closes pinned help does not also click what is under it, and a scroll is not held back', () => {
    const onRowClick = vi.fn();
    render(
      <div>
        <HelpTip topic="Backups">Archives beside the database.</HelpTip>
        <button type="button" onClick={onRowClick}>Row</button>
      </div>
    );
    const button = screen.getByRole('button', { name: 'About Backups' });
    const row = screen.getByRole('button', { name: 'Row' });
    // Nothing covers the page while the help is open, so a finger on it can scroll the page
    fireEvent.click(button);
    expect(document.querySelectorAll('.fixed.inset-0')).toHaveLength(0);

    // A tap away closes the help and its click goes no further
    fireEvent.pointerDown(row, { pointerType: 'touch' });
    expect(box()).toBeNull();
    fireEvent.pointerUp(row, { pointerType: 'touch' });
    fireEvent.click(row);
    expect(onRowClick).not.toHaveBeenCalled();
    // The next tap is the user's own
    fireEvent.click(row);
    expect(onRowClick).toHaveBeenCalledTimes(1);

    // A press that became a scroll sends no click: the tap after it works
    fireEvent.click(button);
    fireEvent.pointerDown(row, { pointerType: 'touch' });
    fireEvent.pointerCancel(row, { pointerType: 'touch' });
    fireEvent.click(row);
    expect(onRowClick).toHaveBeenCalledTimes(2);
  });

  it('Esc closes help opened on purpose and stops there, but lets help shown by pointing pass Esc on', () => {
    const onKeyDown = vi.fn();
    render(
      <div onKeyDown={onKeyDown}>
        <HelpTip topic="Backups">Archives beside the database.</HelpTip>
      </div>
    );
    const button = screen.getByRole('button', { name: 'About Backups' });
    fireEvent.click(button);
    fireEvent.keyDown(button, { key: 'Escape' });
    expect(box()).toBeNull();
    expect(onKeyDown).not.toHaveBeenCalled();

    fireEvent.pointerEnter(button, { pointerType: 'mouse' });
    fireEvent.keyDown(button, { key: 'Escape' });
    expect(box()).toBeNull();
    expect(onKeyDown).toHaveBeenCalledTimes(1);
  });

  it('is named after the label text without its required mark', () => {
    render(<TextField label={<>Host Alias <span>*</span></>} help="The name its logs show." />);
    expect(screen.getByRole('button', { name: 'About Host Alias' })).toBeInTheDocument();
  });

  it('opens on a tap on a touch screen, which has no hover', () => {
    render(<HelpTip topic="Retention">Cleanup runs daily.</HelpTip>);
    const button = screen.getByRole('button', { name: 'About Retention' });
    fireEvent.pointerEnter(button, { pointerType: 'touch' });
    expect(box()).toBeNull();
    fireEvent.click(button);
    expect(box()).toHaveTextContent('Cleanup runs daily.');
  });

  it('sits beside a card title and a field label, outside the heading and the label', () => {
    render(
      <Card>
        <CardHeader title="Log Files" help="One file per UTC day." />
        <TextField label="Public Instance URL" help="Used in alert links." />
      </Card>
    );
    expect(screen.getByRole('heading', { name: 'Log Files' })).toBeInTheDocument();
    expect(helpText('Log Files')).toBe('One file per UTC day.');
    expect(screen.getByLabelText('Public Instance URL')).toBeInTheDocument();
    expect(helpText('Public Instance URL')).toBe('Used in alert links.');
    expect(tooltipOf(screen.getByRole('button', { name: 'About Public Instance URL' }))).toBe('Used in alert links.');
  });
});
