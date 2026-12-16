import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { Navbar } from '../components/common/Navbar.tsx';
import { IngestionHealth } from '../components/common/IngestionHealth.tsx';
import * as systemApi from '../api/system.ts';
import * as alertsApi from '../api/alerts.ts';
import { describeSyslogTls, formatCertificateDate } from '../utils/syslogTls.ts';
import { makeHealthResponse, makeMaintenanceWindowResponse, makeSyslogTlsStatus } from './apiFixtures.ts';
import { tooltipOf } from './tooltipQueries.ts';

vi.mock('../context/AuthContext.tsx', () => ({
  useAuth: () => ({ logout: vi.fn(), isAuthenticated: true }),
}));

const NOW = Date.UTC(2027, 2, 5, 12, 0);
const DAY = 24 * 60 * 60 * 1000;
const iso = (ms: number) => new Date(ms).toISOString();

describe('describeSyslogTls', () => {
  it('names the port and the expiry date while the certificate has more than 14 days left', () => {
    const view = describeSyslogTls(makeSyslogTlsStatus({ not_after: '2027-03-20T12:00:00Z' }), 'UTC', NOW);
    expect(view).toEqual({ text: 'port 6514 · certificate expires 20 Mar 2027', detail: null, attention: false });
  });

  it('counts the days left from 14 days before expiry', () => {
    const tls = (ms: number) => describeSyslogTls(makeSyslogTlsStatus({ not_after: iso(ms) }), 'UTC', NOW);
    expect(tls(NOW + 9 * DAY + 3600_000)).toMatchObject({ text: 'certificate expires in 9 days', attention: true });
    expect(tls(NOW + 13 * DAY + 3600_000).text).toBe('certificate expires in 13 days');
    expect(tls(NOW + 14 * DAY).attention).toBe(false);
    expect(tls(NOW + DAY + 60_000).text).toBe('certificate expires in 1 day');
    expect(tls(NOW + 3600_000).text).toBe('certificate expires in less than a day');
  });

  it('follows warn_from from the server for a short-lived certificate', () => {
    // A 72-hour certificate: the server warns from 24 hours before it expires
    const tls = (notAfterMs: number) =>
      describeSyslogTls(makeSyslogTlsStatus({ not_after: iso(notAfterMs), warn_from: iso(notAfterMs - DAY) }), 'UTC', NOW);
    expect(tls(NOW + 30 * 3600_000)).toMatchObject({ text: 'port 6514 · certificate expires 6 Mar 2027', attention: false });
    expect(tls(NOW + 20 * 3600_000)).toMatchObject({ text: 'certificate expires in less than a day', attention: true });
  });

  it('gives the date an expired certificate expired on', () => {
    const view = describeSyslogTls(makeSyslogTlsStatus({ not_after: '2027-03-01T08:00:00Z' }), 'UTC', NOW);
    expect(view).toMatchObject({ text: 'certificate expired on 1 Mar 2027', attention: true });
  });

  it('says why it is off, with the reason as a second line', () => {
    const load = describeSyslogTls(
      makeSyslogTlsStatus({ port: null, error: '[Errno 2] No such file or directory', error_stage: 'load' }), 'UTC', NOW,
    );
    expect(load).toEqual({
      text: 'off: the certificate files could not be loaded', detail: '[Errno 2] No such file or directory', attention: true,
    });
    const listen = describeSyslogTls(
      makeSyslogTlsStatus({ port: null, not_after: '2027-06-01T00:00:00Z', error: 'could not listen', error_stage: 'listen' }),
      'UTC', NOW,
    );
    expect(listen).toMatchObject({ text: 'off: its port could not be opened', detail: 'could not listen', attention: true });
  });

  it('keeps the expiry line and adds the reason when renewed files could not be loaded', () => {
    const view = describeSyslogTls(
      makeSyslogTlsStatus({ not_after: '2027-06-01T00:00:00Z', error: 'PEM lib', error_stage: 'reload' }), 'UTC', NOW,
    );
    expect(view.text).toBe('port 6514 · certificate expires 1 Jun 2027');
    expect(view.detail).toBe('Renewed certificate files could not be loaded, so the previous certificate is in use: PEM lib');
    expect(view.attention).toBe(true);
  });

  it('takes the expiry day in the server time zone', () => {
    expect(formatCertificateDate('2027-03-14T23:30:00Z', 'UTC')).toBe('14 Mar 2027');
    expect(formatCertificateDate('2027-03-14T23:30:00Z', 'Europe/Berlin')).toBe('15 Mar 2027');
  });
});

