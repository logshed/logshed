/** The Operations sub-tabs and their canonical paths (with /rules/* kept as permanent aliases). */
export type AlertViewTab = 'rules' | 'drop-rules' | 'severity-rules' | 'history' | 'maintenance';

export const pathToAlertSubTab = (pathname: string): AlertViewTab => {
  const clean = pathname.replace(/\/+$/, '').toLowerCase();
  const sub = clean.startsWith('/operations/')
    ? clean.slice('/operations/'.length)
    : clean.startsWith('/rules/')
      ? clean.slice('/rules/'.length)
      : '';
  if (sub === 'history') {
    return 'history';
  }
  if (sub === 'drop-rules' || sub === 'drop') {
    return 'drop-rules';
  }
  // /operations itself opens the first tab
  if (sub === 'severity-rules' || sub === '') {
    return 'severity-rules';
  }
  if (sub === 'maintenance') {
    return 'maintenance';
  }
  return 'rules';
};

export const alertSubTabToPath = (subTab: AlertViewTab): string => {
  switch (subTab) {
    case 'history':
      return '/operations/history';
    case 'drop-rules':
      return '/operations/drop-rules';
    case 'severity-rules':
      return '/operations/severity-rules';
    case 'maintenance':
      return '/operations/maintenance';
    case 'rules':
    default:
      return '/operations/rules';
  }
};

/**
 * Id of the incident to open, from the `id` parameter of /operations/history or its /rules/history
 * alias (notification links set it to the alert's history record).
 */
export function parseIncidentIdFromUrl(): number | null {
  if (pathToAlertSubTab(window.location.pathname) !== 'history') return null;
  const raw = new URLSearchParams(window.location.search).get('id');
  if (!raw || !/^\d+$/.test(raw)) return null;
  const id = parseInt(raw, 10);
  return id > 0 ? id : null;
}

export function removeIncidentIdFromUrl() {
  const params = new URLSearchParams(window.location.search);
  if (!params.has('id')) return;
  params.delete('id');
  const query = params.toString();
  window.history.replaceState(null, '', query ? `${window.location.pathname}?${query}` : window.location.pathname);
}
