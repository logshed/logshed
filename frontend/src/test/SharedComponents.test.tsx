import { fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { Button, IconButton, buttonClass } from '../components/common/Button.tsx';
import { Checkbox, Field, TextArea, TextField } from '../components/common/Field.tsx';
import { Tabs, TabsLayout } from '../components/common/Tabs.tsx';
import {
  MobileBottomDock,
  MobileDockProvider,
  buildConnectedDockPath,
} from '../components/common/MobileBottomDock.tsx';
import { TableHead } from '../components/common/Table.tsx';
import { Card, CardHeader } from '../components/common/Card.tsx';
import { Badge } from '../components/common/Badge.tsx';
import { tooltipOf } from './tooltipQueries.ts';

function mockViewport(queries: Record<string, boolean>) {
  vi.spyOn(window, 'matchMedia').mockImplementation((query: string) => ({
    matches: Boolean(queries[query]),
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }));
}

function mockMobileViewport(matches: boolean) {
  mockViewport({ '(max-width: 767px)': matches });
}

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
  afterEach(() => {
    vi.restoreAllMocks();
  });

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

  it('portals text-only sub-tabs into the connected mobile bottom dock below 768 px without icons or counts', () => {
    mockMobileViewport(true);
    const onSelect = vi.fn();
    render(
      <MobileDockProvider>
        <MobileBottomDock activeTab="rules" onTabChange={vi.fn()} />
        <main>
          <TabsLayout
            title={<h2>Rules & Operations</h2>}
            nav={
              <Tabs
                label="Rules & Operations sections"
                active="rules"
                onSelect={onSelect}
                items={[
                  { id: 'rules', group: 'Rules', label: 'Alert Rules', shortLabel: 'Alerts', icon: <svg data-testid="tab-icon" />, extra: <span>2/3</span> },
                  { id: 'drop', group: 'Rules', label: 'Drop Rules', shortLabel: 'Drop', icon: <svg data-testid="tab-icon" /> },
                  { id: 'severity', group: 'Rules', label: 'Severity Rules', shortLabel: 'Severity', icon: <svg data-testid="tab-icon" /> },
                  { id: 'maintenance', group: 'Operations', label: 'Maintenance', shortLabel: 'Maint.', icon: <svg data-testid="tab-icon" />, extra: <span>Active</span> },
                  { id: 'history', group: 'Operations', label: 'History', icon: <svg data-testid="tab-icon" /> },
                ]}
              />
            }
          >
            <p>Rules content</p>
          </TabsLayout>
        </main>
      </MobileDockProvider>
    );

    const dock = screen.getByTestId('mobile-bottom-dock');
    expect(dock).toHaveAttribute('data-connected', 'true');

    // Sub-tabs are inside the bottom dock, not inside <main> or nested in Mobile navigation.
    const sectionsNav = screen.getByRole('navigation', { name: 'Rules & Operations sections' });
    const mobileNav = screen.getByRole('navigation', { name: 'Mobile navigation' });
    expect(dock).toContainElement(sectionsNav);
    expect(mobileNav).not.toContainElement(sectionsNav);
    expect(document.querySelector('main')).not.toContainElement(sectionsNav);
    expect(sectionsNav.className).toContain('grid-cols-5');

    // Pure text-only labels: no icons, counts, badges, or group headings in the phone shelf.
    expect(within(sectionsNav).queryByTestId('tab-icon')).toBeNull();
    expect(within(sectionsNav).queryByText('2/3')).toBeNull();
    expect(within(sectionsNav).queryByText('Active')).toBeNull();
    expect(within(sectionsNav).queryByText('Operations')).toBeNull();

    // Short label is shown visually while the full label stays the accessible name.
    const alerts = within(sectionsNav).getByRole('button', { name: 'Alert Rules' });
    expect(alerts).toHaveAttribute('aria-current', 'page');
    expect(alerts.className).toContain('min-h-10');
    expect(within(alerts).getByText('Alerts')).toHaveAttribute('aria-hidden', 'true');
    expect(within(alerts).getByText('Alert Rules').className).toContain('sr-only');

    const maint = within(sectionsNav).getByRole('button', { name: 'Maintenance' });
    expect(maint).not.toHaveAttribute('aria-current');
    fireEvent.click(maint);
    expect(onSelect).toHaveBeenCalledWith('maintenance');
  });

  it('stretches 2-tab Storage shelves edge-to-edge and falls back to horizontal scroll above 5 tabs on a phone', () => {
    mockMobileViewport(true);
    const { rerender } = render(
      <Tabs
        label="Storage sections"
        active="overview"
        onSelect={vi.fn()}
        items={[
          { id: 'overview', label: 'Overview', icon: <svg /> },
          { id: 'insights', label: 'Insights', icon: <svg /> },
        ]}
      />
    );
    const twoTabNav = screen.getByRole('navigation', { name: 'Storage sections' });
    expect(twoTabNav.className).toContain('grid-cols-2');
    expect(twoTabNav.className).toContain('w-full');
    expect(twoTabNav.className).not.toContain('mx-auto');
    expect(twoTabNav.className).not.toContain('max-w-');

    rerender(
      <Tabs
        label="Many sections"
        active="a"
        onSelect={vi.fn()}
        items={[
          { id: 'a', label: 'One', icon: <svg /> },
          { id: 'b', label: 'Two', icon: <svg /> },
          { id: 'c', label: 'Three', icon: <svg /> },
          { id: 'd', label: 'Four', icon: <svg /> },
          { id: 'e', label: 'Five', icon: <svg /> },
          { id: 'f', label: 'Six', icon: <svg /> },
        ]}
      />
    );
    const scrollNav = screen.getByRole('navigation', { name: 'Many sections' });
    expect(scrollNav.className).toContain('overflow-x-auto');
    expect(within(scrollNav).getByRole('button', { name: 'One' }).className).toContain('shrink-0');
  });

  it('keeps Console on a single-row bottom bar with matching outline styling', () => {
    mockMobileViewport(true);
    const onTabChange = vi.fn();
    render(
      <MobileDockProvider>
        <MobileBottomDock activeTab="stream" onTabChange={onTabChange} />
      </MobileDockProvider>
    );

    const dock = screen.getByTestId('mobile-bottom-dock');
    expect(dock).toHaveAttribute('data-connected', 'false');
    expect(screen.queryByTestId('mobile-dock-silhouette')).toBeNull();

    const consoleBtn = screen.getByRole('button', { name: 'Console' });
    expect(consoleBtn.className).toContain('bg-dock-fill');
    expect(consoleBtn.className).toContain('border-dock-stroke');
    const operationsBtn = screen.getByRole('button', { name: 'Operations' });
    expect(operationsBtn.className).not.toContain('bg-dock-fill');
    expect(operationsBtn.querySelector('svg.lucide-workflow')).toBeTruthy();

    fireEvent.click(operationsBtn);
    expect(onTabChange).toHaveBeenCalledWith('rules');
  });
});

