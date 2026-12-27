import React from 'react';
import { CopyButton } from './CopyButton.tsx';

interface CodeBlockProps {
  language?: string;
  code: string;
}

export const CodeBlock: React.FC<CodeBlockProps> = ({ language, code }) => {
  return (
    <div className="my-2 rounded-lg border border-line bg-surface overflow-hidden shadow-xs">
      <div className="flex items-center justify-between px-3 py-1 bg-canvas border-b border-line-subtle text-[11px] font-mono text-fg-muted">
        <span className="uppercase tracking-wider text-[10px] font-semibold text-fg-muted">
          {language || 'code'}
        </span>
        <CopyButton
          text={code}
          title="Copy code"
          variant="compact"
          iconClassName="w-3 h-3"
        />
      </div>
      {/* Focusable, so keyboard users can scroll a long line sideways */}
      <pre
        tabIndex={0}
        role="group"
        aria-label={`${language ? `${language} code` : 'Code'} block`}
        className="p-3 overflow-x-auto text-xs font-mono text-fg leading-relaxed select-text focus:outline-hidden focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-accent-500"
      >
        <code>{code}</code>
      </pre>
    </div>
  );
};

/** A letter or digit in any script: an underscore next to one is inside a word. */
const WORD_CHAR = /[\p{L}\p{N}]/u;

/**
 * Parses inline Markdown tokens: `code`, **bold**, __bold__, *italic*, _italic_, [link](url)
 * Escapes raw HTML through React element mapping to ensure XSS safety.
 * linksAsText: a [link](url) is shown as its text and address, not a link (an AI answer still
 * streaming, before the server has checked its links).
 */
