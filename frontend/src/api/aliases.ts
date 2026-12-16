import { apiFetch } from './client.ts';
import { HostAlias, SelfReportedHosts } from '../types.ts';

/** The syslog host aliases, each with the addresses it names. */
export async function fetchAliases(): Promise<HostAlias[]> {
  return apiFetch<HostAlias[]>('/api/aliases');
}

/** Each aliased address with its host's name, for lookups by address. */
export function aliasByAddress(hosts: HostAlias[]): Record<string, string> {
  const map: Record<string, string> = {};
  for (const host of hosts) {
    for (const a of host.addresses) {
      if (a.ip && host.alias) map[a.ip] = host.alias;
    }
  }
  return map;
}

/** The host alias that names an address, if any. */
export function hostOfAddress(hosts: HostAlias[], ip: string): HostAlias | undefined {
  return hosts.find((h) => h.addresses.some((a) => a.ip === ip));
}

/** Addresses with no alias shown by a name they reported for themselves, the most recently seen first. */
export async function fetchSelfReportedHosts(): Promise<SelfReportedHosts> {
  return apiFetch<SelfReportedHosts>('/api/aliases/self-reported');
}

/**
 * Saves a host alias. With id, that host is changed and keeps exactly these addresses; without,
 * a host already called alias gets them added (keeping its notes when none are sent), or one is made.
 */
export async function saveAlias(aliasData: {
  id?: number | null;
  alias: string;
  notes?: string | null;
  ips: string[];
  certificate_names?: string[];
}): Promise<HostAlias> {
  return apiFetch<HostAlias>('/api/aliases', {
    method: 'POST',
    body: JSON.stringify(aliasData),
  });
}

export async function deleteAlias(id: number): Promise<{ status: string }> {
  return apiFetch<{ status: string }>(`/api/aliases/${id}`, {
    method: 'DELETE',
  });
}