describe('buildConnectedDockPath', () => {
  it('draws concave fillets on both sides for middle columns and a straight edge on outer columns', () => {
    const middle = buildConnectedDockPath({
      width: 344,
      height: 96,
      shelfBottom: 48,
      tabLeft: 86,
      tabRight: 172,
      flushLeft: false,
      flushRight: false,
    });
    expect(middle.startsWith('M ')).toBe(true);
    expect(middle.endsWith(' Z')).toBe(true);
    // Two concave fillet arcs (sweep flag 0) connect the upper shelf to the middle tab.
    expect(middle.match(/A [\d.]+ [\d.]+ 0 0 0 /g)).toHaveLength(2);

    const rightEdge = buildConnectedDockPath({
      width: 344,
      height: 96,
      shelfBottom: 48,
      tabLeft: 258,
      tabRight: 344,
      flushLeft: false,
      flushRight: true,
    });
    // Only the left side has a concave fillet; the right side runs straight down with no notch.
    expect(rightEdge.match(/A [\d.]+ [\d.]+ 0 0 0 /g)).toHaveLength(1);
    expect(rightEdge).toContain('V 85.5');

    const leftEdge = buildConnectedDockPath({
      width: 344,
      height: 96,
      shelfBottom: 48,
      tabLeft: 0,
      tabRight: 86,
      flushLeft: true,
      flushRight: false,
    });
    expect(leftEdge.match(/A [\d.]+ [\d.]+ 0 0 0 /g)).toHaveLength(1);

    expect(
      buildConnectedDockPath({
        width: 0,
        height: 0,
        shelfBottom: 0,
        tabLeft: 0,
        tabRight: 0,
        flushLeft: false,
        flushRight: false,
      })
    ).toBe('');
  });
});

