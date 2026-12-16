import type { SyslogTLSStatus } from '../types.ts';
import { getDateParts, MONTH_NAMES } from './formatters.ts';

/** From this many days before the certificate expires, the health dot turns amber, when the server sends no warn_from (it sends a shorter window for a short-lived certificate). */
export const TLS_EXPIRY_WARNING_DAYS = 14;

const DAY_MS = 24 * 60 * 60 * 1000;

export interface SyslogTlsView {
  /** The popover row's text, after its "Syslog TLS" label. */
  text: string;
  /** A second line: why it is off, or why renewed files were not loaded. */
  detail: string | null;
  /** Past warn_from (as the server's daily warning starts), expired, off, or renewed files not loaded: amber. */
  attention: boolean;
}

/** "14 Mar 2027", the day in the server's time zone (browser time when none is known). */
export function formatCertificateDate(iso: string, timeZone?: string): string {
  const parts = getDateParts(new Date(iso), timeZone);
  return `${parts.day} ${MONTH_NAMES[parts.month - 1]} ${parts.year}`;
}

/** What the ingestion health popover shows for syslog over TLS, and whether it needs attention. */
export function describeSyslogTls(tls: SyslogTLSStatus, timeZone?: string, nowMs: number = Date.now()): SyslogTlsView {
  if (tls.port == null) {
    const text =
      tls.error_stage === 'listen' ? 'off: its port could not be opened' : 'off: the certificate files could not be loaded';
    return { text, detail: tls.error ?? null, attention: true };
  }
  const detail =
    tls.error_stage === 'reload' && tls.error
      ? `Renewed certificate files could not be loaded, so the previous certificate is in use: ${tls.error}`
      : null;
  const notAfterMs = tls.not_after ? new Date(tls.not_after).getTime() : NaN;
  if (isNaN(notAfterMs)) {
    return { text: `port ${tls.port}`, detail, attention: detail !== null };
  }
  const date = formatCertificateDate(tls.not_after as string, timeZone);
  if (notAfterMs <= nowMs) {
    return { text: `certificate expired on ${date}`, detail, attention: true };
  }
  const warnFromMs = tls.warn_from ? new Date(tls.warn_from).getTime() : notAfterMs - TLS_EXPIRY_WARNING_DAYS * DAY_MS;
  if (nowMs > warnFromMs) {
    const days = Math.floor((notAfterMs - nowMs) / DAY_MS);
    const left = days === 0 ? 'less than a day' : days === 1 ? '1 day' : `${days} days`;
    return { text: `certificate expires in ${left}`, detail, attention: true };
  }
  return { text: `port ${tls.port} · certificate expires ${date}`, detail, attention: detail !== null };
}
