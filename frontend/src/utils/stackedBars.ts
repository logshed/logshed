// A severity or rule with any logs is drawn at least this tall (about 3 px of colour inside the 1 px lines between
// stacked parts), so one error next to 50,000 logs still shows
export const MIN_SEGMENT_PX = 5;

/**
 * What each part of each stacked bar is drawn as, in the chart's units: its own height, raised to
 * MIN_SEGMENT_PX on a plot plotHeightPx tall that reaches axisTop. A part of 0 stays 0.
 */
export function raiseSmallParts(bars: number[][], axisTop: number, plotHeightPx: number): number[][] {
  const floor = axisTop > 0 && plotHeightPx > 0 ? (MIN_SEGMENT_PX * axisTop) / plotHeightPx : 0;
  return bars.map((parts) => parts.map((v) => (v > 0 ? Math.max(v, floor) : 0)));
}
