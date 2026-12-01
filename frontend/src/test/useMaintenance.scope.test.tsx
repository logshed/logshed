import { act, renderHook } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import * as alertsApi from '../api/alerts.ts';
import { useMaintenance } from '../components/alerts/useMaintenance.ts';
import { EMPTY_MAINTENANCE_SCOPE } from '../components/alerts/MaintenanceScopeFields.tsx';
import type { MaintenanceWindowResponse } from '../types.ts';
import { makeMaintenanceWindowResponse } from './apiFixtures.ts';

const STARTED: MaintenanceWindowResponse = makeMaintenanceWindowResponse({ active: true, until: '2030-01-01T00:00:00Z', schedules: [] });

describe('useMaintenance targets', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(alertsApi, 'fetchMaintenanceWindow').mockResolvedValue(makeMaintenanceWindowResponse({ active: false, until: null, schedules: [] }));
  });

  const setup = () =>
    renderHook(() => useMaintenance({ serverTimezone: 'UTC', onFeedback: vi.fn(), onHistoryChanged: vi.fn() }));

  it('sends silence_alerts with targets, then resets targets for the next session', async () => {
    const setSpy = vi.spyOn(alertsApi, 'setMaintenanceWindow').mockResolvedValue(STARTED);
    const { result } = setup();
    act(() => result.current.setScope({ targetHost: ' nas ', targetApp: '' }));
    await act(async () => {
      await result.current.setPreset(1);
    });
    expect(setSpy).toHaveBeenCalledWith(expect.any(String), {
      log_handling: 'silence_alerts',
      target_host: 'nas',
      target_app: null,
    });
    expect(result.current.scope).toEqual(EMPTY_MAINTENANCE_SCOPE);
  });

  it('needs no confirmation to silence every alert', async () => {
    const setSpy = vi.spyOn(alertsApi, 'setMaintenanceWindow').mockResolvedValue(STARTED);
    const { result } = setup();
    await act(async () => {
      await result.current.setPreset(1);
    });
    expect(setSpy).toHaveBeenCalledWith(expect.any(String), {
      log_handling: 'silence_alerts',
      target_host: null,
      target_app: null,
    });
  });

  it('saves a schedule with silence_alerts and its targets', async () => {
    const saveSpy = vi.spyOn(alertsApi, 'updateMaintenanceSchedules').mockResolvedValue(STARTED);
    const { result } = setup();
    await act(async () => {
      await result.current.saveSchedule(
        {
          name: 'Backup', recurrence: 'daily', startTime: '03:00', durationMinutes: 30, dayOfWeek: 0, dayOfMonth: 1,
          enabled: true, scope: { targetHost: '', targetApp: 'restic' },
        },
        null
      );
    });
    expect(saveSpy).toHaveBeenCalledWith([
      expect.objectContaining({ name: 'Backup', log_handling: 'silence_alerts', target_app: 'restic', target_host: null }),
    ]);
  });
});
