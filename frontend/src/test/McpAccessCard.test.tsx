import { screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import { renderWithQuery } from './queryClient.tsx';
import { McpAccessCard } from '../components/settings/McpAccessCard.tsx';
import { makeSystemSettings } from './apiFixtures.ts';

vi.mock('../api/settings.ts', () => ({
  updateSettings: vi.fn(),
  fetchSettings: vi.fn(),
}));

describe('McpAccessCard', () => {
  it('leaves the switch editable when no variable sets it', () => {
    renderWithQuery(<McpAccessCard settings={makeSystemSettings({ enable_mcp: false })} onGenerateToken={vi.fn()} />);
    expect(screen.getByLabelText('Enable Model Context Protocol')).toBeEnabled();
    expect(screen.queryByTestId('env-lock')).toBeNull();
  });

  it('locks the switch LOGSHED_ENABLE_MCP sets, showing its value', () => {
    renderWithQuery(
      <McpAccessCard
        settings={makeSystemSettings({ enable_mcp: true, env_overrides: { enable_mcp: 'LOGSHED_ENABLE_MCP' } })}
        onGenerateToken={vi.fn()}
      />,
    );
    const box = screen.getByLabelText('Enable Model Context Protocol');
    expect(box).toBeChecked();
    expect(box).toBeDisabled();
    expect(screen.getByTestId('env-lock')).toHaveTextContent('Locked by LOGSHED_ENABLE_MCP');
  });
});
