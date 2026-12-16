import React, { useEffect, useMemo, useState } from 'react';
import { AlertCircle, AlertTriangle, Check, Info, KeyRound, Play } from 'lucide-react';
import { MASKED_SECRET, testOidcProvider } from '../../api/settings.ts';
import type { OIDCSettings, OIDCTestResponse } from '../../api/generated.ts';
import { SystemSettings } from '../../types.ts';
import { Button } from '../common/Button.tsx';
import { Card, CardHeader } from '../common/Card.tsx';
import { CardSaveFooter } from '../common/CardSaveFooter.tsx';
import { CopyButton } from '../common/CopyButton.tsx';
import { Checkbox, TextField } from '../common/Field.tsx';
import { useCardSave } from './useCardSave.ts';
import { useSavedForm } from './useSavedForm.ts';

interface SsoValues {
  oidc_enabled: boolean;
  oidc_issuer_url: string;
  oidc_client_id: string;
  oidc_client_secret: string;
  oidc_provider_name: string;
  oidc_allowed_groups: string;
  oidc_scopes: string;
  oidc_groups_claim: string;
  oidc_disable_password_login: boolean;
  oidc_auto_redirect: boolean;
}

const SSO_DEFAULTS: SsoValues = {
  oidc_enabled: false,
  oidc_issuer_url: '',
  oidc_client_id: '',
  oidc_client_secret: '',
  oidc_provider_name: '',
  oidc_allowed_groups: '',
  oidc_scopes: '',
  oidc_groups_claim: '',
  oidc_disable_password_login: false,
  oidc_auto_redirect: false,
};

// When oidc_enabled is null (unset), SSO is on whenever configured (backwards-compatible with
// env-only setups). A switch shows what applies without the environment's false: the stored value,
// else the environment's. Only a switch the user changes is sent, so an untouched one keeps
// following the environment.
const ssoValues = (o: OIDCSettings): SsoValues => ({
  oidc_enabled: o.oidc_enabled ?? (o.enabled || Boolean(o.problem)),
  oidc_issuer_url: o.issuer_url,
  oidc_client_id: o.client_id,
  oidc_client_secret: o.client_secret,
  oidc_provider_name: o.provider_name,
  oidc_allowed_groups: o.allowed_groups,
  oidc_scopes: o.scopes,
  oidc_groups_claim: o.groups_claim,
  oidc_disable_password_login: o.disable_password_login ?? o.env?.disable_password_login ?? false,
  oidc_auto_redirect: o.auto_redirect ?? o.env?.auto_redirect ?? false,
});

const trim = (v: string) => v.trim();

export interface SingleSignOnCardProps {
  settings: SystemSettings | null;
  onSettingsSaved: () => Promise<void> | void;
  onDirtyChange?: (dirty: boolean) => void;
  saveTriggerRef?: React.MutableRefObject<(() => Promise<boolean>) | null>;
}

