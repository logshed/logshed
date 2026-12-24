import { existsSync, readdirSync, statSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { dirname, posix, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { defineConfig, type MarkdownRenderer } from 'vitepress'
import { address, movedPages, pagesInSidebar, rewrites, sidebar } from './pages'

const siteDir = resolve(dirname(fileURLToPath(import.meta.url)), '..')
const docsDir = resolve(siteDir, '../docs')
const siteUrl = 'https://docs.logshed.dev'
const repoUrl = 'https://github.com/logshed/logshed'

// Left on GitHub: the technical specification, which is written for work on the code, except the public API, and the
// changelog of old versions, so that a search finds only what is true now.
const isSpecification = (file: string) =>
  file === 'SPEC.md' || (file.startsWith('spec/') && file !== 'spec/api/endpoints-v1.md')
const isPublished = (file: string) =>
  file.endsWith('.md') && !file.startsWith('changelog/') && !isSpecification(file) && !(file in movedPages)

const published = (readdirSync(docsDir, { recursive: true }) as string[])
  .map((file) => file.replaceAll('\\', '/'))
  .filter(isPublished)
const unlisted = published.filter((file) => !pagesInSidebar.includes(file))
if (unlisted.length) throw new Error(`Add to .vitepress/pages.ts: ${unlisted.join(', ')}`)

/**
 * Points the links in docs/, written for GitHub, at the site: to the page's address, to the page that replaced a
 * moved one, or to GitHub for a file the site does not have.
 */
function siteLinks(md: MarkdownRenderer) {
  md.core.ruler.push('site_links', (state) => {
    // env.realPath is set when the page's address differs from its file (rewrites)
    const from = posix.relative(docsDir, state.env.realPath ?? state.env.path)
    for (const token of state.tokens.flatMap((t) => t.children ?? [])) {
      const href = token.type === 'link_open' ? token.attrGet('href') : null
      if (!href || /^([a-z][a-z0-9+.-]*:|\/|#)/i.test(href)) continue
      const [path, hash] = href.split('#')
      const file = posix.normalize(posix.join(posix.dirname(from), decodeURI(path)))
      const anchor = hash ? `#${hash}` : ''
      if (file in movedPages) {
        token.attrSet('href', address(movedPages[file]))
      } else if (!file.startsWith('..') && isPublished(file)) {
        token.attrSet('href', address(file) + anchor)
      } else {
        const onDisk = resolve(docsDir, file)
        if (!existsSync(onDisk)) throw new Error(`${from}: ${href} does not exist`)
        const kind = statSync(onDisk).isDirectory() ? 'tree' : 'blob'
        token.attrSet('href', `${repoUrl}/${kind}/main/${posix.normalize(posix.join('docs', file))}${anchor}`)
      }
    }
  })
}

/** The page's introduction as plain text, for search engines and link previews. Empty if it has none. */
function introduction(source: string): string {
  const paragraph = source
    .split(/^## /m)[0]
    .split(/\n\s*\n/)
    .map((block) => block.trim())
    .find((block) => /^[A-Za-z`*[]/.test(block) && !block.startsWith('```') && !/^[*-] /.test(block))
  const text = (paragraph ?? '')
    .replace(/\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/[`*]/g, '')
    .replace(/"/g, "'")
    .replace(/\s+/g, ' ')
  if (text.length < 50) return ''
  return text.length <= 160 ? text : text.slice(0, 157).replace(/\s+\S*$/, '') + '...'
}

export default defineConfig({
  title: 'LogShed',
  titleTemplate: ':title | LogShed Docs',
  description: 'How to install, configure and use LogShed, the single-container log server for home labs.',
  lang: 'en',
  // Dark until the reader picks light, as in LogShed itself
  appearance: 'dark',
  srcDir: '../docs',
  srcExclude: ['changelog/**', 'SPEC.md', 'spec/!(api)/**', 'spec/*.md', 'spec/api/!(endpoints-v1).md', ...Object.keys(movedPages)],
  rewrites,
  cleanUrls: true,
  sitemap: { hostname: siteUrl },
  head: [
    ['link', { rel: 'icon', href: '/favicon.svg', type: 'image/svg+xml' }],
    ['meta', { property: 'og:site_name', content: 'LogShed Docs' }],
    ['meta', { property: 'og:type', content: 'article' }],
  ],
  markdown: {
    theme: { light: 'github-light-high-contrast', dark: 'github-dark-high-contrast' },
    // The same anchors as GitHub, so a #link works in both places
    anchor: {
      slugify: (s) =>
        s
          .trim()
          .toLowerCase()
          .replace(/[^\p{L}\p{N}_\- ]/gu, '')
          .replace(/ /g, '-'),
    },
    languageAlias: { env: 'dotenv' },
    config: siteLinks,
  },
  vite: {
    publicDir: resolve(siteDir, 'public'),
    // The pages are outside this folder, so tell Vite where their imports are installed
    resolve: {
      alias: [
        { find: /^vue\/server-renderer$/, replacement: resolve(siteDir, 'node_modules/vue/server-renderer') },
        { find: /^vue$/, replacement: resolve(siteDir, 'node_modules/vue') },
      ],
    },
    server: { fs: { allow: [siteDir, docsDir] } },
  },
  async transformPageData(pageData) {
    if (pageData.relativePath === '404.md') return
    const source = await readFile(resolve(docsDir, pageData.filePath), 'utf8')
    if (pageData.filePath === 'spec/api/endpoints-v1.md') pageData.frontmatter.pageClass = 'endpoint-tables'
    pageData.description = introduction(source)
  },
  transformHead({ pageData, title, description }) {
    if (pageData.relativePath === '404.md') return
    const url = siteUrl + '/' + pageData.relativePath.replace(/\.md$/, '').replace(/(^|\/)index$/, '$1')
    return [
      ['link', { rel: 'canonical', href: url }],
      ['meta', { property: 'og:url', content: url }],
      ['meta', { property: 'og:title', content: title }],
      ['meta', { property: 'og:description', content: description }],
    ]
  },
  themeConfig: {
    logo: '/favicon.svg',
    siteTitle: 'LogShed Docs',
    nav: [
      { text: 'Guides', link: address('index.md'), activeMatch: '^/(?!api$)' },
      { text: 'API', link: address('spec/api/endpoints-v1.md'), activeMatch: '^/api$' },
      { text: 'Demo', link: 'https://demo.logshed.dev' },
      { text: 'Website', link: 'https://logshed.dev' },
    ],
    sidebar,
    outline: [2, 3],
    search: { provider: 'local' },
    socialLinks: [{ icon: 'github', link: repoUrl }],
    editLink: { pattern: `${repoUrl}/edit/main/docs/:path`, text: 'Edit this page on GitHub' },
    externalLinkIcon: true,
  },
})
