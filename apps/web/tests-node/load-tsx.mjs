/**
 * Load a real `.ts`/`.tsx` source file into a node test.
 *
 * The repo's own suite runs under `bun test`, and bun is not installed on
 * every machine that reviews this work. A pin nobody can make fail is not a
 * pin, so these suites run under `node --test` instead
 * (`npm run test:node`) and reach the real sources through TypeScript's own
 * transpiler — never a copy of them.
 *
 * `react`, `react-dom/server` and anything else the file imports resolve from
 * whichever installed `node_modules` we can find: this app's, or the sibling
 * main checkout's when the worktree has none.
 */
import fs from 'node:fs'
import path from 'node:path'
import { createRequire } from 'node:module'
import { fileURLToPath } from 'node:url'

const here = path.dirname(fileURLToPath(import.meta.url))
export const appRoot = path.resolve(here, '..')

function findInstalled(start) {
  // This app first, then up the tree, then the sibling main checkout — a
  // worktree is created without node_modules.
  const candidates = []
  let dir = start
  for (;;) {
    candidates.push(path.join(dir, 'node_modules'))
    const up = path.dirname(dir)
    if (up === dir) break
    dir = up
  }
  const marker = path.join('.claude', 'worktrees')
  const idx = start.indexOf(marker)
  if (idx !== -1) {
    const main = start.slice(0, idx)
    candidates.push(path.join(main, 'apps', 'web', 'node_modules'))
  }
  for (const c of candidates) {
    if (fs.existsSync(path.join(c, 'react')) && fs.existsSync(path.join(c, 'typescript'))) return c
  }
  throw new Error(
    'no installed node_modules with react + typescript found; run `bun install` in apps/web.\nLooked in:\n  ' +
      candidates.join('\n  ')
  )
}

const installed = findInstalled(appRoot)
/** `require` rooted at the installed tree, for a package a test needs itself. */
export const nodeRequire = createRequire(path.join(installed, 'anchor.cjs'))
const ts = nodeRequire('typescript')

export const React = nodeRequire('react')
export const { renderToStaticMarkup } = nodeRequire('react-dom/server')

/**
 * Compile one source file and return its exports.
 *
 * `stubs` maps a bare import specifier to the object the file should receive
 * for it. Everything else resolves for real. Imports starting with `@` are
 * mapped the way `tsconfig.json` does, so a source file needs no changes to
 * be loadable here.
 */
export function load(relPath, stubs = {}) {
  const abs = path.join(appRoot, relPath)
  const src = fs.readFileSync(abs, 'utf8')
  const out = ts.transpileModule(src, {
    fileName: abs,
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
      jsx: ts.JsxEmit.ReactJSX,
      esModuleInterop: true,
    },
  }).outputText

  const alias = (id) => {
    if (id.startsWith('@components/')) return path.join(appRoot, 'components', id.slice('@components/'.length))
    if (id.startsWith('@services/')) return path.join(appRoot, 'services', id.slice('@services/'.length))
    if (id.startsWith('@/')) return path.join(appRoot, id.slice(2))
    return null
  }

  const mod = { exports: {} }
  const req = (id) => {
    if (Object.hasOwn(stubs, id)) return stubs[id]
    const aliased = alias(id)
    if (aliased) {
      for (const ext of ['.ts', '.tsx', '']) {
        if (ext && fs.existsSync(aliased + ext)) return load(path.relative(appRoot, aliased + ext), stubs)
      }
      throw new Error(`cannot resolve aliased import ${id}`)
    }
    if (id.startsWith('.')) {
      const base = path.resolve(path.dirname(abs), id)
      for (const ext of ['.ts', '.tsx']) {
        if (fs.existsSync(base + ext)) return load(path.relative(appRoot, base + ext), stubs)
      }
    }
    return nodeRequire(id)
  }

  new Function('require', 'module', 'exports', out)(req, mod, mod.exports)
  return mod.exports
}

/**
 * `t` that returns the key, so a test reads WHICH string the page chose.
 * Interpolations come back as `key(minutes=2)` — no quotes, because React
 * escapes them in the markup and an assert would have to match `&quot;`.
 */
const tFn = (key, opts) => T(key, opts)
const T = (key, opts) =>
  opts
    ? `${key}(${Object.entries(opts)
        .map(([k, v]) => `${k}=${v}`)
        .join(',')})`
    : key
// One frozen object, not a new one per render: react-i18next hands back a
// stable `t`, and a fresh one here would re-run every effect that lists it
// and make the rig's own churn look like the page's.
const translation = { t: tFn }
export const i18nStub = { useTranslation: () => translation }

/**
 * Markup with its HTML entities decoded, so a row can quote the API's own
 * sentence exactly as the API wrote it — apostrophes and all.
 */
export function readable(html) {
  return html
    .replaceAll('&quot;', '"')
    .replaceAll('&#x27;', "'")
    .replaceAll('&#39;', "'")
    .replaceAll('&lt;', '<')
    .replaceAll('&gt;', '>')
    .replaceAll('&amp;', '&')
}

/**
 * lucide icons as `<i data-icon="Name">`, so the icon a branch picked shows up
 * in the markup. The names are the component's choice; the markup is ours.
 */
export const iconStub = new Proxy(
  {},
  {
    get: (_t, name) =>
      typeof name === 'string'
        ? (props) => React.createElement('i', { 'data-icon': name, className: props?.className })
        : undefined,
    has: () => true,
  }
)
