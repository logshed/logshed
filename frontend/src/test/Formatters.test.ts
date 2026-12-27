import { describe, it, expect, vi } from 'vitest';
import {
  stripAnsi,
  cleanLogMessageForDisplay,
  dropRuleMessage,
  logfmtMessage,
  toLocalDatetimeInputString,
  fromLocalDatetimeInputString,
  startOfTodayIso,
  timeInputZoneLabel,
  slugify,
  downloadBlob,
  formatMaintenanceTime,
  formatLocalTimestamp,
  formatFullTimestamp,
  formatStreamTimestamp,
  getTodayKey,
  formatUtcOffset,
  formatBytes,
} from '../utils/formatters.ts';
// Shared with the backend's collector tests (backend/tests/test_message_formats.py)
import messageFormats from '../../../backend/tests/fixtures/message_formats.json';

describe('log formats shared with the collectors', () => {
  it.each(messageFormats.cases)('$name: shows the stored message and the raw line alike', ({ line, stored, display }) => {
    expect(cleanLogMessageForDisplay(stored)).toBe(display);
    expect(cleanLogMessageForDisplay(line)).toBe(display);
  });
});

describe('stripAnsi', () => {
  it('handles null, undefined, and empty string gracefully', () => {
    expect(stripAnsi(null)).toBe('');
    expect(stripAnsi(undefined)).toBe('');
    expect(stripAnsi('')).toBe('');
  });

  it('preserves clean text without any escape characters', () => {
    const text = '2026-09-11T19:40:00.041Z [info][Plex Scan]: Beginning to process';
    expect(stripAnsi(text)).toBe(text);
  });

  it('strips Overseerr/Jellyseerr style ANSI color codes like [\\x1b[32minfo\\x1b[39m]', () => {
    const input = '2026-09-11T19:40:00.041Z [\x1b[32minfo\x1b[39m][Plex Scan]: Beginning to process';
    const expected = '2026-09-11T19:40:00.041Z [info][Plex Scan]: Beginning to process';
    expect(stripAnsi(input)).toBe(expected);
  });

  it('strips multiline and complex ANSI color codes and resets', () => {
    const input = '\x1b[1;31mERROR:\x1b[0m Database connection lost\n\x1b[33mWARN:\x1b[0m Retrying in 5s';
    const expected = 'ERROR: Database connection lost\nWARN: Retrying in 5s';
    expect(stripAnsi(input)).toBe(expected);
  });

  it('strips stray non-printable control characters that trigger mobile glyph replacement', () => {
    // ASCII \x1b alone without trailing CSI code, plus other non-printable chars
    const input = 'Log with stray escape \x1b and bell \x07 and null \x00 character';
    expect(stripAnsi(input)).toBe('Log with stray escape  and bell  and null  character');
  });

  it('preserves tabs and newlines', () => {
    const input = 'Line 1\n\tIndented with tab\r\nLine 2';
    expect(stripAnsi(input)).toBe('Line 1\n\tIndented with tab\r\nLine 2');
  });

  it('strips terminal titles and links', () => {
    expect(stripAnsi('a\x1b]0;my title\x07b')).toBe('ab');
    expect(stripAnsi('\x1b]8;;https://example.com\x1b\\link\x1b]8;;\x1b\\ end')).toBe('link end');
    expect(stripAnsi('\x1b]0;title\x1b[31mred\x1b[0m')).toBe('0;titlered');
    // As the backend does, also with a carriage return or U+2028 in the title
    expect(stripAnsi('a\x1b]0;one\rtwo\u2028three\x07b')).toBe('ab');
  });

  it('reads a crafted 64 KB line at once', () => {
    // A few milliseconds; a pattern that backtracks takes seconds
    const start = performance.now();
    stripAnsi('\x1b]'.repeat(32_768));
    cleanLogMessageForDisplay(`2026-12-26 10:00:00 INFO (${'Thread'.repeat(10_900)}`);
    cleanLogMessageForDisplay(`[x]${' '.repeat(65_000)}INFO started`);
    expect(performance.now() - start).toBeLessThan(1000);
  });
});

