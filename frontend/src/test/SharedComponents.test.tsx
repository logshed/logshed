import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { Button, IconButton, buttonClass } from '../components/common/Button.tsx';
import { Checkbox, Field, TextArea, TextField } from '../components/common/Field.tsx';
import { Tabs, TabsLayout } from '../components/common/Tabs.tsx';
import { TableHead } from '../components/common/Table.tsx';
import { Card, CardHeader } from '../components/common/Card.tsx';
import { Badge } from '../components/common/Badge.tsx';
import { tooltipOf } from './tooltipQueries.ts';

describe('Button', () => {
  it('is a plain button by default, so it never submits a form by accident', () => {
    const onSubmit = vi.fn((e: React.FormEvent) => e.preventDefault());
    render(
      <form onSubmit={onSubmit}>
        <Button>Cancel</Button>
        <Button type="submit" variant="primary">Save</Button>
      </form>
    );
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(onSubmit).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    expect(onSubmit).toHaveBeenCalledTimes(1);
  });

  it('draws each variant one way, with 4 px corners and a border on every variant', () => {
    for (const variant of ['primary', 'secondary', 'danger', 'danger-soft', 'soft', 'ghost'] as const) {
      const look = buttonClass(variant);
      expect(look).toContain('rounded-sm');
      expect(look).toMatch(/(^| )border( |$)/);
    }
    expect(buttonClass('primary')).toContain('bg-accent-700');
    expect(buttonClass('danger')).toContain('bg-danger-600');
  });

  it('keeps a label on one line unless asked to wrap, since a class added later cannot undo it', () => {
    expect(buttonClass('primary').split(' ')).toContain('whitespace-nowrap');
    const wrapping = buttonClass('primary', 'md', true).split(' ');
    expect(wrapping).toContain('whitespace-normal');
    expect(wrapping).not.toContain('whitespace-nowrap');
  });

  it('puts the icon before the label and adds layout classes after the look', () => {
    render(
      <Button icon={<svg data-testid="icon" />} className="w-full">
        Add
      </Button>
    );
    const button = screen.getByRole('button', { name: 'Add' });
    expect(button.firstElementChild).toBe(screen.getByTestId('icon'));
    expect(button.className.endsWith(' w-full')).toBe(true);
  });
});

describe('IconButton', () => {
  it('is named by its label, which is also its tooltip unless a title is given', () => {
    render(
      <>
        <IconButton label="Delete rule">
          <svg />
        </IconButton>
        <IconButton label="Close" title="Close (Esc)">
          <svg />
        </IconButton>
      </>
    );
    expect(tooltipOf(screen.getByRole('button', { name: 'Delete rule' }))).toBe('Delete rule');
    expect(tooltipOf(screen.getByRole('button', { name: 'Close' }))).toBe('Close (Esc)');
  });
});

describe('Field and text boxes', () => {
  it('labels the box and announces its hint', () => {
    render(<TextField label="Public URL" hint="Used in notification links." id="url" />);
    const box = screen.getByLabelText('Public URL');
    expect(box).toHaveAttribute('id', 'url');
    expect(box).toHaveAccessibleDescription('Used in notification links.');
    expect(box).not.toHaveAttribute('aria-invalid');
  });

  it('shows an error in place of the hint and marks the box invalid', () => {
    render(<TextArea label="Pattern" hint="A regular expression." error="Not a valid pattern" />);
    const box = screen.getByLabelText('Pattern');
    expect(box).toHaveAttribute('aria-invalid', 'true');
    expect(box).toHaveAccessibleDescription('Not a valid pattern');
    expect(screen.queryByText('A regular expression.')).toBeNull();
    expect(box.className).toContain('border-danger-600');
  });

  it('makes an id when none is given, and gives a dropdown the label id', () => {
    render(
      <Field label="Provider">
        {({ id, labelId }) => <button id={id} aria-labelledby={labelId} type="button">OpenAI</button>}
      </Field>
    );
    expect(screen.getByRole('button', { name: 'Provider' })).toHaveAttribute('id');
  });

  it('renders a bare box, named by aria-label, when there is no label', () => {
    render(<TextField aria-label="Search" mono className="min-w-0" />);
    const box = screen.getByRole('textbox', { name: 'Search' });
    expect(box.className).toContain('font-mono');
    expect(box.className).toContain('min-w-0');
  });
});

