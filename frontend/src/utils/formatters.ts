/**
 * Log message formatting and sanitization utilities.
 */

// Matches ANSI CSI sequences (e.g. \x1b[32m, \x1b[0m, \x1b[1;31m), OSC sequences, and two-character ESC codes
// eslint-disable-next-line no-control-regex -- matching control characters is the point
const ANSI_REGEX = /\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b\n]*(?:\x07|\x1b\\)|[@-Z\\-_])/g;

// Matches non-printable ASCII control characters (ASCII 0-8, 11-12, 14-31, 127), preserving \t (9), \n (10), \r (13)
// eslint-disable-next-line no-control-regex -- matching control characters is the point
const CONTROL_CHARS_REGEX = /[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]/g;

/**
 * Strips ANSI escape sequences and non-printable control characters from text.
 * Prevents mobile browser glyph replacement artifacts (like square boxes with an X: ☒)
 * and terminal color code artifacts (like [32minfo[39m).
 */
export function stripAnsi(text: string | null | undefined): string {
  if (!text) return '';
  return text
    .replace(ANSI_REGEX, '')
    .replace(CONTROL_CHARS_REGEX, '');
}

const LEVEL_WORDS =
  'emerg|emergency|alert|crit|critical|fatal|panic|err|error|warn|warning|notice|log|info|informational|debug|trace|verbose';

/**
 * Regex patterns for leading timestamps in log messages:
 * - ISO 8601 / RFC 3339: [2026-09-12T05:03:48+01:00] or 2026-09-12T05:33:55.369Z
 * - With named timezone or spaced offset: [2026-09-12 07:48:57 UTC], 2026-09-12 08:50:39.344 BST, [2026-12-02 13:15:54 +0000]
 * - Standard datetime: 2026-09-12 06:35:02
 * - With comma millis (Python logging): [2026-09-12 08:47:00,011]
 * - Date with slashes: 2026/09/12 07:43:00
 * - Day-first slash date: 03/10/2026 16:00:33 or [03/10/2026 16:00:33]
 * - BSD syslog timestamp: Sep 12 06:35:02 or [Sep 12 06:35:02]
 * - With a colon after it (Predbat): 2026-12-02 13:15:54.037549: Info: ...
 * Real zone abbreviations are listed explicitly so uppercase words (POST, HOST, TEST) are not eaten,
 * and spaced numeric offsets require a valid UTC offset so 4-digit signed codes stay intact.
 */
const TS_ZONE_PATTERN =
  '(?:[ \\t]+(?:(?:UTC|GMT|WET|CET|EET|MSK)(?:[+-]\\d{1,2}(?::?\\d{2})?)?|' +
  'WEST|CEST|EEST|BST|IST|IDT|WST|' +
  'EST|EDT|CST|CDT|MST|MDT|PST|PDT|AST|ADT|NST|NDT|AKST|AKDT|HST|HDT|' +
  'JST|KST|HKT|SGT|AEST|AEDT|ACST|ACDT|AWST|NZST|NZDT|SAST|' +
  '[+-](?:0\\d|1[0-4]):?(?:00|30|45))' +
  '|[+-](?:0\\d|1[0-4]):?[0-5]\\d|Z)?';

const TS_BODY_PATTERN =
  '(?:' +
  `\\d{4}[-/]\\d{2}[-/]\\d{2}[T ]\\d{2}:\\d{2}:\\d{2}(?:[.,]\\d+)?${TS_ZONE_PATTERN}|` +
  `\\d{2}\\/\\d{2}\\/\\d{4}(?:T|[ \\t]+)\\d{2}:\\d{2}:\\d{2}(?:[.,]\\d+)?${TS_ZONE_PATTERN}|` +
  '(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[ \\t]+\\d{1,2}[ \\t]+\\d{2}:\\d{2}:\\d{2}(?:[.,]\\d+)?' +
  ')';

