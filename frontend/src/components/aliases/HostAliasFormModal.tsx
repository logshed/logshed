import React, { useEffect, useRef, useState } from 'react';
import { AlertCircle, Loader2, Plus, X } from 'lucide-react';
import { saveAlias } from '../../api/aliases.ts';
import { Modal } from '../common/Modal.tsx';
import { Button, IconButton } from '../common/Button.tsx';
import { FieldLabel, TextField } from '../common/Field.tsx';
import { useUnsavedChangesPrompt } from '../common/useUnsavedChangesPrompt.tsx';

// The server takes at most this many addresses for one host
export const MAX_ALIAS_ADDRESSES = 32;

export interface HostAliasFormValues {
  /** The host being edited; absent when adding one. */
  id?: number;
  alias?: string;
  notes?: string | null;
  /** Its addresses; adding starts with these (or one empty box). */
  ips?: string[];
}

export interface HostAliasFormModalProps {
  /** Starting values: the address to name, or the host being edited with its addresses. */
  initial: HostAliasFormValues;
  /** A problem to show when the dialog opens (the alias could not be read). */
  initialError?: string | null;
  onClose: () => void;
  /** Runs after a save, once the dialog has closed. */
  onSaved: () => void | Promise<void>;
}

interface AddressRow {
  key: number;
  value: string;
}

/**
 * Adds or edits a syslog host alias (a friendly name for one or more addresses, such as a
 * dual-stack host's IPv4 and IPv6 address), in Settings > Sources and over the log drawer. Mount
 * it only while it is open; a new key starts it afresh.
 */
export const HostAliasFormModal: React.FC<HostAliasFormModalProps> = ({ initial, initialError = null, onClose, onSaved }) => {
  const editing = initial.id != null;
  const startIps = initial.ips && initial.ips.length > 0 ? initial.ips : [''];
  const [rows, setRows] = useState<AddressRow[]>(() => startIps.map((value, key) => ({ key, value })));
  const nextKey = useRef(startIps.length);
  const inputs = useRef(new Map<number, HTMLInputElement | null>());
  const [focusKey, setFocusKey] = useState<number | null>(null);
  const [alias, setAlias] = useState(initial.alias ?? '');
  const [notes, setNotes] = useState(initial.notes ?? '');
  const [isSaving, setIsSaving] = useState(false);
  const [error, setError] = useState<string | null>(initialError);
  const ips = rows.map((r) => r.value.trim()).filter(Boolean);
  const unsaved = useUnsavedChangesPrompt(
    rows.map((r) => r.value).join('\n') !== startIps.join('\n') || alias !== (initial.alias ?? '') || notes !== (initial.notes ?? ''),
    onClose,
  );

  // A box just added, or the one before a removed box, takes focus
  useEffect(() => {
    if (focusKey === null) return;
    inputs.current.get(focusKey)?.focus();
    setFocusKey(null);
  }, [focusKey]);

  const addRow = () => {
    const key = nextKey.current++;
    setRows((prev) => [...prev, { key, value: '' }]);
    setFocusKey(key);
  };

  const removeRow = (index: number) => {
    setFocusKey(rows[index - 1]?.key ?? rows[index + 1]?.key ?? null);
    setRows((prev) => prev.filter((_r, i) => i !== index));
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    if (ips.length === 0 || !alias.trim()) return;
    try {
      setIsSaving(true);
      setError(null);
      await saveAlias({ id: initial.id ?? null, alias: alias.trim(), notes: notes.trim() || null, ips });
      onClose();
      await onSaved();
    } catch (err: any) {
      setError(err.message || 'Failed to save host alias mapping.');
      setIsSaving(false);
    }
  };

  return (
    <Modal isOpen onClose={unsaved.requestClose} title={editing ? `Edit Host Alias - ${initial.alias}` : 'Add Host Alias'} maxWidth="max-w-md">
      <form onSubmit={handleSave} className="space-y-4">
        {error && (
          <div className="p-3 bg-danger-950/60 border border-danger-800 rounded-lg flex items-start gap-2 text-xs text-danger-300">
            <AlertCircle className="w-4 h-4 text-danger-400 shrink-0 mt-0.5" />
            <span>{error}</span>
          </div>
        )}

        <TextField
          label="Friendly Host Alias"
          hint={editing ? undefined : 'If a host alias already has this name, these addresses are added to it.'}
          type="text"
          value={alias}
          onChange={(e) => setAlias(e.target.value)}
          placeholder="e.g. Proxmox-Node-01"
          required
          mono
        />

        <div className="space-y-1.5">
          <FieldLabel
            id="host-alias-addresses"
            help="Every address this host sends syslog from, such as its IPv4 and its IPv6 address. Its logs from each address are shown under the alias."
          >
            Source IP Addresses
          </FieldLabel>
          <ul aria-labelledby="host-alias-addresses" className="space-y-1.5">
            {rows.map((row, index) => (
              <li key={row.key} className="flex items-center gap-2">
                <TextField
                  ref={(el) => {
                    inputs.current.set(row.key, el);
                  }}
                  aria-label={`Address ${index + 1}`}
                  className="flex-1 min-w-0"
                  type="text"
                  value={row.value}
                  onChange={(e) => {
                    const value = e.target.value;
                    setRows((prev) => prev.map((r) => (r.key === row.key ? { ...r, value } : r)));
                  }}
                  placeholder={index === 0 ? 'e.g. 192.168.1.50' : 'e.g. 2001:db8::50'}
                  required={index === 0}
                  mono
                />
                {rows.length > 1 && (
                  <IconButton size="sm" onClick={() => removeRow(index)} label={`Remove address ${row.value.trim() || index + 1}`}>
                    <X className="w-3.5 h-3.5" />
                  </IconButton>
                )}
              </li>
            ))}
          </ul>
          {rows.length < MAX_ALIAS_ADDRESSES && (
            <Button size="sm" variant="ghost" onClick={addRow} icon={<Plus className="w-3.5 h-3.5" />}>
              Add Address
            </Button>
          )}
        </div>

        <TextField
          label="Notes (Optional)"
          type="text"
          value={notes}
          onChange={(e) => setNotes(e.target.value)}
          placeholder="e.g. Main hypervisor in rack 1"
        />

        <div className="flex items-center justify-end gap-2 pt-3 border-t border-line-subtle">
          <Button onClick={unsaved.requestClose}>Cancel</Button>
          <Button
            type="submit"
            variant="primary"
            disabled={isSaving || ips.length === 0 || !alias.trim()}
            icon={isSaving ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : undefined}
          >
            {isSaving ? 'Saving...' : editing ? 'Update Mapping' : 'Add Mapping'}
          </Button>
        </div>
      </form>

      {unsaved.prompt}
    </Modal>
  );
};
