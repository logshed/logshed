import { AlertPreset, AlertRule, DropPreset, DropRule } from '../types.ts';

/**
 * Whether a preset is among the installed rules: `same` when a rule matches exactly what the preset
 * matches today, `differs` when a rule with its name does not (installed from an older version of the
 * preset, or edited since; a rule does not record which), `none` otherwise.
 */
export type PresetStatus = 'none' | 'same' | 'differs';

/** A comma-separated list as the server stores it, so "a,b" and "a, b" compare as equal. */
const listKey = (text: string | null): string =>
  (text ?? '').split(',').map((part) => part.trim()).filter(Boolean).join(', ');

const nameKey = (name: string | null): string => (name ?? '').trim().toLowerCase();

function statusOf<R extends { name: string | null }>(name: string, rules: R[], isSame: (rule: R) => boolean): PresetStatus {
  if (rules.some(isSame)) return 'same';
  return rules.some((rule) => nameKey(rule.name) === nameKey(name)) ? 'differs' : 'none';
}

export function dropPresetStatus(preset: DropPreset, rules: DropRule[]): PresetStatus {
  // The server stores an empty message pattern as "*"
  const key = (r: DropPreset | DropRule) => JSON.stringify([
    listKey(r.source_pattern), listKey(r.app_pattern), r.message_pattern || '*', r.is_regex, r.severity_threshold,
  ]);
  return statusOf(preset.name, rules, (rule) => key(rule) === key(preset));
}

/**
 * Compares what makes the rule fire. The target channel, cooldown, AI diagnosis and recovery notice
 * are left out: people set those to taste, and they do not make the rule out of date.
 */
export function alertPresetStatus(preset: AlertPreset, rules: AlertRule[]): PresetStatus {
  const key = (r: AlertPreset | AlertRule) => {
    const common = [r.rule_type, listKey(r.filter_app), listKey(r.filter_host), r.window_seconds, r.group_by];
    // The server clears the fields these two types do not use, and gives a new-pattern rule a severity
    if (r.rule_type === 'silence') return JSON.stringify(common);
    if (r.rule_type === 'new_pattern') return JSON.stringify([...common, r.filter_severity ?? 3]);
    return JSON.stringify([...common, r.filter_severity, r.match_pattern || null, r.is_regex, r.threshold_count]);
  };
  return statusOf(preset.name, rules, (rule) => nameKey(rule.name) === nameKey(preset.name) && key(rule) === key(preset));
}