/** Settings > Security: sign-in through an OpenID Connect provider. */
export const SingleSignOnCard: React.FC<SingleSignOnCardProps> = ({
  settings,
  onSettingsSaved,
  onDirtyChange,
  saveTriggerRef,
}) => {
  const oidc = settings?.oidc ?? null;
  const env = oidc?.env;
  const savedValues = useMemo(() => (oidc ? ssoValues(oidc) : null), [oidc]);
  const form = useSavedForm<SsoValues>(savedValues, SSO_DEFAULTS, {
    oidc_issuer_url: trim,
    oidc_client_id: trim,
    oidc_provider_name: trim,
    oidc_allowed_groups: trim,
    oidc_scopes: trim,
    oidc_groups_claim: trim,
  });
  const v = form.values;
  const isDirty = form.isDirty;
  const saveState = useCardSave('Failed to save the single sign-on settings.');
  const [testing, setTesting] = useState(false);
  const [testResult, setTestResult] = useState<OIDCTestResponse | null>(null);

  useEffect(() => {
    onDirtyChange?.(isDirty);
  }, [isDirty, onDirtyChange]);

  const performSave = async (): Promise<boolean> => {
    if (!settings) return true;
    const payload: Partial<SsoValues> = { ...form.changes() };
    // When oidc_enabled is still unset (null) and the toggle stays unchecked while saving edits,
    // send oidc_enabled: false so saving provider fields does not implicitly turn SSO on.
    if (
      oidc?.oidc_enabled === null &&
      !v.oidc_enabled &&
      Object.keys(payload).length > 0 &&
      payload.oidc_enabled === undefined
    ) {
      payload.oidc_enabled = false;
    }
    return saveState.save(payload, {
      onSaved: async () => {
        await onSettingsSaved();
        // Drop local edits after a successful reload: a newly saved client secret returns
        // masked from the server, so comparing with the reloaded value alone would keep it dirty.
        form.reset();
      },
    });
  };

  useEffect(() => {
    if (saveTriggerRef) saveTriggerRef.current = performSave;
    return () => {
      if (saveTriggerRef) saveTriggerRef.current = null;
    };
  });

  const handleTest = async () => {
    setTesting(true);
    setTestResult(null);
    try {
      setTestResult(
        await testOidcProvider({
          issuer_url: v.oidc_issuer_url.trim(),
          client_id: v.oidc_client_id.trim(),
          client_secret: v.oidc_client_secret === MASKED_SECRET ? null : v.oidc_client_secret,
        }),
      );
    } catch (err: any) {
      setTestResult({ ok: false, message: err?.message || 'The test could not run.' });
    } finally {
      setTesting(false);
    }
  };

  const envSet = Boolean(
    env &&
      (env.issuer_url || env.client_id || env.client_secret_set || env.scopes || env.provider_name ||
        env.allowed_groups || env.groups_claim),
  );
  const passwordLockedOn = env?.disable_password_login === false;
  const redirectLockedOff = env?.auto_redirect === false;
  const hasSavedSecret = Boolean(oidc?.client_secret);

  return (
    <Card>
      <CardHeader
        icon={<KeyRound />}
        title="Single Sign-On (OIDC)"
        help="Sign in through an OpenID Connect provider such as Authelia, Authentik, Keycloak or Pocket ID. LogShed still has one admin: anyone the provider lets in (in an allowed group, when you name groups) signs in as that admin."
      />

      <form
        onSubmit={(e) => {
          e.preventDefault();
          void performSave();
        }}
        className="space-y-5"
      >
        <div className="space-y-3">
          <Checkbox
            label="Enable Single Sign-On"
            checked={v.oidc_enabled}
            onChange={(e) => form.set('oidc_enabled', e.target.checked)}
            help="Allow signing in through your OpenID Connect provider. Turning this off keeps your saved settings below and keeps password sign-in enabled."
          />

          {oidc && <SsoStatus oidc={oidc} />}
        </div>

        <div className="space-y-1.5">
          <p className="text-xs text-fg-soft">Redirect URI to register at the provider:</p>
          {oidc?.redirect_uri ? (
            <div className="flex items-center gap-2 min-w-0">
              <code className="text-xs font-mono text-accent-400 wrap-anywhere min-w-0">{oidc.redirect_uri}</code>
              <CopyButton text={oidc.redirect_uri} title="Copy the redirect URI" />
            </div>
          ) : (
            <p className="text-xs text-warning-300">
              {settings?.app_url?.trim()
                ? 'Update the Public Instance URL in Settings > Application to a root http:// or https:// URL with no sub-path to build the redirect URI.'
                : 'Set the Public Instance URL in Settings > Application first: the redirect URI is built from it.'}
            </p>
          )}
        </div>

        {envSet && (
          <p className="text-xs text-fg-muted flex items-start gap-2">
            <Info className="w-3.5 h-3.5 text-accent-400 shrink-0 mt-0.5" />
            <span>
              OIDC_* variables are set on the container. A field left empty uses its variable (shown in the
              empty field); a value entered here wins over it.
            </span>
          </p>
        )}

        <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
          <TextField
            label="Issuer URL"
            id="oidc-issuer-url"
            mono
            value={v.oidc_issuer_url}
            onChange={(e) => form.set('oidc_issuer_url', e.target.value)}
            placeholder={env?.issuer_url || 'https://auth.example.com'}
            help="The URL of your OIDC provider."
          />
          <TextField
            label="Provider Name"
            id="oidc-provider-name"
            value={v.oidc_provider_name}
            onChange={(e) => form.set('oidc_provider_name', e.target.value)}
            placeholder={env?.provider_name || 'Single Sign-On'}
            help="Shown on the sign-in button."
          />
          <TextField
            label="Client ID"
            id="oidc-client-id"
            mono
            value={v.oidc_client_id}
            onChange={(e) => form.set('oidc_client_id', e.target.value)}
            placeholder={env?.client_id || ''}
            help="The Client ID registered with your provider."
          />
          <TextField
            label="Client Secret (Masked)"
            id="oidc-client-secret"
            mono
            type="password"
            autoComplete="new-password"
            value={v.oidc_client_secret}
            onChange={(e) => form.set('oidc_client_secret', e.target.value)}
            placeholder={env?.client_secret_set ? 'Set on the container' : 'None (public client with PKCE)'}
            help={
              hasSavedSecret
                ? 'Leave masked to keep the saved secret, or clear to remove it.'
                : 'Leave blank for a public client (PKCE).'
            }
          />
          <TextField
            label="Allowed Groups"
            id="oidc-allowed-groups"
            value={v.oidc_allowed_groups}
            onChange={(e) => form.set('oidc_allowed_groups', e.target.value)}
            placeholder={env?.allowed_groups || 'Anyone the provider lets in'}
            help="Comma-separated. Leave blank to allow any user the provider signs in."
          />
          <TextField
            label="Scopes"
            id="oidc-scopes"
            mono
            value={v.oidc_scopes}
            onChange={(e) => form.set('oidc_scopes', e.target.value)}
            placeholder={env?.scopes || 'openid profile email'}
            help="Full list of scopes to request (default: openid profile email). Include groups when using Allowed Groups."
          />
          <TextField
            label="Groups Claim"
            id="oidc-groups-claim"
            mono
            value={v.oidc_groups_claim}
            onChange={(e) => form.set('oidc_groups_claim', e.target.value)}
            placeholder={env?.groups_claim || 'groups'}
            help="Token claim containing the user's groups (default: groups). Only used with Allowed Groups; supports dotted paths like realm_access.roles."
          />
        </div>

        <div className="space-y-2 pt-3 border-t border-line-subtle">
          <div>
            <Checkbox
              label="Disable password sign-in"
              checked={v.oidc_disable_password_login && !passwordLockedOn}
              disabled={passwordLockedOn}
              onChange={(e) => form.set('oidc_disable_password_login', e.target.checked)}
              help="Hides the password form once an SSO sign-in succeeds with these settings."
            />
            {passwordLockedOn && (
              <p className="text-[11px] text-fg-muted mt-1 ml-6">OIDC_DISABLE_PASSWORD_LOGIN=false on the container keeps password sign-in on.</p>
            )}
          </div>
          <div>
            <Checkbox
              label="Auto-redirect to provider"
              checked={v.oidc_auto_redirect && !redirectLockedOff}
              disabled={redirectLockedOff}
              onChange={(e) => form.set('oidc_auto_redirect', e.target.checked)}
              help="Sends signed-out visitors straight to your provider."
            />
            {redirectLockedOff && (
              <p className="text-[11px] text-fg-muted mt-1 ml-6">OIDC_AUTO_REDIRECT=false on the container keeps this off.</p>
            )}
          </div>
        </div>

        <div className="space-y-2 pt-3 border-t border-line-subtle">
          <div className="flex items-center gap-3 flex-wrap">
            <Button
              onClick={handleTest}
              disabled={testing || !(v.oidc_issuer_url.trim() || env?.issuer_url)}
              icon={<Play className="w-3.5 h-3.5 text-accent-400" />}
            >
              {testing ? 'Testing...' : 'Test'}
            </Button>
            <span className="text-[11px] text-fg-muted">
              Checks the provider's discovery document and signing keys without signing in.
            </span>
          </div>
          {testResult && (
            <div
              role="status"
              className={`p-3 rounded-lg border text-xs flex items-start gap-2 ${testResult.ok
                ? 'bg-success-950/60 border-success-800 text-success-300'
                : 'bg-danger-950/60 border-danger-800 text-danger-300'}`}
            >
              {testResult.ok ? (
                <Check className="w-4 h-4 text-success-400 shrink-0 mt-0.5" />
              ) : (
                <AlertCircle className="w-4 h-4 text-danger-400 shrink-0 mt-0.5" />
              )}
              <span className="wrap-anywhere min-w-0">{testResult.message}</span>
            </div>
          )}
        </div>

        <CardSaveFooter
          cardName="Single Sign-On"
          isDirty={isDirty}
          state={saveState}
          onDiscard={() => {
            form.reset();
            saveState.clear();
            setTestResult(null);
          }}
        />
      </form>
    </Card>
  );
};

