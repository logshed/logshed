import type { DefaultTheme } from 'vitepress'

/** The sidebar: every published page, as [file in docs/, name]. The build fails if a page is missing here. */
type Page = [file: string, text: string]

const guides: [string, Page[]][] = [
  [
    'Start here',
    [
      ['index.md', 'Getting Started'],
      ['install.md', 'Install LogShed'],
      ['performance.md', 'Performance'],
    ],
  ],
  [
    'Configuration',
    [
      ['configuration/overview.md', 'Configuring LogShed'],
      ['configuration/core.md', 'Core, storage, MCP and advanced'],
      ['configuration/syslog.md', 'Syslog and ingest'],
      ['configuration/docker.md', 'Docker log tailing'],
      ['configuration/security.md', 'Security and sign-in'],
    ],
  ],
  [
    'Send logs to LogShed',
    [
      ['guides/syslog.md', 'Syslog over UDP or TCP'],
      ['guides/syslog-tls.md', 'Syslog over TLS'],
      ['guides/docker.md', 'Docker containers'],
      ['guides/opnsense.md', 'OPNsense'],
      ['guides/pfsense.md', 'pfSense'],
      ['guides/unifi.md', 'UniFi Network'],
      ['guides/proxmox.md', 'Proxmox VE'],
      ['guides/synology.md', 'Synology DSM'],
      ['guides/truenas.md', 'TrueNAS'],
      ['guides/home-assistant.md', 'Home Assistant'],
      ['guides/linux.md', 'Linux'],
      ['guides/http-ingest.md', 'HTTP ingest API'],
    ],
  ],
  [
    'Alerts and rules',
    [
      ['rules/alert-rules.md', 'Alert rules'],
      ['rules/alert-examples.md', 'Alert rule examples'],
      ['rules/quiet-and-rate-rules.md', 'Quiet source and rate spike rules'],
      ['rules/drop-rules.md', 'Drop rules'],
      ['rules/severity-rules.md', 'Severity rules'],
      ['rules/presets.md', 'Rule presets'],
      ['rules/maintenance-windows.md', 'Maintenance windows'],
      ['rules/daily-digest.md', 'Daily digest'],
    ],
  ],
  [
    'Data and upgrades',
    [
      ['configuration/data-folder.md', 'The data folder'],
      ['configuration/backups.md', 'Backups'],
      ['configuration/upgrading.md', 'Upgrading and going back'],
      ['configuration/moving-servers.md', 'Moving to another server'],
    ],
  ],
  [
    'Single sign-on',
    [
      ['single-sign-on/setup.md', 'Set up single sign-on'],
      ['single-sign-on/providers.md', 'Providers'],
      ['single-sign-on/troubleshooting.md', 'Troubleshooting'],
    ],
  ],
  [
    'AI and API',
    [
      ['configuration/ai.md', 'Set up an AI provider'],
      ['mcp/setup.md', 'Connect an AI assistant (MCP)'],
      ['mcp/clients.md', 'MCP clients'],
      ['mcp/tools.md', 'MCP tools, resources and prompts'],
      ['API_SCOPES.md', 'API token scopes'],
    ],
  ],
]

