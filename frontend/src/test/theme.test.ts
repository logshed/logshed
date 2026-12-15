import { readFileSync } from 'node:fs';
import path from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  applySavedTheme,
  applyTheme,
  onSavedThemeChange,
  readThemeChoice,
  resolveTheme,
  startTheme,
  writeThemeChoice,
} from '../utils/theme.ts';

/** A device whose light-or-dark setting the test can change, with the listeners the page added. */
function fakeDevice(prefersLight: boolean) {
  const listeners = new Set<() => void>();
  const query = {
    matches: prefersLight,
    addEventListener: (_: string, fn: () => void) => listeners.add(fn),
    removeEventListener: (_: string, fn: () => void) => listeners.delete(fn),
  };
  vi.spyOn(window, 'matchMedia').mockImplementation(() => query as unknown as MediaQueryList);
  return {
    listeners,
    set(light: boolean) {
      query.matches = light;
      listeners.forEach((fn) => fn());
    },
  };
}

const themeAttr = () => document.documentElement.dataset.theme;

beforeEach(() => {
  window.localStorage.clear();
  document.documentElement.dataset.theme = 'dark';
});

afterEach(() => {
  applyTheme('dark');
  vi.restoreAllMocks();
});

describe('theme choice', () => {
  it('is Dark until one is saved, and ignores a stored value it does not know', () => {
    expect(readThemeChoice()).toBe('dark');
    window.localStorage.setItem('logshed.theme', '"sepia"');
    expect(readThemeChoice()).toBe('dark');
    writeThemeChoice('system');
    expect(window.localStorage.getItem('logshed.theme')).toBe('"system"');
    expect(readThemeChoice()).toBe('system');
  });

  it('resolves Follow the device from the device setting', () => {
    const device = fakeDevice(true);
    expect(resolveTheme('system')).toBe('light');
    device.set(false);
    expect(resolveTheme('system')).toBe('dark');
    expect(resolveTheme('light')).toBe('light');
  });

  it('follows the device while Follow the device is shown, and stops after another pick', () => {
    const device = fakeDevice(false);
    applyTheme('system');
    expect(themeAttr()).toBe('dark');
    device.set(true);
    expect(themeAttr()).toBe('light');

    applyTheme('dark');
    expect(device.listeners.size).toBe(0);
    device.set(true);
    expect(themeAttr()).toBe('dark');
  });

  it('applies the saved choice', () => {
    writeThemeChoice('light');
    applySavedTheme();
    expect(themeAttr()).toBe('light');
  });
});

describe('saved theme', () => {
  it('holds a choice storage did not keep until the page reloads', () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('QuotaExceededError');
    });
    writeThemeChoice('light');
    expect(readThemeChoice()).toBe('light');
    applySavedTheme();
    expect(themeAttr()).toBe('light');

    vi.restoreAllMocks();
    writeThemeChoice('dark');
    expect(readThemeChoice()).toBe('dark');
  });

  it('follows a theme saved in another tab unless a preview is shown', () => {
    startTheme();
    const listener = vi.fn();
    const stop = onSavedThemeChange(listener);
    const saveInOtherTab = (value: string) => {
      window.localStorage.setItem('logshed.theme', value);
      window.dispatchEvent(new StorageEvent('storage', { key: 'logshed.theme' }));
    };

    saveInOtherTab('"light"');
    expect(themeAttr()).toBe('light');
    expect(listener).toHaveBeenLastCalledWith('light', 'dark');

    applyTheme('dark');
    saveInOtherTab('"system"');
    expect(themeAttr()).toBe('dark');
    expect(listener).toHaveBeenLastCalledWith('system', 'light');

    stop();
    saveInOtherTab('"dark"');
    expect(listener).toHaveBeenCalledTimes(2);
  });
});

describe('theme-boot.js', () => {
  const source = readFileSync(path.resolve(import.meta.dirname, '../../public/theme-boot.js'), 'utf8');
  const runBoot = () => new Function(source)();

  it('sets the saved theme, or dark when none or an unknown one is saved', () => {
    document.documentElement.removeAttribute('data-theme');
    runBoot();
    expect(themeAttr()).toBe('dark');

    window.localStorage.setItem('logshed.theme', '"light"');
    runBoot();
    expect(themeAttr()).toBe('light');

    window.localStorage.setItem('logshed.theme', 'not json');
    runBoot();
    expect(themeAttr()).toBe('dark');
  });

  it('resolves Follow the device as the app does', () => {
    fakeDevice(true);
    window.localStorage.setItem('logshed.theme', '"system"');
    runBoot();
    expect(themeAttr()).toBe('light');
  });
});