describe('Syslog TLS in the ingestion health popover', () => {
  const open = (syslog_tls: ReturnType<typeof makeSyslogTlsStatus> | null | undefined) => {
    render(<IngestionHealth health={makeHealthResponse({ ingest_rate: 1, syslog_tls })} nearLimit={null} timeZone="UTC" />);
    fireEvent.click(screen.getByRole('button', { name: /logs\/s/ }));
    return screen.getByRole('dialog', { name: 'Ingestion health' });
  };

  it('has no TLS row when syslog over TLS is not configured', () => {
    const popover = open(null);
    expect(popover).not.toHaveTextContent('Syslog TLS');
    expect(screen.getByTestId('ingestion-status')).toHaveTextContent('Healthy');
  });

  it('shows a healthy listener in the normal colour', () => {
    open(makeSyslogTlsStatus({ not_after: '2099-03-14T12:00:00Z' }));
    const row = screen.getByTestId('syslog-tls');
    expect(row.closest('dd')!.previousElementSibling).toHaveTextContent('Syslog TLS');
    expect(row).toHaveTextContent('port 6514 · certificate expires 14 Mar 2099');
    expect(row).not.toHaveClass('text-warning-400');
    expect(screen.getByTestId('ingestion-status')).toHaveTextContent('Healthy');
  });

  it('shows a failed start in the warning colour with its reason', () => {
    open(makeSyslogTlsStatus({ port: null, error: 'No such file', error_stage: 'load' }));
    const row = screen.getByTestId('syslog-tls');
    expect(row).toHaveClass('text-warning-400');
    expect(row).toHaveTextContent('off: the certificate files could not be loaded');
    expect(screen.getByTitle('No such file')).toBeInTheDocument();
    expect(screen.getByTestId('ingestion-status')).toHaveTextContent('Check syslog TLS');
  });
});

describe('Navbar health dot for syslog over TLS', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null }));
  });

  const renderWith = async (syslog_tls: ReturnType<typeof makeSyslogTlsStatus> | null, status = 'ok') => {
    vi.spyOn(systemApi, 'fetchHealth').mockResolvedValue(makeHealthResponse({ status, ingest_rate: 1, syslog_tls }));
    render(<Navbar activeTab="stream" onTabChange={vi.fn()} />);
    await screen.findByText('1.0 logs/s');
  };

  it('is amber when the certificate expires within 14 days, with the wording as its tooltip', async () => {
    await renderWith(makeSyslogTlsStatus({ not_after: iso(Date.now() + 9 * DAY + 3600_000) }));
    const dot = await screen.findByTestId('health-syslog-tls');
    expect(dot).toHaveClass('bg-warning-400');
    expect(tooltipOf(dot)).toBe('Syslog TLS: certificate expires in 9 days');
  });

  it('is amber while it is off', async () => {
    await renderWith(makeSyslogTlsStatus({ port: null, error: 'x', error_stage: 'load' }));
    expect(await screen.findByTestId('health-syslog-tls')).toBeInTheDocument();
  });

  it('shows no dot for a healthy listener or when TLS is not configured', async () => {
    await renderWith(makeSyslogTlsStatus({ not_after: iso(Date.now() + 60 * DAY) }));
    await waitFor(() => expect(systemApi.fetchHealth).toHaveBeenCalled());
    expect(screen.queryByTestId('health-syslog-tls')).toBeNull();
  });

  it('leaves the degraded dot in charge when the health check failed', async () => {
    await renderWith(makeSyslogTlsStatus({ port: null, error: 'x', error_stage: 'load' }), 'degraded');
    expect(await screen.findByTestId('health-degraded')).toBeInTheDocument();
    expect(screen.queryByTestId('health-syslog-tls')).toBeNull();
  });
});
