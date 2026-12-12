import React from 'react';
import { AlertCircle, Check, RefreshCw, Save } from 'lucide-react';
import { Button } from './Button.tsx';

/** Where a card's save stands: shown beside its buttons. */
export interface CardSaveState {
  isSaving: boolean;
  /** Set for a moment after a save, with a notice to show beside "Saved" (null for none). */
  saved: { notice: string | null } | null;
  error: string | null;
}

export interface CardSaveFooterProps {
  /** The card's title, so each card's buttons have a name of their own ("Save AI Provider"). */
  cardName: string;
  isDirty: boolean;
  state: CardSaveState;
  onDiscard: () => void;
  /** Runs on Save. Without it, Save submits the form the card is in. */
  onSave?: () => void;
}

/**
 * Save and Discard at the foot of a card of settings, shown only while the card has edits, with the
 * result of its last save beside them.
 */
export const CardSaveFooter: React.FC<CardSaveFooterProps> = ({ cardName, isDirty, state, onDiscard, onSave }) => {
  const { isSaving, saved, error } = state;
  if (!(isDirty || saved || error)) return null;
  return (
    <div
      data-card-save={cardName}
      className="mt-4 pt-3 border-t border-line-subtle flex flex-col sm:flex-row sm:items-center justify-between gap-2.5"
    >
      <div role="status" className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs font-medium min-w-0">
        {saved ? (
          <>
            <span className="flex items-center gap-1.5 text-success-400">
              <Check className="w-4 h-4 shrink-0" aria-hidden="true" />
              <span>Saved</span>
            </span>
            {saved.notice && <span className="text-warning-300">{saved.notice}</span>}
          </>
        ) : error ? (
          <span className="flex items-center gap-1.5 text-danger-400">
            <AlertCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
            <span>{error}</span>
          </span>
        ) : (
          <span className="flex items-center gap-1.5 text-warning-300">
            <AlertCircle className="w-4 h-4 text-warning-400 shrink-0" aria-hidden="true" />
            <span>Unsaved changes</span>
          </span>
        )}
      </div>
      {isDirty && (
        <div className="flex items-center gap-2 justify-end shrink-0">
          <Button onClick={onDiscard} disabled={isSaving} aria-label={`Discard ${cardName} changes`}>
            Discard
          </Button>
          <Button
            type={onSave ? 'button' : 'submit'}
            onClick={onSave}
            variant="primary"
            disabled={isSaving}
            aria-label={`Save ${cardName}`}
            icon={isSaving ? <RefreshCw className="w-3.5 h-3.5 animate-spin" /> : <Save className="w-3.5 h-3.5" />}
          >
            {isSaving ? 'Saving...' : 'Save'}
          </Button>
        </div>
      )}
    </div>
  );
};
