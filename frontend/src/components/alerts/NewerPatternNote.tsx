import React from 'react';
import { NewerPattern } from '../../types.ts';

/** Why an old pattern gets no new logs: what LogShed no longer stores at the start of its lines. */
export const NewerPatternNote: React.FC<{ newer: NewerPattern }> = ({ newer }) =>
  newer.removed ? (
    <>
      LogShed now stores these lines without <code className="font-mono wrap-anywhere">{newer.removed}</code> at the start.
    </>
  ) : (
    <>LogShed now stores these lines without the log level at the start.</>
  );
