import type { DefaultTheme } from 'vitepress'

/** The sidebar: every published page, as [file in docs/, name]. The build fails if a page is missing here. */
type Page = [file: string, text: string]

const guides: [string, Page[]][] = [
  [
    'Start here',
    [
      ['index.md', 'Getting started'],
      ['search.md', 'Search your logs'],
      ['install.md', 'Install LogShed'],
      ['performance.md', 'Performance'],
      ['accessibility.md', 'Keyboard and accessibility'],
    ],
  ],
  [
    'Configuration',
    [
      ['configuration/overview.md', 'Configuring LogShed'],
      ['configuration/core.md', 'Retention, time zone and other basics'],
      ['configuration/syslog.md', 'Syslog and ingest'],
      ['configuration/docker.md', 'Docker log collection'],
      ['configuration/security.md', 'Security and sign-in'],
      ['configuration/reverse-proxy.md', 'Behind a reverse proxy'],
    ],
  ],
  [
    'Send logs to LogShed',
    [
      ['guides/syslog.md', 'Syslog over UDP or TCP'],
      ['guides/syslog-tls.md', 'Syslog over TLS'],
      ['guides/docker.md', 'Docker containers'],
      ['guides/host-aliases.md', 'Name your devices (host aliases)'],
      ['guides/opnsense.md', 'OPNsense'],
      ['guides/pfsense.md', 'pfSense'],
      ['guides/unifi.md', 'UniFi Network'],
      ['guides/proxmox.md', 'Proxmox VE'],
      ['guides/synology.md', 'Synology DSM'],
      ['guides/truenas.md', 'TrueNAS'],
      ['guides/unraid.md', 'Unraid'],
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
      ['spec/api/endpoints-v1.md', 'REST API'],
      ['API_SCOPES.md', 'API token scopes'],
    ],
  ],
]

/** Files whose address on the site is not their path in docs/. */
export const rewrites: Record<string, string> = {
  'API_SCOPES.md': 'api-scopes.md',
  'spec/api/endpoints-v1.md': 'api.md',
}

/** Pages that only point old links to where their text went. On the site, links to them go to the page named here. */
export const movedPages: Record<string, string> = {
  'CONFIGURATION.md': 'configuration/overview.md',
  'MCP_GUIDE.md': 'mcp/setup.md',
  'RULES_GUIDE.md': 'rules/alert-rules.md',
  'SENDING_LOGS.md': 'guides/syslog.md',
  'SINGLE_SIGN_ON.md': 'single-sign-on/setup.md',
  'spec/api.md': 'spec/api/endpoints-v1.md',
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

export const sidebar: DefaultTheme.SidebarItem[] = groups(guides)

export const pagesInSidebar = guides.flatMap(([, pages]) => pages.map(([file]) => file))
