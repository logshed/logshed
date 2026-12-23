import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import { AlertPresetsModal } from '../components/alerts/AlertPresetsModal.tsx';
import { DropPresetsModal } from '../components/alerts/DropPresetsModal.tsx';
import { AlertPreset, AlertRule, DropRule } from '../types.ts';
import { alertPresetStatus } from '../utils/presetStatus.ts';
import { makeAlertPreset, makeAlertRule, makeDropPreset, makeDropRule } from './apiFixtures.ts';

const DIFFERS = 'Older version or edited copy installed';

const dropFields = { name: 'Docker Healthcheck Noise', message_pattern: 'healthcheck ok', is_regex: true, severity_threshold: 6 };
const alertFields = {
  name: 'SSH Brute-Force Detection', rule_type: 'threshold' as const, filter_app: 'sshd*',
  match_pattern: 'Failed password|invalid user', is_regex: true, threshold_count: 5,
};

const renderDrops = (rules: DropRule[]) => render(
  <DropPresetsModal
    isOpen={true}
    onClose={vi.fn()}
    presets={[makeDropPreset({ id: 'd', ...dropFields })]}
    rules={rules}
    onInstallPreset={vi.fn()}
    installingPresetId={null}
  />
);

const renderAlerts = (rules: AlertRule[]) => render(
  <AlertPresetsModal
    isOpen={true}
    onClose={vi.fn()}
    presets={[makeAlertPreset({ id: 'a', ...alertFields })]}
    rules={rules}
    channels={[]}
    presetTarget=""
    onSelectTarget={vi.fn()}
    onInstallPreset={vi.fn()}
    installingPresetId={null}
  />
);

const expectCard = (text: string, button: string) => {
  expect(screen.getByText(text)).toBeInTheDocument();
  expect(screen.getByRole('button', { name: button })).toBeInTheDocument();
};

describe('installed state of a drop preset', () => {
  it('offers Install Rule when no rule has its name or filters', () => {
    renderDrops([makeDropRule({ name: 'Other', message_pattern: 'x' })]);
    expectCard('Instant 1-click filter', 'Install Rule');
  });

  it('shows a rule with the same filters as installed, whatever its name', () => {
    renderDrops([makeDropRule({ ...dropFields, name: 'Renamed' })]);
    expectCard('Rule already configured', 'Install Again');
  });

  it.each([
    ['pattern', { message_pattern: 'healthcheck|health_status' }],
    ['severity', { severity_threshold: null }],
    ['hosts', { source_pattern: 'nas' }],
  ])('says so when the rule with its name has another %s', (_field, change) => {
    renderDrops([makeDropRule({ ...dropFields, ...change })]);
    expectCard(DIFFERS, 'Install Again');
  });

  it('shows the current version as installed while the old rule is still there', () => {
    renderDrops([makeDropRule({ ...dropFields, message_pattern: 'healthcheck' }), makeDropRule({ id: 2, ...dropFields })]);
    expectCard('Rule already configured', 'Install Again');
  });
});

describe('installed state of an alert preset', () => {
  it('offers Install Rule when no rule has its name', () => {
    renderAlerts([makeAlertRule({ ...alertFields, name: 'Other' })]);
    expectCard('Instant 1-click activation', 'Install Rule');
  });

  it('shows an unchanged rule as installed, also with another channel, cooldown or AI setting', () => {
    renderAlerts([makeAlertRule({ ...alertFields, channel_id: 4, cooldown_seconds: 900, ai_enrichment: false, notify: false })]);
    expectCard('Preset already installed', 'Install Again');
  });

  it.each([
    ['app filter', { filter_app: 'sshd' }],
    ['pattern', { match_pattern: 'Failed password' }],
    ['threshold', { threshold_count: 20 }],
  ])('says so when the rule with its name has another %s', (_field, change) => {
    renderAlerts([makeAlertRule({ ...alertFields, ...change })]);
    expectCard(DIFFERS, 'Install Again');
  });

  it.each<[string, Partial<AlertPreset>, Partial<AlertRule>]>([
    ['a quiet-source preset', { rule_type: 'silence', filter_app: 'a,b', threshold_count: 4, match_pattern: 'x' }, { rule_type: 'silence', filter_app: 'a, b' }],
    ['a new-pattern preset', { rule_type: 'new_pattern', match_pattern: 'x' }, { rule_type: 'new_pattern', filter_severity: 3 }],
    ['a host list', { filter_host: 'nas,pve*' }, { filter_host: 'nas, pve*' }],
  ])('recognises %s as the server stores it', (_case, preset, rule) => {
    expect(alertPresetStatus(makeAlertPreset({ name: 'P', ...preset }), [makeAlertRule({ name: 'P', ...rule })])).toBe('same');
  });
});