describe('cleanLogMessageForDisplay', () => {
  it('handles null, undefined, and empty string gracefully', () => {
    expect(cleanLogMessageForDisplay(null)).toBe('');
    expect(cleanLogMessageForDisplay(undefined)).toBe('');
    expect(cleanLogMessageForDisplay('')).toBe('');
  });

  it('trims leading ISO timestamp and level while preserving message body (Example 1)', () => {
    const input = '2026-09-12 06:35:02  INFO      All scopes processed';
    expect(cleanLogMessageForDisplay(input)).toBe('All scopes processed');
  });

  it('trims leading timestamp and level while preserving bracketed subsystem tag (Example 2)', () => {
    const input =
      "2026-09-12T05:03:48+01:00 [MONITOR] WARN: Monitor #16 'SABnzbd': Pending: connect EHOSTUNREACH 172.22.2.33:8080 | Max retries: 2 | Retry: 2 | Retry Interval: 60 seconds | Type: http";
    const expected =
      "[MONITOR] Monitor #16 'SABnzbd': Pending: connect EHOSTUNREACH 172.22.2.33:8080 | Max retries: 2 | Retry: 2 | Retry Interval: 60 seconds | Type: http";
    expect(cleanLogMessageForDisplay(input)).toBe(expected);
  });

  it('trims leading ISO timestamp and bracketed level while preserving metadata tag and JSON (Example 3)', () => {
    const input =
      '2026-09-12T05:33:55.369Z [error][Plex.TV Metadata API]: Failed to retrieve watchlist items {"errorMessage":"Request failed with status code 504"}';
    const expected =
      '[Plex.TV Metadata API]: Failed to retrieve watchlist items {"errorMessage":"Request failed with status code 504"}';
    expect(cleanLogMessageForDisplay(input)).toBe(expected);
  });

  it('preserves message with application tag but no timestamp or level (Example 4)', () => {
    const input =
      'logshed: Could not download icon https://raw.githubusercontent.com/logshed/logshed/main/assets/logshed-logo.png';
    expect(cleanLogMessageForDisplay(input)).toBe(input);
  });

  it('trims slash datetime, bracketed level and pid#tid from nginx error log (Example 5)', () => {
    const input =
      '2026/09/12 07:43:00 [error] 2360609#2360609: *268403 open() "/usr/local/emhttp/plugins/dynamix.docker.manager/images/question.png" failed';
    const expected =
      '*268403 open() "/usr/local/emhttp/plugins/dynamix.docker.manager/images/question.png" failed';
    expect(cleanLogMessageForDisplay(input)).toBe(expected);
  });

  it('trims bracketed UTC timestamp from Technitium DNS server log', () => {
    const input =
      '[2026-09-12 07:48:57 UTC] [172.22.2.3:40424] [TCP] DNS Server received zone transfer request for zone: cluster-catalog.cluster.lan.benhorner.co.uk';
    const expected =
      '[172.22.2.3:40424] [TCP] DNS Server received zone transfer request for zone: cluster-catalog.cluster.lan.benhorner.co.uk';
    expect(cleanLogMessageForDisplay(input)).toBe(expected);
  });

  it('trims comma-millis timestamp and bracketed INFO from paperless-ngx log while preserving celery subsystem tag', () => {
    const input =
      '[2026-09-12 08:47:00,011] [INFO] [celery.worker.strategy] Task paperless_mail.tasks.process_mail_accounts[ed70640c-c25c-42b0-96a8-a6c765de24b4] received';
    const expected =
      '[celery.worker.strategy] Task paperless_mail.tasks.process_mail_accounts[ed70640c-c25c-42b0-96a8-a6c765de24b4] received';
    expect(cleanLogMessageForDisplay(input)).toBe(expected);
  });

  it('trims named timezone timestamp, session PID and LOG: from PostgreSQL log', () => {
    const input = '2026-09-12 08:50:39.344 BST [27] LOG:  checkpoint starting: time';
    const expected = 'checkpoint starting: time';
    expect(cleanLogMessageForDisplay(input)).toBe(expected);
  });

  it('trims named timezone timestamp and unbracketed LOG: from PostgreSQL log', () => {
    const input = '2026-09-12 08:50:39.344 BST LOG:  checkpoint starting: time';
    const expected = 'checkpoint starting: time';
    expect(cleanLogMessageForDisplay(input)).toBe(expected);
  });

  it('preserves plain log message starting with the word Log when not followed by a colon', () => {
    const input = 'Log file rotated successfully';
    expect(cleanLogMessageForDisplay(input)).toBe(input);
  });

  it('cleans logfmt message extracting msg content and stripping time/level', () => {
    const input = 'time="2026-10-03T14:56:31Z" level=info msg="Successfully refreshed custom fields cache with 0 fields."';
    const expected = 'Successfully refreshed custom fields cache with 0 fields.';
    expect(cleanLogMessageForDisplay(input)).toBe(expected);
  });

  it('keeps logfmt fields other than msg, and leaves a line with no msg alone', () => {
    expect(cleanLogMessageForDisplay('ts=1 lvl=debug msg=started port=8080 error="a b"')).toBe('started port=8080 error="a b"');
    expect(cleanLogMessageForDisplay("time=x level=info msg='single quoted' id=7")).toBe('single quoted id=7');
    expect(cleanLogMessageForDisplay('time=x level=info msg="" port=8080')).toBe('port=8080');
    expect(cleanLogMessageForDisplay('time=x level=info msg="" ')).toBe('time=x level=info msg=""');
    // A quoted value hides key=value text inside it
    expect(cleanLogMessageForDisplay('time=x msg="a" error="bad level=3 msg=no"')).toBe('a error="bad level=3 msg=no"');
  });

  it('reads a logfmt line with a long whitespace run in linear time', () => {
    // A regex for the msg value's end once retried a long inner run from each of its characters
    const spaces = ' '.repeat(64000);
    const lines = [`time=2026-12-20T10:00:00Z msg=x${spaces}`, `time=2026-12-20T10:00:00Z msg="x${spaces}y"`];
    const start = performance.now();
    expect(cleanLogMessageForDisplay(lines[0])).toBe('x');
    expect(cleanLogMessageForDisplay(lines[1])).toBe(`x${spaces}y`);
    expect(logfmtMessage(`time=x msg="${spaces}\v y\t${spaces}"`)).toBe('y');
    expect(dropRuleMessage(`time=x msg="a${spaces}b" port=1`)).toBe(`a${spaces}b`);
    expect(performance.now() - start).toBeLessThan(500);
  });

  it('trims only the whitespace the backend trims from a msg value', () => {
    expect(logfmtMessage('time=x msg="\u00a0a\u00a0" id=7')).toBe('\u00a0a\u00a0 id=7');
  });

  it('starts a drop rule from text the stored message contains, as plain-text rules match by containment', () => {
    // A syslog body keeps its quotes, so the tidied text is not in it: the msg value is
    const body = 'time="2026-12-09T21:42:45Z" level=error msg="[resolver] failed" dns-server="udp:192.168.0.1:53"';
    expect(dropRuleMessage(body)).toBe('[resolver] failed');
    // The Docker collector stores the tidied text itself
    expect(dropRuleMessage('[resolver] failed dns-server="udp:192.168.0.1:53"')).toBe('[resolver] failed dns-server="udp:192.168.0.1:53"');
    // An escaped msg is in neither form, so the whole message is used
    const escaped = 'time=x msg="token \\"abc\\" expired" user=ben';
    expect(dropRuleMessage(escaped)).toBe(escaped);
    expect(dropRuleMessage('[INFO] plain line')).toBe('plain line');
    expect(dropRuleMessage(null)).toBe('');
  });

  it('cleans Maintainerr application-prefixed line stripping app tag, slash date, and INFO bracket', () => {
    const input = "[maintainerr] | 03/10/2026 16:00:33  [INFO] [RuleExecutorService] Execution of rules for 'Never Watched by Anyone' done.";
    const expected = "[RuleExecutorService] Execution of rules for 'Never Watched by Anyone' done.";
    expect(cleanLogMessageForDisplay(input)).toBe(expected);
  });

  it('cleans Valkey / Redis line stripping pid:role, date, and warning symbol', () => {
    const input = '1:M 02 Oct 2026 11:47:57.745 # Warning: No config file specified, using the default config. In order to specify a config file use valkey-server /path/to/valkey.conf';
    const expected = 'No config file specified, using the default config. In order to specify a config file use valkey-server /path/to/valkey.conf';
    expect(cleanLogMessageForDisplay(input)).toBe(expected);
  });

  it('cleans Plex Scan message preserving subsystem tag and message body', () => {
    const input = '2026-10-03T15:40:00.087Z [info][Plex Scan]: Recently Added Scan Complete';
    const expected = '[Plex Scan]: Recently Added Scan Complete';
    expect(cleanLogMessageForDisplay(input)).toBe(expected);
  });

  it('preserves sentences starting with Error when not followed by a colon or columnar spacing', () => {
    const input = 'Error on Supervisor API: Timeout connecting to Supervisor';
    expect(cleanLogMessageForDisplay(input)).toBe(input);
  });

  it('preserves sentences starting with Warning when not followed by a colon or columnar spacing', () => {
    const input = 'Warning during backup process: connection dropped';
    expect(cleanLogMessageForDisplay(input)).toBe(input);
  });

  it('trims unbracketed level word when followed by a colon', () => {
    const input = 'Error: Connection refused by peer';
    expect(cleanLogMessageForDisplay(input)).toBe('Connection refused by peer');
  });

  it('preserves subsystem message starting with Error when not followed by a colon', () => {
    const input = '[coordinator] Error on Supervisor API: Timeout connecting to Supervisor';
    expect(cleanLogMessageForDisplay(input)).toBe(input);
  });

  it('preserves bracketed IP and user context tags that are not severity levels', () => {
    const input = '[172.22.2.3:35704] [admin] Server configuration was transferred successfully.';
    expect(cleanLogMessageForDisplay(input)).toBe(input);
  });

  it('strips Bazarr and Python dash-separated logger headers with or without a leading timestamp', () => {
    const expected = 'BAZARR Finished searching for Subtitles to upgrade. Check History for more information.';
    expect(
      cleanLogMessageForDisplay(
        '2026-12-03 11:13:48,422 - root                             (150e17048b30) :  INFO (upgrade:39) - ' + expected
      )
    ).toBe(expected);
    expect(
      cleanLogMessageForDisplay(
        '- root                             (150e17048b30) :  INFO (upgrade:39) - ' + expected
      )
    ).toBe(expected);
    expect(
      cleanLogMessageForDisplay('- apscheduler.scheduler - WARNING - Execution of job missed')
    ).toBe('Execution of job missed');
  });

  it('does not eat uppercase words like POST or HOST or 4-digit signed codes after a timestamp', () => {
    expect(cleanLogMessageForDisplay('2026-12-02 13:15:54 POST /api/v1/login 200')).toBe('POST /api/v1/login 200');
    expect(cleanLogMessageForDisplay('2026-12-02 13:15:54 HOST unreachable')).toBe('HOST unreachable');
    expect(cleanLogMessageForDisplay('2026-12-02 13:15:54 -1004 connection reset')).toBe('-1004 connection reset');
    expect(cleanLogMessageForDisplay('2026-12-02 13:15:54 +8080 listening')).toBe('+8080 listening');
  });

  it('trims bracketed, double-space DMY, BSD and attached-bracket timestamps while keeping timestamp-only and attached tokens', () => {
    expect(cleanLogMessageForDisplay('[2026-12-02 13:15:54 +0000] [1] [INFO] Starting worker')).toBe('Starting worker');
    expect(cleanLogMessageForDisplay('[03/10/2026 16:00:33] Cache warmed')).toBe('Cache warmed');
    expect(cleanLogMessageForDisplay('03/10/2026  16:00:33 Cache warmed')).toBe('Cache warmed');
    expect(cleanLogMessageForDisplay('[Sep 12 06:35:02] Worker ready')).toBe('Worker ready');
    expect(cleanLogMessageForDisplay('2026-12-02T13:15:54Z[INFO] Started')).toBe('Started');
    expect(cleanLogMessageForDisplay('[2026-12-02 13:15:54 UTC]')).toBe('[2026-12-02 13:15:54 UTC]');
    expect(cleanLogMessageForDisplay('2026-12-02 13:15:54   ')).toBe('2026-12-02 13:15:54');
    expect(cleanLogMessageForDisplay('2026-12-02T13:15:54Z.tar.gz created')).toBe('2026-12-02T13:15:54Z.tar.gz created');
    expect(cleanLogMessageForDisplay('[2026-12-02 13:15:54 UTC].ext created')).toBe('[2026-12-02 13:15:54 UTC].ext created');
  });
});