/** Structured status block: what the saved SSO settings do right now. */
const SsoStatus: React.FC<{ oidc: OIDCSettings }> = ({ oidc }) => {
  const tone = oidc.problem
    ? {
        box: 'bg-warning-950/40 border-warning-800/60 text-warning-300',
        label: 'font-medium',
        icon: <AlertTriangle className="w-4 h-4 text-warning-400 shrink-0 mt-0.5" />,
      }
    : oidc.enabled
      ? {
          box: 'bg-success-950/40 border-success-800/60 text-success-300',
          label: 'font-medium',
          icon: <Check className="w-4 h-4 text-success-400 shrink-0 mt-0.5" />,
        }
      : {
          box: 'bg-canvas border-line-subtle text-fg-muted',
          label: 'font-medium text-fg-soft',
          icon: <Info className="w-4 h-4 text-fg-subtle shrink-0 mt-0.5" />,
        };

  const ssoValue = oidc.problem
    ? `Disabled - ${oidc.problem}`
    : oidc.enabled
      ? 'Enabled'
      : 'Disabled';

  const passwordValue = !oidc.enabled
    ? 'Enabled'
    : {
        on: 'Enabled',
        off: 'Disabled',
        pending: 'Pending (stays enabled until an SSO sign-in succeeds with these settings)',
      }[oidc.password_login];

  const autoRedirectValue = oidc.enabled && oidc.auto_redirect_active ? 'Enabled' : 'Disabled';

  return (
    <div className={`p-3 rounded-lg border text-xs flex items-start gap-2.5 ${tone.box}`}>
      {tone.icon}
      <dl className="space-y-1 min-w-0 flex-1">
        <div className="flex flex-wrap gap-x-2">
          <dt className={tone.label}>Single Sign-On:</dt>
          <dd className="wrap-anywhere min-w-0">{ssoValue}</dd>
        </div>
        <div className="flex flex-wrap gap-x-2">
          <dt className={tone.label}>Password Sign-In:</dt>
          <dd className="wrap-anywhere min-w-0">{passwordValue}</dd>
        </div>
        <div className="flex flex-wrap gap-x-2">
          <dt className={tone.label}>Auto-Redirect:</dt>
          <dd>{autoRedirectValue}</dd>
        </div>
      </dl>
    </div>
  );
};
