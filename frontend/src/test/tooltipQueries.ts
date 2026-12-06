import { buildQueries, type Matcher } from '@testing-library/react';

/**
 * Queries for an element by its tooltip, as the tests once found it by `title`. LogShed's Tooltip
 * leaves no `title`: its text is the element's name (`aria-label`, when they are the same) or its
 * description (`aria-describedby`). Truncated text that keeps the browser's `title` matches too.
 */
function tooltipTexts(el: Element): string[] {
  const texts: string[] = [];
  const label = el.getAttribute('aria-label');
  if (label !== null) texts.push(label);
  const title = el.getAttribute('title');
  if (title !== null) texts.push(title);
  for (const id of (el.getAttribute('aria-describedby') ?? '').split(/\s+/).filter(Boolean)) {
    const desc = el.ownerDocument.getElementById(id);
    if (desc?.textContent) texts.push(desc.textContent);
  }
  return texts;
}

function matches(text: string, matcher: Matcher, el: Element): boolean {
  if (typeof matcher === 'string') return text === matcher;
  if (matcher instanceof RegExp) return matcher.test(text);
  if (typeof matcher === 'function') return matcher(text, el);
  return false;
}

const queryAllByTooltip = (container: HTMLElement, matcher: Matcher): HTMLElement[] =>
  Array.from(container.querySelectorAll<HTMLElement>('[aria-label],[title],[aria-describedby]')).filter((el) =>
    tooltipTexts(el).some((t) => matches(t, matcher, el)),
  );

const [queryByTooltip, getAllByTooltip, getByTooltip, findAllByTooltip, findByTooltip] = buildQueries(
  queryAllByTooltip,
  (_c, m) => `Found several elements with the tooltip ${String(m)}`,
  (_c, m) => `Found no element with the tooltip ${String(m)}`,
);

export { queryAllByTooltip, queryByTooltip, getAllByTooltip, getByTooltip, findAllByTooltip, findByTooltip };

/** The tooltip an element shows: its description, else the truncated text's title, else its name. */
export function tooltipOf(el: Element | null): string | null {
  if (!el) return null;
  const ids = (el.getAttribute('aria-describedby') ?? '').split(/\s+/).filter(Boolean);
  const described = ids.map((id) => el.ownerDocument.getElementById(id)?.textContent ?? '').join(' ').trim();
  return described || el.getAttribute('title') || el.getAttribute('aria-label');
}

/** The help behind the `?` named "About <topic>" (a card or a field), as screen readers hear it. */
export function helpText(topic: string, container: HTMLElement = document.body): string | null {
  const button = Array.from(container.querySelectorAll('button[aria-label]')).find(
    (b) => b.getAttribute('aria-label') === `About ${topic}`,
  );
  if (!button) throw new Error(`No help button "About ${topic}"`);
  return tooltipOf(button);
}