describe('toLocalDatetimeInputString', () => {
  it('handles null, undefined, empty string, and invalid date gracefully', () => {
    expect(toLocalDatetimeInputString(null)).toBe('');
    expect(toLocalDatetimeInputString(undefined)).toBe('');
    expect(toLocalDatetimeInputString('')).toBe('');
    expect(toLocalDatetimeInputString('invalid-date')).toBe('');
  });

  it('formats an ISO UTC string into local YYYY-MM-DDTHH:mm representation', () => {
    // Construct a local date at 06:57 on 2026-09-16
    const localDate = new Date(2026, 8, 16, 6, 57);
    const isoString = localDate.toISOString();
    expect(toLocalDatetimeInputString(isoString)).toBe('2026-09-16T06:57');
  });

  it('pads single-digit months, days, hours, and minutes with leading zeroes', () => {
    const localDate = new Date(2026, 0, 5, 4, 8);
    const isoString = localDate.toISOString();
    expect(toLocalDatetimeInputString(isoString)).toBe('2026-01-05T04:08');
  });

  it('includes seconds only when includeSeconds is true', () => {
    expect(toLocalDatetimeInputString('2026-07-01T12:00:45Z', 'Europe/London')).toBe('2026-07-01T13:00');
    expect(toLocalDatetimeInputString('2026-07-01T12:00:45Z', 'Europe/London', { includeSeconds: true })).toBe(
      '2026-07-01T13:00:45',
    );
    expect(toLocalDatetimeInputString('2026-07-01T12:00:05Z', 'Europe/London', { includeSeconds: true })).toBe(
      '2026-07-01T13:00:05',
    );
  });
});

