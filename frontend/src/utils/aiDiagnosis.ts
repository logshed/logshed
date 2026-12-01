/**
 * Splitting a diagnosis that is still arriving into its three cards, by the rule the server's
 * parse_structured_ai_response uses for the finished answer, so each card holds while streaming
 * what it will hold at the end.
 */

const SUMMARY = /##\s*Summary\s*([\s\S]*?)(?=##\s*Root\s*Cause|$)/i;
const ROOT_CAUSE = /##\s*Root\s*Cause(?:\s*Analysis)?\s*([\s\S]*?)(?=##\s*Actionable\s*Remediation|$)/i;
const REMEDIATION = /##\s*Actionable\s*Remediation\s*([\s\S]*?)$/i;

export interface StreamedDiagnosis {
  summary: string;
  root_cause: string;
  remediation: string;
  /** Whether each card has begun: its heading has arrived (Summary: or any text came before the first heading). */
  hasSummary: boolean;
  hasRootCause: boolean;
  hasRemediation: boolean;
}

/**
 * The cards of a partial answer. A last line that starts with `#` is held back until it ends, so
 * a heading never shows half written inside the card before it. Text before any recognised
 * heading, or an answer without them, goes in Summary, as the server's fallback does.
 */
export function splitStreamedDiagnosis(text: string): StreamedDiagnosis {
  const lastBreak = text.lastIndexOf('\n');
  const lastLine = text.slice(lastBreak + 1);
  const shown = (lastLine.trimStart().startsWith('#') ? text.slice(0, lastBreak + 1) : text).trim();

  const summaryMatch = shown.match(SUMMARY);
  const rootCauseMatch = shown.match(ROOT_CAUSE);
  const remediationMatch = shown.match(REMEDIATION);

  if (!summaryMatch && !rootCauseMatch && !remediationMatch) {
    return {
      summary: shown,
      root_cause: '',
      remediation: '',
      hasSummary: shown !== '',
      hasRootCause: false,
      hasRemediation: false,
    };
  }

  return {
    summary: summaryMatch ? summaryMatch[1].trim() : '',
    root_cause: rootCauseMatch ? rootCauseMatch[1].trim() : '',
    remediation: remediationMatch ? remediationMatch[1].trim() : '',
    hasSummary: Boolean(summaryMatch),
    hasRootCause: Boolean(rootCauseMatch),
    hasRemediation: Boolean(remediationMatch),
  };
}