describe('Tabs scroll position', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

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

  it('resets main.scrollTop to 0 when switching sub-tabs from the portalled mobile bottom dock', () => {
    mockMobileViewport(true);
    const items = [
      { id: 'overview', label: 'Overview', icon: <svg /> },
      { id: 'insights', label: 'Insights', icon: <svg /> },
    ];
    const renderTree = (active: 'overview' | 'insights') => (
      <MobileDockProvider>
        <MobileBottomDock activeTab="storage" onTabChange={vi.fn()} />
        <main>
          <Tabs label="Storage sections" active={active} onSelect={vi.fn()} items={items} />
        </main>
      </MobileDockProvider>
    );

    const { container, rerender } = render(renderTree('insights'));
    const main = container.querySelector('main') as HTMLElement;
    main.scrollTop = 640;

    rerender(renderTree('insights'));
    expect(main.scrollTop).toBe(640);

    rerender(renderTree('overview'));
    expect(main.scrollTop).toBe(0);
  });
});

describe('TabsLayout', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('shows breadcrumb heading below 1280 px and plain-text sub-tab heading above desktop content from 1280 px', () => {
    const props = {
      icon: <svg data-testid="section-icon" />,
      breadcrumbParent: 'Operations',
      activeLabel: 'Maintenance',
      title: (
        <h2>
          <svg data-testid="rail-icon" />
          <span>Rules & Operations</span>
        </h2>
      ),
      nav: <nav aria-label="Sections" />,
    };

    const { unmount } = render(
      <TabsLayout {...props}>
        <p>Content</p>
      </TabsLayout>
    );
    const mobileHeading = screen.getByRole('heading', { level: 2, name: 'Operations / Maintenance' });
    expect(mobileHeading).toBeInTheDocument();
    expect(within(mobileHeading).getByTestId('section-icon')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 2, name: 'Rules & Operations' })).toBeNull();
    unmount();

    mockViewport({ '(min-width: 1280px)': true });
    render(
      <TabsLayout {...props}>
        <p>Content</p>
      </TabsLayout>
    );
    expect(screen.getByRole('heading', { level: 2, name: 'Rules & Operations' })).toBeInTheDocument();
    const desktopSubHeading = screen.getByRole('heading', { level: 2, name: 'Maintenance' });
    expect(desktopSubHeading).toBeInTheDocument();
    // Plain text on desktop: no duplicated icon in the content heading.
    expect(desktopSubHeading.querySelector('svg')).toBeNull();
  });

  it('keeps the desktop sub-tab heading in row 1 aligned with the rail heading when a notice banner is shown', () => {
    mockViewport({ '(min-width: 1280px)': true });
    const { container } = render(
      <TabsLayout
        title={<h2>Rules & Operations</h2>}
        nav={<nav aria-label="Sections" />}
        activeLabel="Alert Rules"
        breadcrumbParent="Rules"
        notice={<p role="status">Rule saved</p>}
      >
        <p>Content</p>
      </TabsLayout>
    );
    const layout = container.firstElementChild as HTMLElement;
    const noticeBox = screen.getByRole('status').parentElement as HTMLElement;
    const railCol = layout.children[1] as HTMLElement;
    const subHeading = screen.getByRole('heading', { level: 2, name: 'Alert Rules' });
    const contentCol = screen.getByText('Content').parentElement!.parentElement as HTMLElement;

    expect(railCol.className).toContain('xl:row-span-3');
    expect(subHeading.className).toContain('xl:col-start-2');
    expect(subHeading.className).toContain('xl:row-start-1');
    expect(noticeBox.className).toContain('xl:col-start-2');
    expect(noticeBox.className).toContain('xl:row-start-2');
    expect(contentCol.className).toContain('xl:row-start-3');
  });

  it('uses tight mobile gap-3 md:gap-8 spacing, orders heading first, and leaves out an empty banner', () => {
    const { container, rerender } = render(
      <TabsLayout title={<h2>Storage</h2>} nav={<nav aria-label="Sections" />} notice={<p>Could not save</p>}>
        <p>Content</p>
      </TabsLayout>
    );
    const layout = container.firstElementChild as HTMLElement;
    expect(layout.className).toContain('gap-3');
    expect(layout.className).toContain('md:gap-8');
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