describe('fromLocalDatetimeInputString', () => {
  it('handles null, undefined, empty string, and invalid strings gracefully', () => {
    expect(fromLocalDatetimeInputString(null)).toBeUndefined();
    expect(fromLocalDatetimeInputString(undefined)).toBeUndefined();
    expect(fromLocalDatetimeInputString('')).toBeUndefined();
    expect(fromLocalDatetimeInputString('   ')).toBeUndefined();
    expect(fromLocalDatetimeInputString('invalid-datetime')).toBeUndefined();
    expect(fromLocalDatetimeInputString('2026-09-16')).toBeUndefined();
  });

  it('converts a local YYYY-MM-DDTHH:mm string into a UTC ISO string', () => {
    const localString = '2026-09-16T06:57';
    const expectedIso = new Date(2026, 8, 16, 6, 57).toISOString();
    expect(fromLocalDatetimeInputString(localString)).toBe(expectedIso);
  });

  it('correctly round-trips with toLocalDatetimeInputString across local time', () => {
    const localString = '2026-09-16T06:57';
    const isoString = fromLocalDatetimeInputString(localString);
    expect(isoString).toBeDefined();
    expect(toLocalDatetimeInputString(isoString)).toBe(localString);
  });

  it('reads YYYY-MM-DDTHH:mm:ss with seconds while still reading minute-only values', () => {
    expect(fromLocalDatetimeInputString('2026-07-01T13:00:45', 'Europe/London')).toBe('2026-07-01T12:00:45.000Z');
    expect(fromLocalDatetimeInputString('2026-07-01T13:00', 'Europe/London')).toBe('2026-07-01T12:00:00.000Z');
    // DST transition with seconds (Europe/London clocks go back on 2026-10-25 at 02:00 BST -> 01:00 GMT)
    expect(fromLocalDatetimeInputString('2026-10-25T01:30:15', 'Europe/London')).toBe('2026-10-25T00:30:15.000Z');
    const localWithSec = new Date(2026, 8, 16, 6, 57, 23).toISOString();
    expect(fromLocalDatetimeInputString('2026-09-16T06:57:23')).toBe(localWithSec);
  });
});

