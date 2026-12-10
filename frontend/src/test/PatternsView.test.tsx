import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { PatternsView } from '../components/logs/PatternsView.tsx';
import * as patternsApi from '../api/patterns.ts';
import { templateToDropPattern } from '../api/patterns.ts';
import type { PatternListResponse, PatternSummary } from '../types.ts';

const samplePattern: PatternSummary = {
  id: 42,
  app_name: 'nginx',
  template: 'GET <*> status=<*>',
  sample_message: 'GET /api/items/123 status=200',
  is_overflow: false,
  count: 150,
  total_count: 300,
  first_seen: '2026-12-09T10:00:00Z',
  last_seen: '2026-12-10T12:00:00Z',
  min_severity: 6,
  host_count: 1,
  hosts: ['nas'],
  sparkline: Array(24).fill(0).map((_, i) => (i === 23 ? 150 : 0)),
};

const overflowPattern: PatternSummary = {
  id: 99,
  app_name: 'noisy',
  template: '<*>',
  sample_message: 'random unique line',
  is_overflow: true,
  count: 12,
  total_count: 12,
  first_seen: '2026-12-10T11:00:00Z',
  last_seen: '2026-12-10T12:00:00Z',
  min_severity: 5,
  host_count: 1,
  hosts: ['pve'],
  sparkline: Array(24).fill(0),
};

const mockResponse: PatternListResponse = {
  patterns: [samplePattern, overflowPattern],
  total: 2,
  total_logs: 162,
  limit: 100,
  offset: 0,
  sparkline_buckets: 24,
  sparkline_start: '2026-12-09T13:00:00Z',
  sparkline_end: '2026-12-10T12:00:00Z',
};

describe('templateToDropPattern', () => {
  it('converts Drain placeholders to drop-rule wildcards and neutralises brackets', () => {
    expect(templateToDropPattern('Connection from <*> port=<*> closed')).toBe(
      'Connection from * port=* closed',
    );
    expect(templateToDropPattern('[homeassistant.mqtt] Publish <*>')).toBe(
      '?homeassistant.mqtt? Publish *',
    );
    expect(templateToDropPattern('<*> <*>')).toBe('*');
    expect(templateToDropPattern('Healthcheck OK')).toBe('Healthcheck OK');
  });
});

describe('PatternsView', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  it('renders fetched patterns, selects a pattern on click, and opens drop rule action', async () => {
    const fetchSpy = vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue(mockResponse);
    const onSelectPattern = vi.fn();
    const onCreateDropRule = vi.fn();

    render(
      <PatternsView
        filters={{ sources: ['nas'] }}
        onSelectPattern={onSelectPattern}
        onCreateDropRule={onCreateDropRule}
      />,
    );

    await waitFor(() => {
      expect(screen.getAllByTestId('pattern-row')).toHaveLength(2);
    });

    expect(fetchSpy).toHaveBeenCalledWith(
      expect.objectContaining({ sources: ['nas'], sort: 'count', order: 'desc' }),
      expect.anything(),
    );

    // Click the first pattern template button (desktop row)
    const firstRow = screen.getAllByTestId('pattern-row')[0];
    const templateBtn = firstRow.querySelector('button');
    expect(templateBtn).not.toBeNull();
    fireEvent.click(templateBtn!);
    expect(onSelectPattern).toHaveBeenCalledWith(samplePattern);

    // Click "Drop rule" button on the first pattern (overflow row hides it)
    const dropBtns = screen.getAllByRole('button', { name: /drop rule/i });
    expect(dropBtns.length).toBeGreaterThanOrEqual(1);
    fireEvent.click(dropBtns[0]);
    expect(onCreateDropRule).toHaveBeenCalledWith(samplePattern);
  });

  it('shows empty state when no patterns match', async () => {
    vi.spyOn(patternsApi, 'fetchPatterns').mockResolvedValue({
      patterns: [],
      total: 0,
      total_logs: 0,
      limit: 100,
      offset: 0,
      sparkline_buckets: 24,
      sparkline_start: null,
      sparkline_end: null,
    });

    render(
      <PatternsView
        filters={{}}
        onSelectPattern={vi.fn()}
        onCreateDropRule={vi.fn()}
      />,
    );

    await waitFor(() => {
      expect(screen.getByText(/no patterns match the current filters/i)).toBeInTheDocument();
    });
  });
});
