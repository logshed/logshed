// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { bandCounts, byteTicks, compactCount, consoleDayUrl, countTicks, dayLabel, dayTick, heatShade, nextDay, stackedCounts } from '../utils/storageInsights.ts';

describe('storage insights helpers', () => {
  it('labels and steps days', () => {
    expect(dayLabel('2026-03-07')).toBe('7 Mar');
    expect(nextDay('2026-02-28')).toBe('2026-03-01');
    expect(nextDay('2026-12-31')).toBe('2027-01-01');
  });

  it('opens a day of the server clock in the Console, midnight to midnight', () => {
    // London moves to summer time on 29 March 2026: that day is 23 hours long
    const url = new URL(consoleDayUrl('2026-03-29', 'Europe/London'), 'http://x');
    expect(url.pathname).toBe('/');
    expect(url.searchParams.get('time')).toBe('2026-03-29T00:00:00.000Z');
    expect(url.searchParams.get('to')).toBe('2026-03-29T23:00:00.000Z');
  });

  it('adds the eight severities into the four bands', () => {
    expect(bandCounts([1, 1, 1, 2, 3, 4, 5, 6])).toEqual({ error: 5, warning: 3, info: 9, debug: 6 });
  });

  it('shades busy hours by their share of the busiest', () => {
    expect(heatShade(0, 10)).toBe(0);
    expect(heatShade(10, 10)).toBe(1);
    expect(heatShade(1, 100)).toBeCloseTo(0.1585);
  });

  it('shortens counts', () => {
    expect([compactCount(950), compactCount(1234), compactCount(12_345), compactCount(4_500_000), compactCount(45_000_000)]).toEqual([
      '950', '1.2k', '12k', '4.5M', '45M',
    ]);
  });

  it('puts byte ticks at round steps in the unit shown', () => {
    const MB = 1024 * 1024;
    expect(byteTicks(9.6 * MB)).toEqual([0, 2.5 * MB, 5 * MB, 7.5 * MB, 10 * MB]);
    expect(byteTicks(3 * 1024 ** 3)).toEqual([0, 1024 ** 3, 2 * 1024 ** 3, 3 * 1024 ** 3]);
    expect(byteTicks(0)).toEqual([0]);
  });

  it('puts count ticks at round whole steps up to the largest bar', () => {
    expect(countTicks(0)).toEqual([0, 1]);
    expect(countTicks(3)).toEqual([0, 1, 2, 3]);
    expect(countTicks(9)).toEqual([0, 5, 10]);
    expect(countTicks(10_000)).toEqual([0, 2500, 5000, 7500, 10_000]);
    expect(countTicks(41_625)).toEqual([0, 20_000, 40_000, 60_000]);
  });

  it('raises small parts of a stacked bar to 5 px and keeps every bar inside the axis', () => {
    // Raising three parts takes this bar past 10,000, so the axis goes up a step
    const { shown, ticks } = stackedCounts([[1, 1, 9998, 0], [0, 0, 0, 0]], 186);
    const top = ticks[ticks.length - 1];
    expect(top).toBeGreaterThan(10_000);
    expect((shown[0][0] / top) * 186).toBeCloseTo(5, 5);
    expect(shown[0][2]).toBe(9998);
    expect(shown[0][3]).toBe(0);
    expect(shown[0].reduce((a, v) => a + v, 0)).toBeLessThanOrEqual(top);
    expect(shown[1]).toEqual([0, 0, 0, 0]);
    // Parts tall enough already are drawn as they are
    expect(stackedCounts([[30, 40, 50]], 186).shown).toEqual([[30, 40, 50]]);
  });

  it('labels a day by its date alone, with the month on the first day and on each 1st', () => {
    expect(dayTick('2026-11-28', '2026-11-28')).toBe('28 Nov');
    expect(dayTick('2026-11-29', '2026-11-28')).toBe('29');
    expect(dayTick('2026-12-02', undefined)).toBe('2');
    // A 1st one or two days after the first day leaves the month to the first day
    expect(dayTick('2026-12-01', '2026-11-30')).toBe('1');
    expect(dayTick('2026-12-01', '2026-11-29')).toBe('1');
    expect(dayTick('2026-12-01', '2026-11-28')).toBe('1 Dec');
  });
});