describe('date and time inputs on the server clock', () => {
  // The runner's zone is not one of these (CI and this machine run in UTC), so browser time cannot pass for server time
  it('reads and writes the server zone, not the browser zone', () => {
    expect(Intl.DateTimeFormat().resolvedOptions().timeZone).not.toBe('Europe/London');
    expect(toLocalDatetimeInputString('2026-07-01T12:00:00Z', 'Europe/London')).toBe('2026-07-01T13:00');
    expect(fromLocalDatetimeInputString('2026-07-01T13:00', 'Europe/London')).toBe('2026-07-01T12:00:00.000Z');
    expect(toLocalDatetimeInputString('2026-01-15T04:00:00Z', 'Asia/Kolkata')).toBe('2026-01-15T09:30');
    expect(fromLocalDatetimeInputString('2026-01-15T09:30', 'Asia/Kolkata')).toBe('2026-01-15T04:00:00.000Z');
    expect(fromLocalDatetimeInputString('2026-01-15T09:30', 'America/New_York')).toBe('2026-01-15T14:30:00.000Z');
  });

  it('round-trips every hour across both clock changes', () => {
    for (let h = 0; h < 72; h++) {
      for (const start of ['2026-03-28T00:00:00Z', '2026-10-24T00:00:00Z']) {
        const iso = new Date(Date.parse(start) + h * 3600_000).toISOString();
        const shown = toLocalDatetimeInputString(iso, 'Europe/London');
        const back = fromLocalDatetimeInputString(shown, 'Europe/London') as string;
        // A time shown twice reads as its first occurrence, which shows the same
        expect(toLocalDatetimeInputString(back, 'Europe/London')).toBe(shown);
      }
    }
  });

  it('takes the first occurrence of a repeated time and moves a skipped time forward', () => {
    // 25 Oct 2026: London clocks go back from 02:00 BST to 01:00 GMT, so 01:30 happens twice
    expect(fromLocalDatetimeInputString('2026-10-25T01:30', 'Europe/London')).toBe('2026-10-25T00:30:00.000Z');
    // 29 Mar 2026: London clocks go forward from 01:00 GMT to 02:00 BST, so 01:30 never happens
    const skipped = fromLocalDatetimeInputString('2026-03-29T01:30', 'Europe/London');
    expect(skipped).toBe('2026-03-29T01:30:00.000Z');
    expect(toLocalDatetimeInputString(skipped, 'Europe/London')).toBe('2026-03-29T02:30');
  });

  it('gives midnight of today on the server clock', () => {
    const now = new Date('2026-11-03T03:00:00Z');
    // Still 2 November in New York (22:00 EST), already 3 November in India (08:30 IST)
    expect(startOfTodayIso('America/New_York', now)).toBe('2026-11-02T05:00:00.000Z');
    expect(startOfTodayIso('Asia/Kolkata', now)).toBe('2026-11-02T18:30:00.000Z');
    expect(startOfTodayIso('UTC', now)).toBe('2026-11-03T00:00:00.000Z');
  });

  it('falls back to browser time for an unknown or missing zone and says so', () => {
    expect(timeInputZoneLabel('Europe/London')).toBe('Europe/London');
    expect(timeInputZoneLabel(undefined)).toBe('browser time');
    expect(timeInputZoneLabel('Mars/Base')).toBe('browser time');
    const local = new Date(2026, 8, 16, 6, 57).toISOString();
    expect(fromLocalDatetimeInputString('2026-09-16T06:57', 'Mars/Base')).toBe(local);
  });
});

