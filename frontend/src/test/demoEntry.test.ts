// @vitest-environment node
// The demo's entry point starts the app as main.tsx does, so the demo behaves like LogShed on a phone.
import fs from 'node:fs';
import path from 'node:path';
import { describe, it, expect } from 'vitest';

const read = (file: string) => fs.readFileSync(path.resolve(__dirname, '..', file), 'utf8');

/** The page-wide helpers an entry point calls at start-up: `name();` lines at the top level */
const startupCalls = (source: string) => [...source.matchAll(/^([a-zA-Z]+)\(\);$/gm)].map((m) => m[1]);

describe('demo entry point', () => {
  it('runs every start-up helper the app runs, such as the iPhone focus zoom fix', () => {
    const app = startupCalls(read('main.tsx'));
    expect(app).toContain('preventIosFocusZoom');
    expect(startupCalls(read('demo/main.tsx'))).toEqual(expect.arrayContaining(app));
  });
});