export function renderInline(text: string, linksAsText = false): React.ReactNode[] {
  if (!text) return [];

  const nodes: React.ReactNode[] = [];
  let remaining = text;
  let keyIndex = 0;
  // The last character already consumed, for the underscore rule below
  let lastChar = '';

  // Match earliest inline markdown token
  const inlineRegex = /(`[^`]+`|\*\*[^*]+\*\*|__[^_]+__|\*[^*]+\*|_[^_]+_|\[[^\]]+\]\([^)]+\))/;

  while (remaining.length > 0) {
    const match = remaining.match(inlineRegex);
    if (!match || match.index === undefined) {
      nodes.push(remaining);
      break;
    }

    // Add preceding plain text
    if (match.index > 0) {
      nodes.push(remaining.substring(0, match.index));
    }

    const matchedToken = match[0];

    // As in CommonMark, an underscore with a letter or digit on its outer side is part of a word, so
    // snake_case names and paths such as /aiohttp/_websocket/writer_impl.py stay as written. The opening
    // underscores are kept as text and the search goes on after them. (No regex lookbehind: Safari before
    // 16.4 cannot parse one, and the whole bundle would fail to load.)
    if (matchedToken.startsWith('_')) {
      const before = match.index > 0 ? remaining[match.index - 1] : lastChar;
      const after = remaining.charAt(match.index + matchedToken.length);
      if (WORD_CHAR.test(before) || WORD_CHAR.test(after)) {
        const opening = matchedToken.startsWith('__') ? 2 : 1;
        nodes.push(remaining.substring(match.index, match.index + opening));
        lastChar = '_';
        remaining = remaining.substring(match.index + opening);
        continue;
      }
    }
    const tokenKey = `inline-${keyIndex++}`;

    if (matchedToken.startsWith('`') && matchedToken.endsWith('`')) {
      const codeContent = matchedToken.slice(1, -1);
      nodes.push(
        <code
          key={tokenKey}
          className="bg-surface text-accent-300 px-1.5 py-0.5 rounded-sm font-mono text-[11px] border border-line select-text"
        >
          {codeContent}
        </code>
      );
    } else if (
      (matchedToken.startsWith('**') && matchedToken.endsWith('**')) ||
      (matchedToken.startsWith('__') && matchedToken.endsWith('__'))
    ) {
      const boldContent = matchedToken.slice(2, -2);
      nodes.push(
        <strong key={tokenKey} className="font-semibold text-fg-strong">
          {renderInline(boldContent, linksAsText)}
        </strong>
      );
    } else if (
      (matchedToken.startsWith('*') && matchedToken.endsWith('*')) ||
      (matchedToken.startsWith('_') && matchedToken.endsWith('_'))
    ) {
      const italicContent = matchedToken.slice(1, -1);
      nodes.push(
        <em key={tokenKey} className="italic text-fg-soft">
          {renderInline(italicContent, linksAsText)}
        </em>
      );
    } else if (matchedToken.startsWith('[') && matchedToken.includes('](') && matchedToken.endsWith(')')) {
      const linkText = matchedToken.substring(1, matchedToken.indexOf(']('));
      const linkUrl = matchedToken.substring(matchedToken.indexOf('](') + 2, matchedToken.length - 1);
      const trimmedUrl = linkUrl.trim();
      if (linksAsText) {
        nodes.push(
          <React.Fragment key={tokenKey}>
            {renderInline(linkText, linksAsText)} ({trimmedUrl})
          </React.Fragment>
        );
      } else {
        // A browser drops a tab or line break inside an address, so it would open another host than the text shows
        const isSafeProtocol = /^(https?:\/\/|mailto:|#)/i.test(trimmedUrl) && !/\s/.test(trimmedUrl);
        const safeHref = isSafeProtocol ? trimmedUrl : '#';
        nodes.push(
          <a
            key={tokenKey}
            href={safeHref}
            target={safeHref === '#' ? undefined : '_blank'}
            rel="noopener noreferrer"
            className="text-accent-400 underline underline-offset-2 hover:text-accent-300"
          >
            {renderInline(linkText)}
          </a>
        );
      }
    } else {
      nodes.push(matchedToken);
    }

    lastChar = matchedToken.charAt(matchedToken.length - 1);
    remaining = remaining.substring(match.index + matchedToken.length);
  }

  return nodes;
}

export type BlockNode =
  | { type: 'code_block'; language: string; code: string }
  | { type: 'heading'; level: number; text: string }
  | { type: 'ordered_list'; items: Array<{ num: string; blocks: BlockNode[] }> }
  | { type: 'unordered_list'; items: Array<{ blocks: BlockNode[] }> }
  | { type: 'paragraph'; lines: string[] };

/** Visual indentation width, expanding tabs to 4-column stops as in CommonMark. */
function getIndentWidth(line: string): number {
  let width = 0;
  for (let k = 0; k < line.length; k++) {
    if (line[k] === ' ') width += 1;
    else if (line[k] === '\t') width += 4 - (width % 4);
    else break;
  }
  return width;
}

/** Removes up to `cols` visual columns of leading whitespace from `line`. */
function stripIndentWidth(line: string, cols: number): string {
  let width = 0;
  let k = 0;
  while (k < line.length && width < cols) {
    if (line[k] === ' ') {
      width += 1;
      k += 1;
    } else if (line[k] === '\t') {
      const nextWidth = width + (4 - (width % 4));
      k += 1;
      if (nextWidth > cols) {
        return ' '.repeat(nextWidth - cols) + line.slice(k);
      }
      width = nextWidth;
    } else {
      break;
    }
  }
  return line.slice(k);
}

/**
 * Strips common leading whitespace prefix from all non-empty lines (similar to Python textwrap.dedent).
 * Preserves relative indentation within the block.
 */
export function dedentLines(lines: string[]): string[] {
  const nonEmptyLines = lines.filter((l) => l.trim() !== '');
  if (nonEmptyLines.length === 0) return lines;

  let minIndent = Infinity;
  for (const line of nonEmptyLines) {
    const indent = getIndentWidth(line);
    if (indent < minIndent) {
      minIndent = indent;
    }
  }

  if (minIndent === 0 || minIndent === Infinity) {
    return lines;
  }

  return lines.map((line) => {
    if (line.trim() === '') return '';
    return stripIndentWidth(line, minIndent);
  });
}

// Deepest list nesting parsed as lists. Each level parses its items again, so without a limit
// thousands of nested markers ("- - - ...") in an AI answer would overflow the call stack.
const MAX_LIST_DEPTH = 10;

/**
 * Collects continuation lines belonging to a list item opened at `itemIndent`.
 * Lines indented deeper than the parent marker (nested sub-lists, indented paragraphs and fenced
 * code blocks) stay with the item so recursive parsing keeps them nested inside it.
 */
function collectListItemLines(
  lines: string[],
  startIndex: number,
  itemIndent: number,
): { continuationLines: string[]; nextIndex: number } {
  const continuationLines: string[] = [];
  let i = startIndex;

  while (i < lines.length) {
    // Fenced code block indented under this item: consume verbatim so YAML dashes are not read as bullets
    if (lines[i].match(/^\s*```/)) {
      if (getIndentWidth(lines[i]) <= itemIndent) {
        break;
      }
      continuationLines.push(lines[i]);
      i++;
      while (i < lines.length && !lines[i].match(/^\s*```/)) {
        continuationLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) {
        continuationLines.push(lines[i]);
        i++;
      }
      continue;
    }

    // Blank line: look ahead to see if the next non-blank line is indented under this item
    if (lines[i].trim() === '') {
      let j = i + 1;
      while (j < lines.length && lines[j].trim() === '') j++;
      if (j < lines.length && !lines[j].match(/^#{1,6}\s+/) && getIndentWidth(lines[j]) > itemIndent) {
        continuationLines.push('');
        i++;
        continue;
      }
      break;
    }

    // A heading or a list marker at the same or shallower indent finishes this item
    if (lines[i].match(/^#{1,6}\s+/)) {
      break;
    }
    if (
      (lines[i].match(/^\s*\d+\.\s+/) || lines[i].match(/^\s*[-*+]\s+/)) &&
      getIndentWidth(lines[i]) <= itemIndent
    ) {
      break;
    }

    continuationLines.push(lines[i]);
    i++;
  }

  return { continuationLines, nextIndex: i };
}

/** Skips blank lines only when the next non-blank line continues the same list at or shallower than `listIndent`. */
function advanceToNextListItem(lines: string[], index: number, itemPattern: RegExp, listIndent: number): number {
  if (index >= lines.length || lines[index].trim() !== '') return index;
  let j = index + 1;
  while (j < lines.length && lines[j].trim() === '') j++;
  if (j < lines.length && itemPattern.test(lines[j]) && getIndentWidth(lines[j]) <= listIndent) {
    return j;
  }
  return index;
}

/** A list item's content: its blocks, or one paragraph of its text once lists are MAX_LIST_DEPTH deep. */
function parseListItem(rawLines: string[], depth: number): BlockNode[] {
  // Items of a list made at `depth` sit inside depth + 1 lists
  if (depth + 1 < MAX_LIST_DEPTH) {
    return parseMarkdownBlocks(rawLines.join('\n'), depth + 1);
  }
  const textLines = rawLines.filter((l) => l.trim() !== '');
  return textLines.length > 0 ? [{ type: 'paragraph', lines: textLines }] : [];
}

/**
 * Parses markdown into structured Block AST.
 * Handles nested code blocks in list items, preserving code syntax (including YAML dashes).
 * `depth` is the number of lists around `content`.
 */
export function parseMarkdownBlocks(content: string, depth = 0): BlockNode[] {
  if (!content) return [];
  const lines = content.split(/\r?\n/);
  const blocks: BlockNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];

    // 1. Empty lines
    if (line.trim() === '') {
      i++;
      continue;
    }

    // 2. Fenced code block at top level
    const codeMatch = line.match(/^\s*```([a-zA-Z0-9_-]*)/);
    if (codeMatch) {
      const language = codeMatch[1] || '';
      const codeLines: string[] = [];
      i++;
      while (i < lines.length && !lines[i].match(/^\s*```/)) {
        codeLines.push(lines[i]);
        i++;
      }
      if (i < lines.length) i++; // skip closing ```
      const dedented = dedentLines(codeLines);
      blocks.push({
        type: 'code_block',
        language,
        code: dedented.join('\n'),
      });
      continue;
    }

    // 3. Headings (#, ##, ###)
    const headingMatch = line.match(/^(#{1,6})\s+(.*)$/);
    if (headingMatch) {
      blocks.push({
        type: 'heading',
        level: headingMatch[1].length,
        text: headingMatch[2],
      });
      i++;
      continue;
    }

    // 4. Ordered list item (e.g., "1. ...", "2. ...")
    const orderedPattern = /^\s*(\d+)\.\s+(.*)$/;
    const orderedMatch = line.match(orderedPattern);
    if (orderedMatch) {
      const items: Array<{ num: string; blocks: BlockNode[] }> = [];
      const listIndent = getIndentWidth(line);

      while (i < lines.length) {
        const itemMatch = lines[i].match(orderedPattern);
        if (!itemMatch) break;

        const itemIndent = getIndentWidth(lines[i]);
        const num = itemMatch[1];
        const rawFirstLine = itemMatch[2];
        i++;

        const { continuationLines, nextIndex } = collectListItemLines(lines, i, itemIndent);
        i = nextIndex;

        const rawLines = [rawFirstLine, ...dedentLines(continuationLines)];
        items.push({ num, blocks: parseListItem(rawLines, depth) });
        i = advanceToNextListItem(lines, i, orderedPattern, listIndent);
      }

      blocks.push({ type: 'ordered_list', items });
      continue;
    }

    // 5. Unordered list item (e.g., "- ...", "* ...")
    const unorderedPattern = /^\s*[-*+]\s+(.*)$/;
    const unorderedMatch = line.match(unorderedPattern);
    if (unorderedMatch) {
      const items: Array<{ blocks: BlockNode[] }> = [];
      const listIndent = getIndentWidth(line);

      while (i < lines.length) {
        const itemMatch = lines[i].match(unorderedPattern);
        if (!itemMatch) break;

        const itemIndent = getIndentWidth(lines[i]);
        const rawFirstLine = itemMatch[1];
        i++;

        const { continuationLines, nextIndex } = collectListItemLines(lines, i, itemIndent);
        i = nextIndex;

        const rawLines = [rawFirstLine, ...dedentLines(continuationLines)];
        items.push({ blocks: parseListItem(rawLines, depth) });
        i = advanceToNextListItem(lines, i, unorderedPattern, listIndent);
      }

      blocks.push({ type: 'unordered_list', items });
      continue;
    }

    // 6. Regular paragraph
    const pLines: string[] = [line];
    i++;
    while (
      i < lines.length &&
      lines[i].trim() !== '' &&
      !lines[i].match(/^\s*```/) &&
      !lines[i].match(/^#{1,6}\s+/) &&
      !lines[i].match(/^\s*\d+\.\s+/) &&
      !lines[i].match(/^\s*[-*+]\s+/)
    ) {
      pLines.push(lines[i]);
      i++;
    }

    blocks.push({
      type: 'paragraph',
      lines: pLines,
    });
  }

  return blocks;
}

// A list marker's box is one line of the item's text tall (1lh) and centres the marker in it,
// so a bullet or number sits on the middle of the first line, also when the item wraps
const MARKER_LINE_CLASS = 'shrink-0 flex items-center h-[1lh]';

interface MarkdownRendererProps {
  content: string;
  className?: string;
  /** Show links as text: for an AI answer still streaming, whose links the server checks when it ends */
  linksAsText?: boolean;
}

export const MarkdownRenderer: React.FC<MarkdownRendererProps> = ({ content, className = '', linksAsText = false }) => {
  if (!content) return null;

  const blocks = parseMarkdownBlocks(content);

  // inListItem: the block is inside a list item, whose space-y-1 spaces its blocks, so paragraphs and
  // nested lists omit outer vertical margin, and only top-level unordered lists take the 12 px indent
  const renderBlock = (block: BlockNode, index: number, inListItem = false): React.ReactNode => {
    switch (block.type) {
      case 'code_block':
        return <CodeBlock key={`block-${index}`} language={block.language} code={block.code} />;

      case 'heading': {
        const headingClass =
          block.level === 1
            ? 'text-sm font-bold text-fg-strong mt-3 mb-1.5'
            : block.level === 2
            ? 'text-xs font-bold text-fg-strong mt-2.5 mb-1'
            : 'text-[11px] font-semibold text-fg mt-2 mb-1 uppercase tracking-wider';
        return (
          <div key={`heading-${index}`} className={headingClass}>
            {renderInline(block.text, linksAsText)}
          </div>
        );
      }

      case 'ordered_list':
        return (
          <div key={`ol-${index}`} className={`space-y-2.5${inListItem ? '' : ' my-2'}`}>
            {block.items.map((item, itemIdx) => (
              <div key={`item-${itemIdx}`} className="flex items-start gap-2.5 text-xs leading-relaxed">
                <span className={MARKER_LINE_CLASS}>
                  <span className="flex items-center justify-center w-5 h-5 rounded-full bg-raised border border-line text-accent-400 font-mono text-[11px] leading-none font-semibold">
                    {item.num}
                  </span>
                </span>
                <div className="flex-1 min-w-0 text-fg space-y-1">
                  {item.blocks.map((subBlock, subIdx) => renderBlock(subBlock, subIdx, true))}
                </div>
              </div>
            ))}
          </div>
        );

      case 'unordered_list':
        return (
          <div key={`ul-${index}`} className={`space-y-1${inListItem ? '' : ' my-1.5 pl-3'}`}>
            {block.items.map((item, itemIdx) => (
              <div key={`uitem-${itemIdx}`} className="flex items-start gap-2 text-xs leading-relaxed">
                <span className={MARKER_LINE_CLASS}>
                  <span className="w-1.5 h-1.5 rounded-full bg-accent-400" />
                </span>
                <div className="flex-1 min-w-0 text-fg space-y-1">
                  {item.blocks.map((subBlock, subIdx) => renderBlock(subBlock, subIdx, true))}
                </div>
              </div>
            ))}
          </div>
        );

      case 'paragraph':
        return (
          <p key={`para-${index}`} className={`text-fg text-xs leading-relaxed${inListItem ? '' : ' my-1'}`}>
            {block.lines.map((pLine, lineIdx) => (
              <React.Fragment key={lineIdx}>
                {lineIdx > 0 && ' '}
                {renderInline(pLine, linksAsText)}
              </React.Fragment>
            ))}
          </p>
        );

      default:
        return null;
    }
  };

  // wrap-anywhere: a long inline code name, link or path breaks inside the box instead of running past it on a phone
  return <div className={`space-y-1 wrap-anywhere ${className}`}>{blocks.map((block, idx) => renderBlock(block, idx))}</div>;
};