describe('slugify', () => {
  it('converts rule names to kebab-case filenames', () => {
    expect(slugify('SSH Brute-Force')).toBe('ssh-brute-force');
    expect(slugify('High Ingestion Rate (Log Storm)')).toBe('high-ingestion-rate-log-storm');
    expect(slugify('  noisy_daemon  ')).toBe('noisy_daemon');
  });

  it('falls back to rule for empty or non-alphanumeric text', () => {
    expect(slugify('')).toBe('rule');
    expect(slugify('   ')).toBe('rule');
    expect(slugify('!@#$%^')).toBe('rule');
  });
});

describe('downloadBlob', () => {
  it('triggers browser download with object url and cleans up', () => {
    vi.useFakeTimers();
    let clicked = false;
    const originalCreate = URL.createObjectURL;
    const originalRevoke = URL.revokeObjectURL;
    URL.createObjectURL = vi.fn(() => 'blob:mock-url');
    URL.revokeObjectURL = vi.fn();

    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {
      clicked = true;
    });

    const blob = new Blob(['{}'], { type: 'application/json' });
    downloadBlob(blob, 'test-export.json');

    expect(URL.createObjectURL).toHaveBeenCalledWith(blob);
    expect(clicked).toBe(true);
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();
    vi.runAllTimers();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:mock-url');

    clickSpy.mockRestore();
    URL.createObjectURL = originalCreate;
    URL.revokeObjectURL = originalRevoke;
    vi.useRealTimers();
  });
});

