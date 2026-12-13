// @vitest-environment node
import { describe, expect, it } from 'vitest';
import { retentionEstimate } from '../utils/retentionEstimate.ts';

const MB = 1024 * 1024;
const file = (day: string, mb: number, state = 'sealed') => ({ day, state, size_bytes: mb * MB });

describe('retentionEstimate', () => {
  it('says when there is no full day to go by yet', () => {
    const found = retentionEstimate(30, [file('2026-03-28', 5, 'open')], 1e12);
    expect(found.text).toBe('An estimate of the disk needed shows once a full day of logs is stored.');
    expect(found.diskFull).toBeNull();
    expect(retentionEstimate(30, undefined, undefined).diskFull).toBeNull();
  });

  it("uses the newest seven sealed days, not today's growing file", () => {
    const files = [
      file('2026-03-28', 999, 'open'),
      ...Array.from({ length: 7 }, (_v, i) => file(`2026-03-2${i + 1}`, 4)),
      file('2026-03-19', 100),
    ];
    expect(retentionEstimate(30, files, 1e12).text).toBe("30 days: about 124 MB at the last 7 days' rate.");
    expect(retentionEstimate(7, files.map((f) => ({ ...f, size_bytes: f.size_bytes * 1.0379 })), 1e12).text).toBe(
      "7 days: about 33 MB at the last 7 days' rate."
    );
  });

  it('names the days the rate comes from when there are fewer than seven', () => {
    expect(retentionEstimate(1, [file('2026-03-27', 2)], 1e12).text).toBe("1 day: about 4 MB at the last day's rate.");
    expect(retentionEstimate(10, [file('2026-03-27', 2), file('2026-03-26', 4)], 1e12).text).toBe(
      "10 days: about 33 MB at the last 2 days' rate."
    );
  });

  it('says when the disk fills before the day files reach the chosen retention', () => {
    // 10 MB a day, 20 MB stored, 30 days need 310 MB (31 files before the cleanup): 290 MB more, with 50 MB free
    const files = [file('2026-03-27', 10), file('2026-03-26', 10)];
    expect(retentionEstimate(30, files, 50 * MB).diskFull).toBe('At that rate the disk is full in about 5 days.');
    expect(retentionEstimate(30, files, 300 * MB).diskFull).toBeNull();
    expect(retentionEstimate(30, files, 1 * MB).diskFull).toBe('At that rate the disk is full in about 1 day.');
  });
});