describe('Checkbox', () => {
  it('toggles from its whole label line and is ticked in the accent colour', () => {
    const onChange = vi.fn();
    render(<Checkbox label="Check for new versions" checked={false} onChange={onChange} />);
    fireEvent.click(screen.getByText('Check for new versions'));
    expect(onChange).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('checkbox', { name: 'Check for new versions' }).className).toContain('accent-accent-600');
  });
});

describe('Tabs', () => {
  it('is a named navigation bar that marks the shown tab and reports clicks', () => {
    const onSelect = vi.fn();
    render(
      <Tabs
        label="Settings sections"
        active="app"
        onSelect={onSelect}
        items={[
          { id: 'app', label: 'Application', icon: <svg /> },
          { id: 'advanced', label: 'Advanced', icon: <svg />, extra: <span>3</span> },
        ]}
      />
    );
    const nav = screen.getByRole('navigation', { name: 'Settings sections' });
    expect(nav).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Application' })).toHaveAttribute('aria-current', 'page');
    const advanced = screen.getByRole('button', { name: /^Advanced/ });
    expect(advanced).not.toHaveAttribute('aria-current');
    fireEvent.click(advanced);
    expect(onSelect).toHaveBeenCalledWith('advanced');
  });

  it('heads each group once, before its first tab, shown in the wide rail only', () => {
    render(
      <Tabs
        label="Rules & Operations sections"
        active="history"
        onSelect={vi.fn()}
        items={[
          { id: 'rules', group: 'Rules', label: 'Alert Rules', icon: <svg /> },
          { id: 'drop', group: 'Rules', label: 'Drop Rules', icon: <svg /> },
          { id: 'maintenance', group: 'Operations', label: 'Maintenance', icon: <svg /> },
          { id: 'history', group: 'Operations', label: 'History', icon: <svg /> },
        ]}
      />
    );
    const nav = screen.getByRole('navigation', { name: 'Rules & Operations sections' });
    expect(Array.from(nav.children).map((child) => child.textContent)).toEqual([
      'Rules',
      'Alert Rules',
      'Drop Rules',
      'Operations',
      'Maintenance',
      'History',
    ]);
    const heading = screen.getByText('Operations');
    expect(heading.className).toContain('hidden');
    expect(heading.className).toContain('xl:block');
    expect(screen.getByText('Rules').className).not.toContain('xl:mt-4');
    expect(heading.className).toContain('xl:mt-4');
    expect(screen.getByRole('button', { name: 'History' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getAllByRole('button')).toHaveLength(4);
  });

  it('shows the short label and no count on a phone, keeping the full label as the name', () => {
    render(
      <Tabs
        label="Rules & Operations sections"
        active="rules"
        onSelect={vi.fn()}
        items={[
          { id: 'rules', label: 'Alert Rules', shortLabel: 'Alerts', icon: <svg />, extra: <span>2/3</span> },
          { id: 'maintenance', label: 'Maintenance', shortLabel: 'Maint.', icon: <svg /> },
          { id: 'history', label: 'History', icon: <svg /> },
          { id: 'severity', label: 'Severity', shortLabel: 'Severity', icon: <svg /> },
        ]}
      />
    );
    const nav = screen.getByRole('navigation', { name: 'Rules & Operations sections' });
    // One equal column per tab below 768 px, a row of pills from 768 px.
    expect(nav.className).toMatch(/(^| )grid( |$)/);
    expect(nav.className).toContain('max-md:grid-cols-4');
    expect(nav.className).toContain('md:flex');
    expect(nav.className).not.toMatch(/(^| )(max-)?sm:/);

    // The short label is shown below 768 px only and hidden from screen readers; the full label is the name.
    const alerts = screen.getByRole('button', { name: /^Alert Rules/ });
    const short = within(alerts).getByText('Alerts');
    expect(short).toHaveAttribute('aria-hidden', 'true');
    expect(short.className).toContain('md:hidden');
    expect(within(alerts).getByText('Alert Rules').className).toContain('max-md:sr-only');
    expect(screen.getByRole('button', { name: 'Maintenance' })).toBeInTheDocument();

    // The count is hidden below 768 px and laid out as before from 768 px.
    const count = within(alerts).getByText('2/3').parentElement!;
    expect(count.className).toContain('max-md:hidden');
    expect(count.className).toContain('md:contents');

    // Without a short label, or with the same word, the label is shown once at every width.
    for (const name of ['History', 'Severity']) {
      const button = screen.getByRole('button', { name });
      expect(button.textContent).toBe(name);
      expect(within(button).getByText(name).className).not.toContain('sr-only');
    }
  });
});

describe('Tabs scroll position', () => {
  it('brings the page back to the top when another tab is shown, and leaves it alone otherwise', () => {
    const items = [
      { id: 'overview', label: 'Overview', icon: <svg /> },
      { id: 'insights', label: 'Insights', icon: <svg /> },
    ];
    const { container, rerender } = render(
      <main>
        <Tabs label="Storage sections" active="insights" onSelect={vi.fn()} items={items} />
      </main>
    );
    const main = container.querySelector('main') as HTMLElement;
    main.scrollTop = 800;
    rerender(
      <main>
        <Tabs label="Storage sections" active="insights" onSelect={vi.fn()} items={items} />
      </main>
    );
    expect(main.scrollTop).toBe(800);
    rerender(
      <main>
        <Tabs label="Storage sections" active="overview" onSelect={vi.fn()} items={items} />
      </main>
    );
    expect(main.scrollTop).toBe(0);
  });
});

describe('TabsLayout', () => {
  it('shows the heading first, then the banner, tabs and content, with the heading and tabs in one box, and leaves out an empty banner', () => {
    const { container, rerender } = render(
      <TabsLayout title={<h2>Storage</h2>} nav={<nav aria-label="Sections" />} notice={<p>Could not save</p>}>
        <p>Content</p>
      </TabsLayout>
    );
    const layout = container.firstElementChild as HTMLElement;
    expect(Array.from(layout.children).map((child) => child.textContent)).toEqual(['Could not save', 'Storage', 'Content']);
    // Below 1280 px the boxes around the heading and tabs vanish and the heading is ordered before the banner
    const rail = layout.children[1].firstElementChild as HTMLElement;
    expect(layout.children[1].className).toContain('contents');
    expect(rail.className).toContain('contents');
    expect(rail.className).toContain('xl:tabs-stick:sticky');
    expect(rail.firstElementChild!.className).toContain('max-xl:-order-1');
    expect(rail.querySelector('nav')).not.toBeNull();
    expect(layout.children[2].className).toContain('xl:row-start-2');

    rerender(
      <TabsLayout title={<h2>Storage</h2>} nav={<nav aria-label="Sections" />} notice={null}>
        <p>Content</p>
      </TabsLayout>
    );
    expect(layout.children).toHaveLength(2);
    // With no banner the content starts level with the heading
    expect(layout.children[1].className).toContain('xl:row-start-1');
    expect(layout.children[1].className).toContain('xl:row-span-2');
  });
});

describe('TableHead, Card and Badge', () => {
  it('heads every column as a column header in the shared style', () => {
    render(
      <table>
        <TableHead columns={[{ label: 'Name' }, { label: 'Actions', align: 'right' }]} />
      </table>
    );
    const headers = screen.getAllByRole('columnheader');
    expect(headers).toHaveLength(2);
    expect(headers[0]).toHaveAttribute('scope', 'col');
    expect(headers[0].className).toContain('text-left');
    expect(headers[1].className).toContain('text-right');
    expect(headers[0].parentElement!.className).toContain('uppercase');
  });

  it('gives a card a heading at the level asked for, its description and its actions', () => {
    render(
      <Card aria-label="About">
        <CardHeader title="About LogShed" as="h2" description="Version and links" actions={<Badge>v1.4.0</Badge>} />
      </Card>
    );
    expect(screen.getByRole('heading', { level: 2, name: 'About LogShed' })).toBeInTheDocument();
    expect(screen.getByText('Version and links')).toBeInTheDocument();
    expect(screen.getByText('v1.4.0').className).toContain('rounded-sm');
  });
});