const reference: [string, Page[]][] = [
  ['Technical reference', [['SPEC.md', 'Overview'], ['spec/deployment.md', 'Deployment']]],
  [
    'Architecture',
    [
      ['spec/architecture/processes.md', 'Processes and workers'],
      ['spec/architecture/startup.md', 'Start-up'],
      ['spec/architecture/configuration.md', 'Configuration'],
    ],
  ],
  [
    'Database',
    [
      ['spec/database/overview.md', 'Overview'],
      ['spec/database/log-store.md', 'The log store'],
      ['spec/database/day-files.md', 'Day files'],
      ['spec/database/indexing.md', 'Indexing and connections'],
      ['spec/database/retention.md', 'Retention and metrics'],
      ['spec/database/backups.md', 'Backups'],
      ['spec/database/migrations-v1-v2.md', 'Migrations v1 and v2'],
      ['spec/database/migrations-v3.md', 'Migration v3'],
      ['spec/database/migrations-v4-v6.md', 'Migrations v4 to v6'],
    ],
  ],
  [
    'Ingestion pipeline',
    [
      ['spec/pipeline/syslog.md', 'Syslog and HTTP ingest'],
      ['spec/pipeline/docker.md', 'Docker ingestion'],
      ['spec/pipeline/queue.md', 'Queue, rules and storing'],
    ],
  ],
  [
    'AI analysis',
    [
      ['spec/ai-engine/analysis.md', 'Analysis'],
      ['spec/ai-engine/providers.md', 'Providers and redaction'],
    ],
  ],
  [
    'Security',
    [
      ['spec/security/sign-in.md', 'Sign-in and sessions'],
      ['spec/security/secrets.md', 'Secrets and connections'],
      ['spec/security/api-tokens.md', 'API tokens and permissions'],
      ['spec/security/web.md', 'Web protections'],
    ],
  ],
  [
    'API',
    [
      ['spec/api/conventions.md', 'Conventions'],
      ['spec/api/endpoints-v1.md', 'External REST API v1'],
      ['spec/api/endpoints-logs.md', 'Logs, patterns and views'],
      ['spec/api/endpoints-alerts.md', 'Alerts and notifications'],
      ['spec/api/endpoints-rules.md', 'Severity and drop rules'],
      ['spec/api/endpoints-settings.md', 'Sign-in, tokens and settings'],
      ['spec/api/endpoints-system.md', 'System'],
      ['spec/api/mcp.md', 'MCP server'],
      ['spec/api/ai.md', 'AI and stream events'],
    ],
  ],
  [
    'Frontend',
    [
      ['spec/frontend/overview.md', 'Overview'],
      ['spec/frontend/console-stream.md', 'Console: live stream'],
      ['spec/frontend/console-search.md', 'Console: search and filters'],
      ['spec/frontend/console-patterns.md', 'Console: patterns and histogram'],
      ['spec/frontend/log-details.md', 'Console: log details'],
      ['spec/frontend/operations.md', 'Operations'],
      ['spec/frontend/ai-analysis.md', 'AI analysis dialog'],
      ['spec/frontend/storage.md', 'Storage'],
      ['spec/frontend/settings.md', 'Settings'],
      ['spec/frontend/components.md', 'Shared components'],
      ['spec/frontend/theme.md', 'Theme and layout'],
    ],
  ],
]

/** Files whose address on the site is not their path in docs/. */
export const rewrites: Record<string, string> = {
  'API_SCOPES.md': 'api-scopes.md',
  'SPEC.md': 'spec/index.md',
}

/** Pages that only point old links to where their text went. On the site, links to them go to the page named here. */
export const movedPages: Record<string, string> = {
  'CONFIGURATION.md': 'configuration/overview.md',
  'MCP_GUIDE.md': 'mcp/setup.md',
  'RULES_GUIDE.md': 'rules/alert-rules.md',
  'SENDING_LOGS.md': 'guides/syslog.md',
  'SINGLE_SIGN_ON.md': 'single-sign-on/setup.md',
  'spec/ai-engine.md': 'SPEC.md',
  'spec/api.md': 'spec/api/conventions.md',
  'spec/architecture.md': 'SPEC.md',
  'spec/database.md': 'SPEC.md',
  'spec/frontend.md': 'SPEC.md',
  'spec/pipeline.md': 'SPEC.md',
  'spec/security.md': 'SPEC.md',
}

/** The address of a file in docs/, such as /guides/syslog. */
export function address(file: string): string {
  return '/' + (rewrites[file] ?? file).replace(/\.md$/, '').replace(/(^|\/)index$/, '$1')
}

function groups(sections: [string, Page[]][]): DefaultTheme.SidebarItem[] {
  return sections.map(([text, pages]) => ({
    text,
    items: pages.map(([file, name]) => ({ text: name, link: address(file) })),
  }))
}

export const sidebar: DefaultTheme.SidebarMulti = {
  // On a phone this menu is all a reader sees, so it needs its own way back
  '/spec/': [{ text: '← Back to the guides', link: address('index.md') }, ...groups(reference)],
  '/': [
    ...groups(guides),
    { text: 'For developers', items: [{ text: 'Technical reference', link: address('SPEC.md') }] },
  ],
}

export const pagesInSidebar = [...guides, ...reference].flatMap(([, pages]) => pages.map(([file]) => file))
