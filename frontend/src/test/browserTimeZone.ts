/**
 * Sets the browser's time zone for a test by changing process.env.TZ, and returns a function that
 * puts it back. Node applies a TZ change only on its main thread: in Vitest's vmThreads pool it is
 * ignored and the test would quietly run in the runner's own zone. So this checks that the zone
 * took effect, and a file that uses it must be listed in BROWSER_ZONE_TEST_FILES (vite.config.ts),
 * which runs it in the forks pool.
 */
export function setBrowserTimeZone(zone: string): () => void {
  const original = process.env.TZ;
  const restore = () => {
    if (original === undefined) delete process.env.TZ;
    else process.env.TZ = original;
  };
  process.env.TZ = zone;
  const probe = new Date(Date.UTC(2026, 0, 15, 12));
  const wanted = zoneOffsetMinutes(zone, probe);
  if (-probe.getTimezoneOffset() !== wanted) {
    restore();
    throw new Error(
      `process.env.TZ = '${zone}' had no effect: add this file to BROWSER_ZONE_TEST_FILES in vite.config.ts`,
    );
  }
  return restore;
}

/** The zone's offset from UTC in minutes at a moment (east positive), from Intl. */
function zoneOffsetMinutes(zone: string, at: Date): number {
  const name = new Intl.DateTimeFormat('en-US', { timeZone: zone, timeZoneName: 'longOffset' })
    .formatToParts(at)
    .find((p) => p.type === 'timeZoneName')?.value ?? 'GMT';
  const m = /GMT([+-])(\d{2}):(\d{2})/.exec(name);
  if (!m) return 0;
  return (m[1] === '-' ? -1 : 1) * (Number(m[2]) * 60 + Number(m[3]));
}
