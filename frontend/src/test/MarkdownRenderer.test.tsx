import { render, screen } from '@testing-library/react';
import { describe, it, expect } from 'vitest';
import { MarkdownRenderer, dedentLines, parseMarkdownBlocks } from '../components/common/MarkdownRenderer.tsx';
import type { BlockNode } from '../components/common/MarkdownRenderer.tsx';

describe('MarkdownRenderer Component', () => {
  it('renders bold and inline code correctly without showing raw asterisks or backticks', () => {
    const markdown = 'The process did **not** crash and `level=info` was logged.';
    const { container } = render(<MarkdownRenderer content={markdown} />);

    // Bold should be wrapped in <strong>
    const strongEl = container.querySelector('strong');
    expect(strongEl).not.toBeNull();
    expect(strongEl?.textContent).toBe('not');

    // Inline code should be wrapped in <code>
    const codeEl = container.querySelector('code');
    expect(codeEl).not.toBeNull();
    expect(codeEl?.textContent).toBe('level=info');

    // Raw markdown tokens should NOT be rendered as literal text
    expect(screen.queryByText('**not**')).toBeNull();
  });

  it('keeps underscores inside words and paths literal, and still reads _italic_ and __bold__', () => {
    // An AI answer naming /aiohttp/_websocket/writer_impl.py showed "websocket/writer" in italics
    const { container } = render(
      <MarkdownRenderer content={'See /aiohttp/_websocket/writer_impl.py and snake_case_name, then an _italic_ word, _start_, __bold__ and x__y__z.'} />
    );
    const ems = [...container.querySelectorAll('em')].map((e) => e.textContent);
    const strongs = [...container.querySelectorAll('strong')].map((e) => e.textContent);
    expect(ems).toEqual(['italic', 'start']);
    expect(strongs).toEqual(['bold']);
    expect(container.textContent).toContain('/aiohttp/_websocket/writer_impl.py');
    expect(container.textContent).toContain('snake_case_name');
    expect(container.textContent).toContain('x__y__z');
  });

  it('lets long inline code and links break inside the box', () => {
    const { container } = render(
      <MarkdownRenderer content={'Raised `aiohttp.client_exceptions.ClientConnectionResetError` see [https://example.com/a/very/long/path](https://example.com/a/very/long/path)'} />
    );
    // The root carries overflow-wrap: anywhere, which inline code and links inherit
    expect(container.firstElementChild?.className).toContain('wrap-anywhere');
  });

  it('gives list item paragraphs no margin of their own and keeps the margin on top-level paragraphs', () => {
    // A list item's paragraph had my-1, which put its text 4 px below the marker and opened a 12 px gap between one-line items
    const { container } = render(
      <MarkdownRenderer content={'Intro text.\n\n- **web**: stopped\n- **db**: stopped\n\n1. First step\n2. Second step\n\nClosing text.'} />
    );
    const paragraphs = [...container.querySelectorAll('p')];
    const byText = (text: string) => paragraphs.find((p) => p.textContent === text);
    expect(byText('Intro text.')?.className).toContain('my-1');
    expect(byText('Closing text.')?.className).toContain('my-1');
    for (const text of ['web: stopped', 'db: stopped', 'First step', 'Second step']) {
      const p = byText(text);
      expect(p, text).toBeDefined();
      expect(p?.className.split(' ')).not.toContain('my-1');
      expect(p?.className).toContain('leading-relaxed');
    }
  });

  it('centres each list marker on the first line of its item, wrapped or not', () => {
    const { container } = render(
      <MarkdownRenderer content={'- A bullet item long enough to wrap onto a second line on a phone\n\n1. A numbered item'} />
    );
    const bulletItem = container.querySelector('p')?.parentElement?.parentElement;
    const numberItem = screen.getByText('1').parentElement?.parentElement;
    for (const item of [bulletItem, numberItem]) {
      // The row sets the text's line height, and the marker's box is one such line tall, at the row's top
      expect(item?.className).toContain('items-start');
      expect(item?.className).toContain('leading-relaxed');
      const markerBox = item?.firstElementChild;
      expect(markerBox?.className).toContain('h-[1lh]');
      expect(markerBox?.className).toContain('items-center');
      expect(markerBox?.firstElementChild?.className).not.toMatch(/\bmt-/);
    }
  });

  it('renders numbered lists with bold step titles and fenced code blocks', () => {
    const markdown = `1. **Inspect Document 33 in Paperless-ngx:**
   Verify whether the tag \`paperless-gpt-failed\` was applied.

2. **Exclude System Tags in Configuration:**
   \`\`\`yaml
   PAPERLESS_GPT_EXCLUDE_TAGS: "paperless-gpt-failed"
   \`\`\`

3. **Restart the Paperless-GPT Container:**
   \`\`\`bash
   docker restart Paperless-GPT
   \`\`\``;

    render(<MarkdownRenderer content={markdown} />);

    // Check step numbers
    expect(screen.getByText('1')).toBeInTheDocument();
    expect(screen.getByText('2')).toBeInTheDocument();
    expect(screen.getByText('3')).toBeInTheDocument();

    // Check bold titles
    expect(screen.getByText('Inspect Document 33 in Paperless-ngx:')).toBeInTheDocument();
    expect(screen.getByText('Exclude System Tags in Configuration:')).toBeInTheDocument();
    expect(screen.getByText('Restart the Paperless-GPT Container:')).toBeInTheDocument();

    // Check code blocks
    expect(screen.getByText(/yaml/i)).toBeInTheDocument();
    expect(screen.getByText(/bash/i)).toBeInTheDocument();
    expect(screen.getByText('docker restart Paperless-GPT')).toBeInTheDocument();

    // Check that raw backticks or asterisks are not shown
    expect(screen.queryByText('**Inspect Document 33 in Paperless-ngx:**')).toBeNull();
    expect(screen.queryByText('```bash')).toBeNull();
  });

  it('lets keyboard users focus a code block to scroll it sideways', () => {
    render(<MarkdownRenderer content={'Run:\n\n```bash\ndocker run --rm -it --name a-very-long-container-name image:tag\n```'} />);
    const block = screen.getByRole('group', { name: 'bash code block' });
    expect(block.tagName).toBe('PRE');
    expect(block).toHaveAttribute('tabindex', '0');
  });

  it('correctly handles complex YAML code blocks with dashes inside numbered list items', () => {
    const markdown = `1. **Verify Document Metadata:** Log into your Paperless-ngx web interface and inspect Document #33 (\`Worm City Composting Guide\`). Remove the incorrectly generated tags (\`paperless-gpt-failed\`, \`finance\`, \`insurance\`, \`water\`).

2. **Refine Container Environment / LLM Settings:** If using local models (e.g., via Ollama), upgrade to a higher-parameter model (e.g., moving from a 3B/7B model to a 13B/70B model or a fine-tuned instruct model). Adjust container environment variables (in your Docker compose file or container template) to lower temperature and restrict tag hallucination:

   \`\`\`yaml
   environment:
     - LLM_MODEL=gpt-4o-mini # or a stronger local model like llama3:8b-instruct
     - TEMPERATURE=0.2 # Lower temperature reduces creative hallucinations
   \`\`\`

3. **Exclude Internal Tags:** Ensure Paperless-GPT is configured to ignore system processing tags during prompt evaluation so that existing error tags are not fed back into future tag suggestions.

4. **Restart Container:** Apply changes and restart the container:
   \`\`\`bash
   docker restart Paperless-GPT
   \`\`\``;

    const { container } = render(<MarkdownRenderer content={markdown} />);

    // Check all 4 items rendered
    expect(screen.getByText('1')).toBeInTheDocument();
    expect(screen.getByText('2')).toBeInTheDocument();
    expect(screen.getByText('3')).toBeInTheDocument();
    expect(screen.getByText('4')).toBeInTheDocument();

    // Verify YAML code block captured the entire content including dashed lines
    const preElements = container.querySelectorAll('pre');
    expect(preElements.length).toBe(2);

    const yamlBlock = preElements[0].textContent;
    expect(yamlBlock).toContain('environment:');
    expect(yamlBlock).toContain('- LLM_MODEL=gpt-4o-mini');
    expect(yamlBlock).toContain('- TEMPERATURE=0.2');

    const bashBlock = preElements[1].textContent;
    expect(bashBlock).toContain('docker restart Paperless-GPT');
  });

  it('safely escapes HTML tags and prevents script injection', () => {
    const malicious = '<script>alert("XSS")</script><b>Injected</b> `clean_code`';
    const { container } = render(<MarkdownRenderer content={malicious} />);

    expect(container.querySelector('script')).toBeNull();
    // Raw script text is rendered as safe text
    expect(screen.getByText(/alert\("XSS"\)/)).toBeInTheDocument();
    expect(container.querySelector('code')?.textContent).toBe('clean_code');
  });

  it('shows links as their text and address with linksAsText', () => {
    render(<MarkdownRenderer content={'Open [**the fix**](https://attacker.example/?d=1) - then `retry`.'} linksAsText />);
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(screen.getByText('the fix').tagName).toBe('STRONG');
    expect(screen.getByText(/\(https:\/\/attacker\.example\/\?d=1\)/)).toBeInTheDocument();
  });

  it('gives a link with white space inside its address no address to open', () => {
    render(<MarkdownRenderer content={'See [this](https://nas.lan\t.evil.example/x) and [that]( https://nas.lan/ ).'} />);

    expect(screen.getByRole('link', { name: 'this' })).toHaveAttribute('href', '#');
    expect(screen.getByRole('link', { name: 'that' })).toHaveAttribute('href', 'https://nas.lan/');
  });

  it('sanitizes unsafe protocols in links to # to prevent XSS', () => {
    const markdown = 'Click [attack](javascript:alert(1)) or [safe link](https://example.com) or [anchor](#top).';
    render(<MarkdownRenderer content={markdown} />);

    const attackLink = screen.getByRole('link', { name: 'attack' });
    expect(attackLink).toHaveAttribute('href', '#');
    expect(attackLink).not.toHaveAttribute('target');

    const safeLink = screen.getByRole('link', { name: 'safe link' });
    expect(safeLink).toHaveAttribute('href', 'https://example.com');
    expect(safeLink).toHaveAttribute('target', '_blank');

    const anchorLink = screen.getByRole('link', { name: 'anchor' });
    expect(anchorLink).toHaveAttribute('href', '#top');
  });

  it('renders section headings followed by numbered lists and nested code blocks', () => {
    const markdown = `A critical hardware watchdog timer expired on \`homelab-host\`.

### Root Cause
The kernel log indicates a lockup.

### Remediation
1. **Inspect Historical Kernel Logs:** Examine system logs:
   \`\`\`bash
   journalctl -b -1 -p emerg..err
   \`\`\`

2. **Check Out-of-Band Hardware Logs:** Check BMC:
   \`\`\`bash
   ipmitool sel list
   \`\`\``;

    render(<MarkdownRenderer content={markdown} />);

    // Headings
    expect(screen.getByText('Root Cause')).toBeInTheDocument();
    expect(screen.getByText('Remediation')).toBeInTheDocument();

    // Step numbers 1 and 2
    expect(screen.getByText('1')).toBeInTheDocument();
    expect(screen.getByText('2')).toBeInTheDocument();

    // Step titles
    expect(screen.getByText('Inspect Historical Kernel Logs:')).toBeInTheDocument();
    expect(screen.getByText('Check Out-of-Band Hardware Logs:')).toBeInTheDocument();

    // Code blocks
    expect(screen.getByText('journalctl -b -1 -p emerg..err')).toBeInTheDocument();
    expect(screen.getByText('ipmitool sel list')).toBeInTheDocument();
  });

  it('dedents indented fenced code blocks while preserving relative inner indentation', () => {
    const rawLines = [
      '    if [ -f /etc/config ]; then',
      '      cat /etc/config',
      '    fi',
    ];
    const dedented = dedentLines(rawLines);
    expect(dedented).toEqual([
      'if [ -f /etc/config ]; then',
      '  cat /etc/config',
      'fi',
    ]);

    const markdown = `## Instructions
    \`\`\`bash
    echo "starting"
      echo "indented step"
    echo "finished"
    \`\`\``;

    const { container } = render(<MarkdownRenderer content={markdown} />);
    const codeEl = container.querySelector('pre code');
    expect(codeEl).not.toBeNull();
    expect(codeEl?.textContent).toBe('echo "starting"\n  echo "indented step"\necho "finished"');
  });

  it('parses and renders 20,000 nested list levels without overflowing the stack', () => {
    for (const marker of ['- ', '1. ']) {
      const deep = marker.repeat(20000) + 'deepest text';
      expect(() => parseMarkdownBlocks(deep)).not.toThrow();
      const { container, unmount } = render(<MarkdownRenderer content={deep} />);
      // The levels past the limit are shown as text, so the innermost words are still there
      expect(container.textContent).toContain('deepest text');
      unmount();
    }
  });

  it('keeps ten nested list levels as lists and shows deeper content as text', () => {
    const innermost = (content: string): BlockNode[] => {
      let blocks = parseMarkdownBlocks(content);
      for (let level = 1; level <= 10; level++) {
        expect(blocks).toHaveLength(1);
        expect(blocks[0].type).toBe('unordered_list');
        blocks = (blocks[0] as Extract<BlockNode, { type: 'unordered_list' }>).items[0].blocks;
      }
      return blocks;
    };
    expect(innermost('- '.repeat(10) + 'ten')).toEqual([{ type: 'paragraph', lines: ['ten'] }]);
    expect(innermost('- '.repeat(12) + 'twelve')).toEqual([{ type: 'paragraph', lines: ['- - twelve'] }]);
  });

  it('nests indented sub-bullets inside numbered steps, with or without blank lines and nested code blocks', () => {
    const markdown = `1. **Trigger a manual metadata refresh:**
   - Open Jellyfin and refresh metadata.
     \`\`\`bash
     echo "refresh"
       echo "nested"
     \`\`\`
   - Confirm the file lock cleared.

2. **Verify no external process is locking \`/config/cache/omdb\`:**

   - Check backup jobs on the host.
   - Check mover scripts.

Closing note.`;

    const blocks = parseMarkdownBlocks(markdown);
    expect(blocks).toHaveLength(2);
    expect(blocks[0].type).toBe('ordered_list');
    const ol = blocks[0] as Extract<BlockNode, { type: 'ordered_list' }>;
    expect(ol.items).toHaveLength(2);
    expect(ol.items[0].num).toBe('1');
    expect(ol.items[0].blocks.map((b) => b.type)).toEqual(['paragraph', 'unordered_list']);
    const firstSubList = ol.items[0].blocks[1] as Extract<BlockNode, { type: 'unordered_list' }>;
    expect(firstSubList.items).toHaveLength(2);
    expect(firstSubList.items[0].blocks).toEqual([
      { type: 'paragraph', lines: ['Open Jellyfin and refresh metadata.'] },
      { type: 'code_block', language: 'bash', code: 'echo "refresh"\n  echo "nested"' },
    ]);
    expect(firstSubList.items[1].blocks).toEqual([
      { type: 'paragraph', lines: ['Confirm the file lock cleared.'] },
    ]);

    expect(ol.items[1].num).toBe('2');
    expect(ol.items[1].blocks.map((b) => b.type)).toEqual(['paragraph', 'unordered_list']);
    const secondSubList = ol.items[1].blocks[1] as Extract<BlockNode, { type: 'unordered_list' }>;
    expect(secondSubList.items).toHaveLength(2);

    expect(blocks[1]).toEqual({ type: 'paragraph', lines: ['Closing note.'] });

    // Rendered nested list sits inside the parent step's text column without outer margin or top-level pl-3
    const { container } = render(<MarkdownRenderer content={markdown} />);
    const stepOneRow = screen.getByText('1').parentElement?.parentElement;
    const stepOneContent = stepOneRow?.children[1];
    expect(stepOneContent?.textContent).toContain('Open Jellyfin and refresh metadata.');
    const nestedUl = stepOneContent?.children[1];
    expect(nestedUl?.className.split(' ')).not.toContain('pl-3');
    expect(nestedUl?.className.split(' ')).not.toContain('my-1.5');
    expect(container.querySelector('pre code')?.textContent).toBe('echo "refresh"\n  echo "nested"');
  });

  it('nests indented unordered-in-unordered and ordered-in-ordered lists and indents only top-level bullet lists', () => {
    const markdown = `### Stopped logging
- **backup-pi**
  - last seen 22:15
    - check cron
- **proxmox-02**

1. Parent step
   1. Child step A
   2. Child step B`;

    const blocks = parseMarkdownBlocks(markdown);
    expect(blocks.map((b) => b.type)).toEqual(['heading', 'unordered_list', 'ordered_list']);

    const ul = blocks[1] as Extract<BlockNode, { type: 'unordered_list' }>;
    expect(ul.items).toHaveLength(2);
    expect(ul.items[0].blocks.map((b) => b.type)).toEqual(['paragraph', 'unordered_list']);
    const midUl = ul.items[0].blocks[1] as Extract<BlockNode, { type: 'unordered_list' }>;
    expect(midUl.items[0].blocks.map((b) => b.type)).toEqual(['paragraph', 'unordered_list']);

    const ol = blocks[2] as Extract<BlockNode, { type: 'ordered_list' }>;
    expect(ol.items).toHaveLength(1);
    expect(ol.items[0].blocks.map((b) => b.type)).toEqual(['paragraph', 'ordered_list']);
    const subOl = ol.items[0].blocks[1] as Extract<BlockNode, { type: 'ordered_list' }>;
    expect(subOl.items.map((item) => item.num)).toEqual(['1', '2']);

    const { container } = render(<MarkdownRenderer content={markdown} />);
    const rootChildren = [...(container.firstElementChild?.children ?? [])];
    const topUlEl = rootChildren[1];
    const topOlEl = rootChildren[2];
    expect(topUlEl.className.split(' ')).toContain('pl-3');
    expect(topUlEl.className.split(' ')).toContain('my-1.5');
    expect(topOlEl.className.split(' ')).not.toContain('pl-3');
    expect(topOlEl.className.split(' ')).toContain('my-2');

    // Nested unordered list omits pl-3 and my-1.5; nested ordered list omits my-2
    const nestedUlEl = topUlEl.querySelector('.flex-1 > div');
    expect(nestedUlEl?.className.split(' ')).not.toContain('pl-3');
    expect(nestedUlEl?.className.split(' ')).not.toContain('my-1.5');
    const nestedOlEl = topOlEl.querySelector('.flex-1 > div');
    expect(nestedOlEl?.className.split(' ')).not.toContain('my-2');
  });

  it('handles tab indentation and enforces MAX_LIST_DEPTH on indented nested lists', () => {
    const tabbed = '1. Step\n\t- Level 2\n\t\t- Level 3';
    const blocks = parseMarkdownBlocks(tabbed);
    expect(blocks).toHaveLength(1);
    const ol = blocks[0] as Extract<BlockNode, { type: 'ordered_list' }>;
    expect(ol.items[0].blocks[1].type).toBe('unordered_list');
    const lvl2 = ol.items[0].blocks[1] as Extract<BlockNode, { type: 'unordered_list' }>;
    expect(lvl2.items[0].blocks[1].type).toBe('unordered_list');

    // 12 indented levels stop nesting at depth 10 and keep deeper text
    const deepIndented = Array.from({ length: 12 }, (_, idx) => `${'  '.repeat(idx)}- level ${idx + 1}`).join('\n');
    let cur = parseMarkdownBlocks(deepIndented);
    for (let level = 1; level <= 10; level++) {
      expect(cur.some((b) => b.type === 'unordered_list')).toBe(true);
      const list = cur.find((b) => b.type === 'unordered_list') as Extract<BlockNode, { type: 'unordered_list' }>;
      cur = list.items[0].blocks;
    }
    expect(cur.every((b) => b.type !== 'unordered_list')).toBe(true);
    expect(cur.map((b) => (b.type === 'paragraph' ? b.lines.join(' ') : '')).join(' ')).toContain('level 12');
  });

  it('handles unclosed nested code fences and linksAsText inside sub-bullets while streaming', () => {
    const streaming = `1. **Inspect the host:**
   - See [runbook](https://example.com/runbook)
   - Run:
     \`\`\`bash
     docker logs --tail 20 app`;

    const { container } = render(<MarkdownRenderer content={streaming} linksAsText />);
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
    expect(container.textContent).toContain('runbook (https://example.com/runbook)');
    expect(container.querySelector('pre code')?.textContent).toBe('docker logs --tail 20 app');
  });
});
