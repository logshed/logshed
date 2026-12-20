import React, { useEffect, useMemo } from 'react';
import { Network } from 'lucide-react';
import { Card, CardHeader } from '../common/Card.tsx';
import { CardSaveFooter } from '../common/CardSaveFooter.tsx';
import { Checkbox, TextField } from '../common/Field.tsx';
import { EnvLock, lockedBy } from '../common/EnvLock.tsx';
import { SystemSettings } from '../../types.ts';
import { useCardSave } from './useCardSave.ts';
import { useSavedForm } from './useSavedForm.ts';

interface NetworkProxyValues {
  trusted_proxies: string;
  trust_docker_proxies: boolean;
  cookie_secure: boolean;
}

const NETWORK_PROXY_DEFAULTS: NetworkProxyValues = {
  trusted_proxies: '',
  trust_docker_proxies: false,
  cookie_secure: false,
};

const networkProxyValues = (s: SystemSettings): NetworkProxyValues => ({
  trusted_proxies: s.trusted_proxies ?? '',
  trust_docker_proxies: s.trust_docker_proxies ?? false,
  cookie_secure: s.cookie_secure ?? false,
});

export interface NetworkProxyCardProps {
  settings: SystemSettings | null;
  onSettingsSaved: () => Promise<void> | void;
  onDirtyChange?: (dirty: boolean) => void;
  saveTriggerRef?: React.MutableRefObject<(() => Promise<boolean>) | null>;
}

/** Settings > Security: reverse proxy trust and session cookie security controls. */
export const NetworkProxyCard: React.FC<NetworkProxyCardProps> = ({
  settings,
  onSettingsSaved,
  onDirtyChange,
  saveTriggerRef,
}) => {
  const savedValues = useMemo(() => (settings ? networkProxyValues(settings) : null), [settings]);
  const form = useSavedForm<NetworkProxyValues>(savedValues, NETWORK_PROXY_DEFAULTS, {
    trusted_proxies: (v) => v.trim(),
  });
  const {
    trusted_proxies: trustedProxies,
    trust_docker_proxies: trustDockerProxies,
    cookie_secure: cookieSecure,
  } = form.values;
  const isDirty = form.isDirty;
  const lock = (key: keyof NetworkProxyValues) => lockedBy(settings, key);

  const saveState = useCardSave('Failed to save network and reverse proxy settings.');

  useEffect(() => {
    onDirtyChange?.(isDirty);
  }, [isDirty, onDirtyChange]);

  const performSave = async (): Promise<boolean> => {
    if (!settings) return true;
    return saveState.save(form.changes(), { onSaved: onSettingsSaved });
  };

  useEffect(() => {
    if (saveTriggerRef) {
      saveTriggerRef.current = performSave;
    }
    return () => {
      if (saveTriggerRef) {
        saveTriggerRef.current = null;
      }
    };
  });

  const handleReset = () => {
    form.reset();
    saveState.clear();
  };

  return (
    <Card>
      <CardHeader
        icon={<Network />}
        title="Network & Reverse Proxy"
      />

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void performSave();
        }}
        className="space-y-4"
      >
        <TextField
          label="Trusted Reverse Proxies"
          help="Comma-separated IP addresses or CIDR ranges allowed to set X-Forwarded-For. Add 127.0.0.1 for a proxy or tunnel that shares LogShed's network. Changes apply at once."
          id="trusted-proxies"
          type="text"
          placeholder="10.0.0.0/8, 192.168.1.1"
          value={trustedProxies}
          onChange={(e) => form.set('trusted_proxies', e.target.value)}
          disabled={Boolean(lock('trusted_proxies'))}
          hint={lock('trusted_proxies') && <EnvLock envVar={lock('trusted_proxies')} />}
          mono
        />

        <div className="space-y-2">
          <div className="space-y-1.5">
            <Checkbox
              label="Trust Docker Bridge Networks"
              disabled={Boolean(lock('trust_docker_proxies'))}
              aria-describedby={lock('trust_docker_proxies') ? 'env-lock-trust-docker-proxies' : undefined}
              checked={trustDockerProxies}
              onChange={(e) => form.set('trust_docker_proxies', e.target.checked)}
              help="Trusts every address in the Docker subnet 172.16.0.0/12 to set X-Forwarded-For. Prefer listing your reverse proxy above. Applies at once."
            />
            {lock('trust_docker_proxies') && (
              <div>
                <EnvLock id="env-lock-trust-docker-proxies" envVar={lock('trust_docker_proxies')} />
              </div>
            )}
          </div>

          <div className="space-y-1.5">
            <Checkbox
              label="Force Secure Session Cookies"
              disabled={Boolean(lock('cookie_secure'))}
              aria-describedby={lock('cookie_secure') ? 'env-lock-cookie-secure' : undefined}
              checked={cookieSecure}
              onChange={(e) => form.set('cookie_secure', e.target.checked)}
              help="Marks the session cookie Secure, so browsers send it over HTTPS only. Turn on behind an HTTPS reverse proxy. Applies at once."
            />
            {lock('cookie_secure') && (
              <div>
                <EnvLock id="env-lock-cookie-secure" envVar={lock('cookie_secure')} />
              </div>
            )}
          </div>
        </div>

        <CardSaveFooter
          cardName="Network & Reverse Proxy"
          isDirty={isDirty}
          state={saveState}
          onDiscard={handleReset}
        />
      </form>
    </Card>
  );
};