describe('formatMaintenanceTime', () => {
  it('handles null, undefined, or empty string gracefully', () => {
    expect(formatMaintenanceTime(null)).toBe('');
    expect(formatMaintenanceTime(undefined)).toBe('');
    expect(formatMaintenanceTime('')).toBe('');
  });

  it('formats valid ISO datetime string', () => {
    const formatted = formatMaintenanceTime('2026-09-26T14:30:00Z');
    expect(formatted).toBeTruthy();
    expect(typeof formatted).toBe('string');
  });

  it('returns raw string if parsing fails', () => {
    expect(formatMaintenanceTime('invalid-date')).toBe('invalid-date');
  });
});

describe('formatLocalTimestamp', () => {
  it('handles null, undefined, or empty string gracefully', () => {
    expect(formatLocalTimestamp(null)).toBe('');
    expect(formatLocalTimestamp(undefined)).toBe('');
    expect(formatLocalTimestamp('')).toBe('');
  });

  it('returns raw string if parsing fails', () => {
    expect(formatLocalTimestamp('not-a-date')).toBe('not-a-date');
  });

  it('formats a date to local YYYY-MM-DD HH:mm:ss when includeSeconds is true (default)', () => {
    const d = new Date(2026, 9, 6, 14, 38, 53);
    const iso = d.toISOString();
    expect(formatLocalTimestamp(iso)).toBe('2026-10-06 14:38:53');
  });

  it('formats a date to local YYYY-MM-DD HH:mm when includeSeconds is false', () => {
    const d = new Date(2026, 9, 6, 14, 38, 53);
    const iso = d.toISOString();
    expect(formatLocalTimestamp(iso, false)).toBe('2026-10-06 14:38');
  });

  it('respects explicitly provided timeZone option', () => {
    const iso = '2026-10-06T14:38:53.000Z';
    expect(formatLocalTimestamp(iso, true, 'UTC')).toBe('2026-10-06 14:38:53');
    expect(formatLocalTimestamp(iso, true, 'America/New_York')).toBe('2026-10-06 10:38:53');
  });
});

describe('formatFullTimestamp', () => {
  it('handles null, undefined, or empty string gracefully', () => {
    expect(formatFullTimestamp(null)).toBe('');
    expect(formatFullTimestamp(undefined)).toBe('');
    expect(formatFullTimestamp('')).toBe('');
  });

  it('returns raw string if parsing fails', () => {
    expect(formatFullTimestamp('invalid-date')).toBe('invalid-date');
  });

  it('formats full timestamp with milliseconds and respects timeZone', () => {
    const iso = '2026-10-06T14:38:53.421Z';
    expect(formatFullTimestamp(iso, 'UTC')).toBe('2026-10-06 14:38:53.421');
    expect(formatFullTimestamp(iso, 'America/New_York')).toBe('2026-10-06 10:38:53.421');
  });
});



describe('formatStreamTimestamp (live stream rows)', () => {
  it("formats today's timestamps as HH:mm:ss.SSS", () => {
    const now = new Date();
    const formatted = formatStreamTimestamp(now.toISOString());
    const hours = String(now.getHours()).padStart(2, '0');
    const minutes = String(now.getMinutes()).padStart(2, '0');
    const seconds = String(now.getSeconds()).padStart(2, '0');
    const millis = String(now.getMilliseconds()).padStart(3, '0');
    expect(formatted).toBe(`${hours}:${minutes}:${seconds}.${millis}`);
  });

  it('formats timestamps from another day as DD MMM HH:mm:ss', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-10-01T12:00:00Z'));
    try {
      const past = new Date(2026, 8, 3, 14, 22, 1, 0);
      expect(formatStreamTimestamp(past.toISOString())).toBe('03 Sep 14:22:01');
    } finally {
      vi.useRealTimers();
    }
  });

  it('handles empty and invalid timestamp strings gracefully', () => {
    expect(formatStreamTimestamp('')).toBe('');
    expect(formatStreamTimestamp('invalid-date')).toBe('invalid-date');
  });

  it('falls back to received_at when timestamp is more than 60s ahead of received_at', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-10-01T12:00:00Z'));
    try {
      const pastReceived = new Date(2026, 8, 3, 14, 22, 1, 0);
      const pastFuture = new Date(2026, 8, 3, 15, 22, 1, 0);
      expect(formatStreamTimestamp(pastFuture.toISOString(), pastReceived.toISOString())).toBe('03 Sep 14:22:01');
    } finally {
      vi.useRealTimers();
    }
  });

  it('formats in the given time zone and uses the supplied today key', () => {
    const iso = '2026-10-06T14:38:53.421Z';
    expect(formatStreamTimestamp(iso, undefined, 'Asia/Tokyo', '2026-10-01')).toBe('06 Oct 23:38:53');
    expect(formatStreamTimestamp(iso, undefined, 'Asia/Tokyo', '2026-10-06')).toBe('23:38:53.421');
    expect(formatStreamTimestamp(iso, undefined, 'UTC', '2026-10-06')).toBe('14:38:53.421');
  });

  it('computes the today key in the given time zone', () => {
    const now = new Date('2026-10-06T20:00:00Z');
    expect(getTodayKey('Asia/Tokyo', now)).toBe('2026-10-07');
    expect(getTodayKey('UTC', now)).toBe('2026-10-06');
  });

  it('reuses one Intl.DateTimeFormat per time zone instead of building one per row', () => {
    const spy = vi.spyOn(Intl, 'DateTimeFormat');
    try {
      for (let i = 0; i < 50; i++) {
        formatStreamTimestamp(`2026-10-06T14:38:${String(i % 60).padStart(2, '0')}.000Z`, undefined, 'Pacific/Auckland');
      }
      expect(spy.mock.calls.length).toBeLessThanOrEqual(1);
    } finally {
      spy.mockRestore();
    }
  });

  it('falls back to browser time when the time zone is invalid', () => {
    const d = new Date(2026, 8, 3, 14, 22, 1, 0);
    expect(formatStreamTimestamp(d.toISOString(), undefined, 'Not/AZone', '1999-01-01')).toBe('03 Sep 14:22:01');
  });
});