// A bracketed time of day alone (Jellyfin's console: [11:13:48]) is also a leading timestamp
const LEADING_TIMESTAMP_REGEX = new RegExp(
  `^(?:\\[(?:${TS_BODY_PATTERN}|\\d{2}:\\d{2}:\\d{2}(?:[.,]\\d+)?)\\]|${TS_BODY_PATTERN})(?::?[ \\t]+|(?=\\[))`
);

// The level words the collectors read; in brackets also Serilog's three-letter levels and MariaDB's Note
const LEVEL_WORD_SET = new Set(LEVEL_WORDS.split('|'));
const BRACKETED_LEVEL_WORD_SET = new Set([...LEVEL_WORD_SET, 'vrb', 'dbg', 'inf', 'wrn', 'ftl', 'note']);

// The head of a message up to its level word, as the collectors peel it (backend/app/core/log_formats.py):
// an optional process or thread id after a timestamp ([1], [27], MariaDB's 0 before a bracketed level),
// or a component kept in front ([MONITOR], [vaultwarden::api]), then [LEVEL] or a bare level word (upper
// case, or followed by a colon)
const LEVEL_TOKEN_PATTERN = '(?:\\[[ \\t]*([A-Za-z]+)[ \\t]*\\]|([A-Za-z]+)(?=[: \\t]))[ \\t]*(:?)[ \\t]*';
const LEVEL_HEAD_REGEX = new RegExp(`^(?:\\[\\d+\\][ \\t]*|\\d+[ \\t]+(?=\\[))?${LEVEL_TOKEN_PATTERN}`);
const BARE_LEVEL_HEAD_REGEX = new RegExp(`^${LEVEL_TOKEN_PATTERN}`);
const COMPONENT_LEVEL_HEAD_REGEX = new RegExp(`^(\\[(?!\\d+\\])[^\\][]+\\])[ \\t]*${LEVEL_TOKEN_PATTERN}`);
// Noise right after the level: Home Assistant's thread (MainThread), Jellyfin's thread id [42], nginx's pid#tid:.
// A word in brackets is a thread only before a [logger] or when it reads as one, so "(sda) I/O error" stays
const AFTER_LEVEL_NOISE_REGEX =
  /^(?:\([\w.-]+\)[ \t]+(?=\[)|\((?:(?=[\w.-]*?(?:Thread|Worker))[\w.-]+|[\w.]+[_-]\d+)\)[ \t]+|\[\d+\][ \t]*|\d+#\d+:[ \t]*)/;
// Spring Boot (UniFi): INFO 1 --- [app] [main] o.s.b.TomcatWebServer      : Tomcat started
const SPRING_REGEX = /^\d+[ \t]+---[ \t]+(?:\[[^\]]*\][ \t]*)+([\w.$-]+)[ \t]+:[ \t]+/;
// NestJS (Immich): [Nest] 42  - 11/09/2026, 12:00:00 PM     LOG [RouterExplorer] Mapped {/api, GET}
const NEST_REGEX = new RegExp(
  `^\\[Nest\\][ \\t]+\\d+[ \\t]+-[ \\t]+\\d{1,2}\\/\\d{1,2}\\/\\d{4},?[ \\t]+\\d{1,2}:\\d{2}:\\d{2}(?:[ \\t]*[AP]M)?[ \\t]+(?:${LEVEL_WORDS})[ \\t]+`,
  'i'
);

function isLevelToken(match: RegExpMatchArray, offset: number, afterTimestamp: boolean): boolean {
  const bracketed = match[offset + 1];
  if (bracketed !== undefined) return BRACKETED_LEVEL_WORD_SET.has(bracketed.toLowerCase());
  const bare = match[offset + 2];
  if (!LEVEL_WORD_SET.has(bare.toLowerCase())) return false;
  // "Error on Supervisor API" is a sentence; "Error:" is a level, and after a timestamp so are INFO and
  // WARNING. Without one, an upper-case word needs a colon or a column gap ("INFO   Started")
  if (match[offset + 3] === ':') return true;
  if (bare !== bare.toUpperCase()) return false;
  return afterTimestamp || /\s\s$/.test(match[0]);
}

/**
 * The text after a level word and the noise around it, with a component before the level kept; null when there is
 * none. Without a leading timestamp only the level word goes, as ingest strips ids and threads only after one
 * ("[1] Error: Cannot find module" and "Error: (sda) I/O failure" keep their ids).
 */
function peelLevel(text: string, afterTimestamp: boolean): string | null {
  let component = '';
  let match = text.match(afterTimestamp ? LEVEL_HEAD_REGEX : BARE_LEVEL_HEAD_REGEX);
  if (!match || !isLevelToken(match, 0, afterTimestamp)) {
    match = text.startsWith('[') ? text.match(COMPONENT_LEVEL_HEAD_REGEX) : null;
    if (!match || !isLevelToken(match, 1, afterTimestamp)) return null;
    component = match[1];
  }
  let body = text.slice(match[0].length);
  const spring = body.match(SPRING_REGEX);
  if (spring) {
    body = `${spring[1]}: ${body.slice(spring[0].length)}`;
  } else if (afterTimestamp) {
    body = body.replace(AFTER_LEVEL_NOISE_REGEX, '');
  }
  if (!body.trim()) return null;
  return component ? `${component} ${body}` : body;
}

const SUBSYSTEM_WITH_LEVEL_REGEX = new RegExp(
  `^(\\[[^\\]]+\\])\\s+(?:${LEVEL_WORDS})(?::\\s*|\\s{2,})`,
  'i'
);

const BRACKET_LEVEL_REGEX = new RegExp(`^\\[(?:${LEVEL_WORDS})\\]\\s*:?\\s*`, 'i');

const WORD_LEVEL_REGEX =
  /^(?:(?:emerg|emergency|alert|crit|critical|fatal|panic|err|error|warn|warning|notice|info|informational|debug|trace|verbose)(?::\s*|\s{2,})|log:\s*)/i;

/**
 * Additional prefix matchers:
 * - Valkey / Redis server line: "1:M 02 Oct 2026 11:47:57.745 # " or "1:S ... * "
 * - Application-prefixed pipe: "[maintainerr] | 03/10/2026 16:00:33 "
 */
const VALKEY_PREFIX_REGEX = /^\d+:[a-zA-Z]\s+\d{1,2}\s+[A-Za-z]{3}\s+\d{4}\s+\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s+[#*.-]\s*/;

const APP_PIPE_DATE_REGEX = /^\[[^\]]+\]\s*\|\s*\d{2}\/\d{2}\/\d{4}\s+\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\s*/;

// Python logging prefixes after a timestamp (or on already-stored timestamp-stripped rows):
// - Bazarr / thread-id format: "- root (150e17048b30) :  INFO (upgrade:39) - <msg>"
// - Standard dash-separated Python logging: "- my.logger - INFO - <msg>"
const PYTHON_THREAD_LOG_REGEX = new RegExp(
  `^-[ \\t]+[A-Za-z0-9_.-]+[ \\t]+\\([A-Za-z0-9_.-]+\\)[ \\t]*:[ \\t]*(?:${LEVEL_WORDS})(?:[ \\t]+\\([^)]+\\))?[ \\t]+-[ \\t]+`,
  'i'
);

const PYTHON_DASH_LOG_REGEX = new RegExp(
  `^-[ \\t]+[A-Za-z0-9_.-]+[ \\t]+-[ \\t]+(?:${LEVEL_WORDS})[ \\t]+-[ \\t]+`,
  'i'
);

const LOGFMT_START_REGEX = /^(?:time|ts)=/;
// One logfmt token: key=value (value double-quoted with backslash escapes, single-quoted or bare),
// or a word that is not key=value. Tried at each position (sticky), so quoted values hide their insides.
// Whitespace is spelled out (not \s) so the backend's Python and this split lines alike.
const LOGFMT_TOKEN_REGEX = /[ \t\n\r\f\v]*(?:([A-Za-z_][A-Za-z0-9_.-]*)=("[^"\\]*(?:\\.[^"\\]*)*"|'[^']*'|[^ \t\n\r\f\v]*)|("[^"\\]*(?:\\.[^"\\]*)*"|[^ \t\n\r\f\v]+))/ys;
const LOGFMT_SPACE = ' \t\n\r\f\v';
const LOGFMT_ESCAPE_REGEX = /\\(["\\])/g;
// Fields shown elsewhere (the row's time and severity), left out of the message
const LOGFMT_SHOWN_ELSEWHERE = new Set(['time', 'ts', 'level', 'lvl', 'severity', 'msg']);

// The whitespace the backend strips from a msg value (not trim()'s wider set). A loop, as a regex
// for the end of the text retries a long inner run from each of its characters.
function trimLogfmtSpace(text: string): string {
  let start = 0;
  let end = text.length;
  while (start < end && LOGFMT_SPACE.includes(text[start])) start++;
  while (end > start && LOGFMT_SPACE.includes(text[end - 1])) end--;
  return text.slice(start, end);
}

function readLogfmt(text: string): { msg: string | null; rest: string[] } {
  let msg: string | null = null;
  const rest: string[] = [];
  let pos = 0;
  while (pos < text.length) {
    LOGFMT_TOKEN_REGEX.lastIndex = pos;
    const m = LOGFMT_TOKEN_REGEX.exec(text);
    if (!m || LOGFMT_TOKEN_REGEX.lastIndex === pos) break;
    pos = LOGFMT_TOKEN_REGEX.lastIndex;
    const [, key, value, word] = m;
    if (key === undefined) {
      rest.push(word);
    } else if (key === 'msg' && msg === null) {
      if (value.length >= 2 && value[0] === '"' && value[value.length - 1] === '"') {
        msg = value.slice(1, -1).replace(LOGFMT_ESCAPE_REGEX, '$1');
      } else if (value.length >= 2 && value[0] === "'" && value[value.length - 1] === "'") {
        msg = value.slice(1, -1);
      } else {
        msg = value;
      }
    } else if (!LOGFMT_SHOWN_ELSEWHERE.has(key)) {
      rest.push(`${key}=${value}`);
    }
  }
  return { msg, rest };
}

/**
 * The message for a logfmt line: the msg value first, then every other field as written,
 * leaving out time, ts and level (shown in their own columns). Null when there is no msg= field
 * or nothing is left. Must match logfmt_message in backend/app/collectors/syslog.py (shared
 * cases: backend/tests/fixtures/message_formats.json).
 */
export function logfmtMessage(text: string): string | null {
  const { msg, rest } = readLogfmt(text);
  if (msg === null) return null;
  return [trimLogfmtSpace(msg), rest.join(' ')].filter((part) => part).join(' ') || null;
}

/**
 * The text a new drop rule starts from: the tidied message when the stored message contains it,
 * since plain-text rules match by containment. A logfmt line's tidied text moves its fields, so it
 * falls back to the msg value, and failing that to the whole message.
 */
export function dropRuleMessage(message: string | null | undefined): string {
  if (!message) return '';
  const stored = stripAnsi(message);
  const cleaned = cleanLogMessageForDisplay(message);
  if (stored.includes(cleaned)) return cleaned;
  const value = readLogfmt(stored.trim()).msg;
  const msg = value === null ? null : trimLogfmtSpace(value);
  if (msg && stored.includes(msg)) return msg;
  return stored;
}

/**
 * Trims redundant leading timestamps and repeated severity prefixes from message text
 * for clean display in the live log stream table rows.
 * Preserves the original message content in full if no redundant prefix matches.
 */
export function cleanLogMessageForDisplay(text: string | null | undefined): string {
  if (!text) return '';
  const stripped = stripAnsi(text);
  let clean = stripped.trim();

  // 1. Logfmt (time=... level=... msg="..."): msg first, then the other fields
  if (LOGFMT_START_REGEX.test(clean)) {
    const logfmt = logfmtMessage(clean);
    if (logfmt) {
      return logfmt;
    }
  }

  // 2. Strip Valkey / Redis prefix (<pid>:<role> <date> <time> <level_char>)
  clean = clean.replace(VALKEY_PREFIX_REGEX, '');

  // 3. Strip [app] | DD/MM/YYYY HH:MM:SS prefix, or NestJS's header up to and with its level
  clean = clean.replace(APP_PIPE_DATE_REGEX, '');
  if (clean.startsWith('[Nest]')) {
    const nest = clean.replace(NEST_REGEX, '');
    if (nest.trim()) clean = nest;
  }

  // 4. Strip leading redundant timestamps (ISO, slash, DMY, BSD)
  const beforeTimestamp = clean;
  clean = clean.replace(LEADING_TIMESTAMP_REGEX, '');
  const afterTimestamp = clean !== beforeTimestamp;

  // 4b. Strip Python / Bazarr logger header ("- root (tid) :  INFO (mod:39) - " or "- logger - INFO - ")
  if (clean.startsWith('-')) {
    clean = clean.replace(PYTHON_THREAD_LOG_REGEX, '');
    clean = clean.replace(PYTHON_DASH_LOG_REGEX, '');
  }

  // 5. A level word with the process id, thread or component around it (stored rows have no timestamp left)
  const peeled = peelLevel(clean, afterTimestamp);
  if (peeled !== null) {
    clean = peeled;
  } else {
    // 6. A bracketed subsystem tag like [MONITOR] before a lower-case level: keep the subsystem
    clean = clean.replace(SUBSYSTEM_WITH_LEVEL_REGEX, '$1 ');

    // 7. Leading bracketed level: [error], [warn], [info], etc.
    clean = clean.replace(BRACKET_LEVEL_REGEX, '');

    // 8. Leading unbracketed level: "warn: ...", "info   ..."
    clean = clean.replace(WORD_LEVEL_REGEX, '');
  }

  const result = clean.trim();
  return result.length > 0 ? result : stripped;
}

/**
 * Prepares a backend timestamp for Date parsing: a value without a zone suffix is treated as UTC.
 */
export function cleanIsoString(ts: string): string {
  let parseable = ts.trim();
  if (!parseable.endsWith('Z') && !/[+-]\d{2}(:\d{2})?$/.test(parseable)) {
    parseable = parseable.replace(' ', 'T') + 'Z';
  }
  return parseable;
}

export const MONTH_NAMES = [
  'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
  'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec',
];

// One formatter per time zone. Building an Intl.DateTimeFormat is far more costly than using one,
// and the live stream formats every incoming row. null marks a time zone the runtime rejected.
const dateTimeFormatterCache = new Map<string, Intl.DateTimeFormat | null>();

function getDateTimeFormatter(timeZone: string): Intl.DateTimeFormat | null {
  const cached = dateTimeFormatterCache.get(timeZone);
  if (cached !== undefined) return cached;
  let formatter: Intl.DateTimeFormat | null;
  try {
    formatter = new Intl.DateTimeFormat('en-US', {
      timeZone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hourCycle: 'h23',
    });
  } catch {
    formatter = null;
  }
  dateTimeFormatterCache.set(timeZone, formatter);
  return formatter;
}

export interface DateParts {
  year: number;
  /** 1-based month */
  month: number;
  day: number;
  hours: string;
  minutes: string;
  seconds: string;
}

/** Calendar and clock fields of a date in the given time zone, or in browser time when none (or an invalid one) is given. */
export function getDateParts(date: Date, timeZone?: string): DateParts {
  const formatter = timeZone ? getDateTimeFormatter(timeZone) : null;
  if (formatter) {
    const parts: DateParts = { year: 0, month: 0, day: 0, hours: '00', minutes: '00', seconds: '00' };
    for (const p of formatter.formatToParts(date)) {
      if (p.type === 'year') parts.year = parseInt(p.value, 10);
      else if (p.type === 'month') parts.month = parseInt(p.value, 10);
      else if (p.type === 'day') parts.day = parseInt(p.value, 10);
      else if (p.type === 'hour') parts.hours = (p.value === '24' ? '00' : p.value).padStart(2, '0');
      else if (p.type === 'minute') parts.minutes = p.value.padStart(2, '0');
      else if (p.type === 'second') parts.seconds = p.value.padStart(2, '0');
    }
    return parts;
  }
  return {
    year: date.getFullYear(),
    month: date.getMonth() + 1,
    day: date.getDate(),
    hours: String(date.getHours()).padStart(2, '0'),
    minutes: String(date.getMinutes()).padStart(2, '0'),
    seconds: String(date.getSeconds()).padStart(2, '0'),
  };
}

/** The wall-clock time of an instant in the zone, as epoch milliseconds read as if it were UTC. */
export function wallClockMs(epochMs: number, timeZone: string): number {
  const p = getDateParts(new Date(epochMs), timeZone);
  return Date.UTC(p.year, p.month - 1, p.day, Number(p.hours), Number(p.minutes), Number(p.seconds));
}

/**
 * The instant at which the zone's clock shows the given wall-clock time (fields read as UTC).
 * A time shown twice (a clock going back) gives its first occurrence; a time the clock skips
 * (a clock going forward) is moved forward by the length of the gap, as maintenance schedules are.
 */
export function zoneWallClockToEpoch(wallMs: number, timeZone: string): number {
  const offsetBefore = wallClockMs(wallMs - 12 * 3600_000, timeZone) - (wallMs - 12 * 3600_000);
  const offsetAfter = wallClockMs(wallMs + 12 * 3600_000, timeZone) - (wallMs + 12 * 3600_000);
  const matches = [offsetBefore, offsetAfter]
    .map((offset) => wallMs - offset)
    .filter((epoch) => wallClockMs(epoch, timeZone) === wallMs);
  return matches.length > 0 ? Math.min(...matches) : wallMs - offsetBefore;
}

/** True when the runtime knows the time zone (an unknown one falls back to browser time everywhere). */
export function isKnownTimeZone(timeZone?: string): timeZone is string {
  return Boolean(timeZone && getDateTimeFormatter(timeZone));
}

/**
 * Formats a UTC ISO datetime string as 'YYYY-MM-DDTHH:mm' (or 'YYYY-MM-DDTHH:mm:ss' when
 * includeSeconds is true) for an <input type="datetime-local" />, on the clock of the given
 * time zone (browser time when none).
 */
export function toLocalDatetimeInputString(
  isoString?: string | null,
  timeZone?: string,
  options?: { includeSeconds?: boolean },
): string {
  if (!isoString) return '';
  const date = new Date(isoString);
  if (isNaN(date.getTime())) return '';
  const p = getDateParts(date, timeZone);
  return options?.includeSeconds
    ? `${dayKey(p)}T${p.hours}:${p.minutes}:${p.seconds}`
    : `${dayKey(p)}T${p.hours}:${p.minutes}`;
}

/**
 * Reads a 'YYYY-MM-DDTHH:mm' or 'YYYY-MM-DDTHH:mm:ss' value from an <input type="datetime-local" />
 * as a time on the clock of the given time zone (browser time when none) and returns a UTC ISO string.
 */
export function fromLocalDatetimeInputString(localString?: string | null, timeZone?: string): string | undefined {
  if (!localString || !localString.trim()) return undefined;
  const [datePart, timePart] = localString.trim().split('T');
  if (!datePart || !timePart) return undefined;
  const [year, month, day] = datePart.split('-').map(Number);
  const timeParts = timePart.split(':').map(Number);
  if (timeParts.length < 2 || timeParts.length > 3) return undefined;
  const [hours, minutes, rawSeconds] = timeParts;
  const seconds = rawSeconds ?? 0;
  if ([year, month, day, hours, minutes, seconds].some((n) => n === undefined || isNaN(n))) return undefined;
  if (isKnownTimeZone(timeZone)) {
    const wall = Date.UTC(year, month - 1, day, hours, minutes, seconds);
    if (isNaN(wall)) return undefined;
    return new Date(zoneWallClockToEpoch(wall, timeZone)).toISOString();
  }
  const d = new Date(year, month - 1, day, hours, minutes, seconds);
  if (isNaN(d.getTime())) return undefined;
  return d.toISOString();
}

/** Midnight at the start of today in the given time zone (browser time when none), as a UTC ISO string. */
export function startOfTodayIso(timeZone?: string, now: Date = new Date()): string {
  return fromLocalDatetimeInputString(`${dayKey(getDateParts(now, timeZone))}T00:00`, timeZone) as string;
}

/** The zone name shown beside a date and time input: the server zone, or "browser time" when it is unknown. */
export function timeInputZoneLabel(timeZone?: string): string {
  return isKnownTimeZone(timeZone) ? timeZone : 'browser time';
}

function dayKey(parts: DateParts): string {
  return `${parts.year}-${String(parts.month).padStart(2, '0')}-${String(parts.day).padStart(2, '0')}`;
}

/**
 * The current calendar day ('YYYY-MM-DD') in the given time zone (browser time when none is given).
 * The live stream computes it once per batch and passes it to formatStreamTimestamp.
 */
export function getTodayKey(timeZone?: string, now: Date = new Date()): string {
  return dayKey(getDateParts(now, timeZone));
}

/**
 * Formats a log timestamp for a live stream row: 'HH:mm:ss.SSS' for today, 'DD MMM HH:mm:ss' otherwise.
 * A timestamp more than 60s ahead of received_at (legacy RFC 3164 rows) falls back to received_at.
 * Pass todayKey (from getTodayKey) when formatting many rows so "today" is computed once.
 */
export function formatStreamTimestamp(
  ts: string,
  fallbackTs?: string,
  timeZone?: string,
  todayKey?: string,
): string {
  if (!ts && !fallbackTs) return '';
  try {
    let target = ts || fallbackTs || '';
    let d = new Date(cleanIsoString(target));
    if (ts && fallbackTs) {
      const dFb = new Date(cleanIsoString(fallbackTs));
      if (!isNaN(d.getTime()) && !isNaN(dFb.getTime()) && d.getTime() - dFb.getTime() > 60000) {
        target = fallbackTs;
        d = dFb;
      }
    }
    if (isNaN(d.getTime())) {
      return target;
    }

    const parts = getDateParts(d, timeZone);
    const today = todayKey ?? getTodayKey(timeZone);
    if (dayKey(parts) === today) {
      const millis = String(d.getMilliseconds()).padStart(3, '0');
      return `${parts.hours}:${parts.minutes}:${parts.seconds}.${millis}`;
    }
    const day = String(parts.day).padStart(2, '0');
    return `${day} ${MONTH_NAMES[parts.month - 1]} ${parts.hours}:${parts.minutes}:${parts.seconds}`;
  } catch {
    return ts || fallbackTs || '';
  }
}

/**
 * Formats a UTC ISO datetime string into local or configured timezone representation: 'YYYY-MM-DD HH:mm:ss' (or 'YYYY-MM-DD HH:mm' if includeSeconds is false).
 */
export function formatLocalTimestamp(
  isoString?: string | null,
  includeSeconds: boolean = true,
  timeZone?: string
): string {
  if (!isoString) return '';
  const clean = cleanIsoString(isoString);
  const date = new Date(clean);
  if (isNaN(date.getTime())) return isoString;

  const parts = getDateParts(date, timeZone);
  const base = `${dayKey(parts)} ${parts.hours}:${parts.minutes}`;
  return includeSeconds ? `${base}:${parts.seconds}` : base;
}

/**
 * Formats a timestamp into a full representation with milliseconds: 'YYYY-MM-DD HH:mm:ss.SSS'
 * respecting an optional configured timezone.
 */
export function formatFullTimestamp(
  isoString?: string | null,
  timeZone?: string
): string {
  if (!isoString) return '';
  const clean = cleanIsoString(isoString);
  const date = new Date(clean);
  if (isNaN(date.getTime())) return isoString;

  const millis = String(date.getMilliseconds()).padStart(3, '0');
  const base = formatLocalTimestamp(clean, true, timeZone);
  return `${base}.${millis}`;
}

/**
 * The UTC offset in force at a timestamp, as 'UTC+01:00', in the given time zone (browser time
 * when none, or an invalid one, is given). Worked out per timestamp, so a log from before a
 * daylight saving change shows the offset it had then. Returns '' for an unparseable value.
 */
export function formatUtcOffset(isoString?: string | null, timeZone?: string): string {
  if (!isoString) return '';
  const date = new Date(cleanIsoString(isoString));
  if (isNaN(date.getTime())) return '';

  // The zone's wall-clock fields read as if they were UTC, minus the real instant, is the offset
  const parts = getDateParts(date, timeZone);
  const wallMs = Date.UTC(
    parts.year,
    parts.month - 1,
    parts.day,
    Number(parts.hours),
    Number(parts.minutes),
    Number(parts.seconds),
  );
  const instantMs = Math.floor(date.getTime() / 1000) * 1000;
  const offsetMinutes = Math.round((wallMs - instantMs) / 60000);
  const sign = offsetMinutes >= 0 ? '+' : '-';
  const abs = Math.abs(offsetMinutes);
  return `UTC${sign}${String(Math.floor(abs / 60)).padStart(2, '0')}:${String(abs % 60).padStart(2, '0')}`;
}

/**
 * Slugifies text into an alphanumeric kebab-cased string suitable for filenames.
 */
export function slugify(text: string): string {
  return text
    .toString()
    .toLowerCase()
    .trim()
    .replace(/\s+/g, '-')
    .replace(/[^\w-]+/g, '')
    .replace(/--+/g, '-')
    .replace(/^-+/, '')
    .replace(/-+$/, '') || 'rule';
}

/**
 * Initiates a browser-native file download from a Blob.
 */
export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

/** The time zone if the runtime accepts it, else undefined (browser time). */
function usableTimeZone(timeZone?: string): string | undefined {
  return timeZone && getDateTimeFormatter(timeZone) ? timeZone : undefined;
}

/**
 * Formats a maintenance window end timestamp into a clean, human-readable time string,
 * in the given time zone (browser time when none, or an invalid one, is given).
 */
export function formatMaintenanceTime(isoString?: string | null, timeZone?: string): string {
  if (!isoString) return '';
  const d = new Date(isoString);
  if (isNaN(d.getTime())) return isoString;
  const zone = usableTimeZone(timeZone);
  const isSameDay = dayKey(getDateParts(d, zone)) === getTodayKey(zone);
  const timeStr = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', timeZone: zone });
  if (isSameDay) {
    return timeStr;
  }
  return `${d.toLocaleDateString([], { month: 'short', day: 'numeric', timeZone: zone })} ${timeStr}`;
}

/**
 * Formats a byte quantity into a human-readable size string (B, KB, MB, GB, TB, PB).
 * Handles zero and negative values defensively without returning "NaN undefined".
 */
export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) {
    return '0 B';
  }
  const k = 1024;
  const sizes = ['B', 'KB', 'MB', 'GB', 'TB', 'PB'];
  const i = Math.floor(Math.log(bytes) / Math.log(k));
  const unitIndex = Math.min(Math.max(0, i), sizes.length - 1);
  return `${parseFloat((bytes / Math.pow(k, unitIndex)).toFixed(2))} ${sizes[unitIndex]}`;
}

/**
 * Formats an ISO datetime string into human-readable date (e.g. "Oct 9, 2026").
 * Returns "Never" when input is empty or null. The day is taken in the given time zone
 * (browser time when none, or an invalid one, is given).
 */
export function formatDate(isoString?: string | null, timeZone?: string): string {
  if (!isoString) return 'Never';
  const d = new Date(isoString);
  if (isNaN(d.getTime())) return String(isoString);
  return d.toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    timeZone: usableTimeZone(timeZone),
  });
}




/**
 * How long ago a time was, as "12s ago", "5 min ago", "3 h ago" or "2 days ago" ("just now" under
 * five seconds, and for a time a little ahead of this browser's clock).
 */
export function formatAgo(isoString: string, nowMs: number = Date.now()): string {
  const then = new Date(cleanIsoString(isoString)).getTime();
  if (isNaN(then)) return '';
  const seconds = Math.floor((nowMs - then) / 1000);
  if (seconds < 5) return 'just now';
  if (seconds < 60) return `${seconds}s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours} h ago`;
  return `${Math.floor(hours / 24)} days ago`;
}