describe('formatUtcOffset', () => {
  it('gives each timestamp the offset in force at that moment across a clock change', () => {
    // UK clocks went back at 01:00 UTC on 25 Oct 2026
    expect(formatUtcOffset('2026-10-25T00:30:00Z', 'Europe/London')).toBe('UTC+01:00');
    expect(formatUtcOffset('2026-10-25T01:30:00Z', 'Europe/London')).toBe('UTC+00:00');
    expect(formatUtcOffset('2026-10-24T14:00:00+00:00', 'Europe/London')).toBe('UTC+01:00');
    expect(formatUtcOffset('2026-10-26T14:00:00+00:00', 'Europe/London')).toBe('UTC+00:00');
  });

  it('handles half-hour and negative offsets', () => {
    expect(formatUtcOffset('2026-10-25T12:00:00Z', 'Asia/Kolkata')).toBe('UTC+05:30');
    expect(formatUtcOffset('2026-10-25T12:00:00Z', 'America/New_York')).toBe('UTC-04:00');
    expect(formatUtcOffset('2026-11-02T12:00:00Z', 'America/New_York')).toBe('UTC-05:00');
    expect(formatUtcOffset('2026-10-25T12:00:00Z', 'America/St_Johns')).toBe('UTC-02:30');
  });

  it('treats a timestamp without a zone suffix as UTC and keeps sub-second values', () => {
    expect(formatUtcOffset('2026-10-25 00:30:00.999', 'Europe/London')).toBe('UTC+01:00');
  });

  it('falls back to browser time for a missing or invalid zone', () => {
    const date = new Date('2026-10-25T12:00:00Z');
    const browser = -date.getTimezoneOffset();
    const sign = browser >= 0 ? '+' : '-';
    const abs = Math.abs(browser);
    const expected = `UTC${sign}${String(Math.floor(abs / 60)).padStart(2, '0')}:${String(abs % 60).padStart(2, '0')}`;
    expect(formatUtcOffset('2026-10-25T12:00:00Z')).toBe(expected);
    expect(formatUtcOffset('2026-10-25T12:00:00Z', 'Not/AZone')).toBe(expected);
  });

  it('returns an empty string for an empty or unparseable value', () => {
    expect(formatUtcOffset('', 'Europe/London')).toBe('');
    expect(formatUtcOffset(null, 'Europe/London')).toBe('');
    expect(formatUtcOffset('not a date', 'Europe/London')).toBe('');
  });
});

describe('formatBytes', () => {
  it('formats byte sizes in the largest whole unit', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(1024)).toBe('1 KB');
    expect(formatBytes(1024 * 1024 * 50)).toBe('50 MB');
    expect(formatBytes(1024 * 1024 * 1024 * 2.5)).toBe('2.5 GB');
  });
});
