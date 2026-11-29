import type {
  FactoryStatusBoard,
  FactoryStatusChange,
  FactoryStatusItem,
  FactoryStatusMilestone,
  FactoryStatusNeed,
  FactoryStatusProject,
} from '../types/index'

/** The reader ships inside this plugin (bin/), a byte copy of the factory plugin's. A repo's own copy is never run: its files are untrusted. */
export const SCRIPT = 'bin/factory-status.py'

/** The directory and each parent up to the root, nearest first. */
export function ancestors(cwd: string): string[] {
  const out: string[] = []
  let dir = cwd.replace(/\/+$/, '') || '/'
  for (;;) {
    out.push(dir)
    if (dir === '/') return out
    dir = dir.slice(0, dir.lastIndexOf('/')) || '/'
  }
}

export const join = (root: string, rel: string) => (root === '/' ? '' : root) + '/' + rel

export const scriptPath = (pluginRoot: string) => join(pluginRoot, SCRIPT)

// -I: isolated mode, no PYTHONPATH, no user site, no script directory on sys.path.
export const lineArgv = (pluginRoot: string, root: string) => [
  'python3', '-I', scriptPath(pluginRoot), '--repo', root, '--line',
]

export const jsonArgv = (pluginRoot: string, root: string) => [
  'python3', '-I', scriptPath(pluginRoot), '--json', '--roots', root,
]

/** First non-empty line of the script's output: the status line, or ''. */
export const parseLine = (stdout: string): string =>
  stdout.split('\n').map(l => l.trim()).find(l => l !== '') ?? ''

const isObj = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v)

const arr = (v: unknown): Record<string, unknown>[] => (Array.isArray(v) ? v.filter(isObj) : [])

const items = (v: unknown): FactoryStatusItem[] =>
  arr(v).map(o => ({ id: String(o.id), state: String(o.state) }))

/**
 * Reads `--json` output: {projects: [{changes: [...]}]}. Picks the change with
 * `current` set, else a `needs-you` one, else the last listed (the newest).
 */
export function parseBoard(stdout: string): FactoryStatusBoard | null {
  let data: unknown
  try {
    data = JSON.parse(stdout)
  } catch {
    return null
  }
  if (!isObj(data)) return null
  const changes = arr(data.projects).flatMap(p => arr(p.changes))
  const change =
    changes.find(c => c.current != null) ??
    changes.find(c => c.column === 'needs-you') ??
    changes[changes.length - 1]
  if (!change) return null

  const milestones = arr(change.milestones)
  const cur = isObj(change.current) ? change.current : null
  const running = cur && milestones.find(m => m.id === cur.milestone)
  const needs = isObj(change.needs) ? change.needs : null

  return {
    change: String(change.slug),
    title: String(change.title ?? ''),
    column: String(change.column ?? ''),
    milestones: items(milestones),
    tasks: items(running?.tasks),
    needs: needs ? String(needs.text ?? '') : '',
    where: needs ? String(needs.where ?? '') : '',
  }
}

/** Every project under the reader's default roots (~/projects): used outside a factory repo. */
export const overviewArgv = (pluginRoot: string) => ['python3', '-I', scriptPath(pluginRoot), '--json']

const str = (v: unknown) => (v == null ? '' : String(v))
const num = (v: unknown) => (typeof v === 'number' ? v : 0)

const need = (o: Record<string, unknown>): FactoryStatusNeed => ({
  kind: str(o.kind), text: str(o.text), cmd: str(o.cmd), where: str(o.where), since: str(o.since), milestone: str(o.milestone),
})

const milestone = (m: Record<string, unknown>): FactoryStatusMilestone => ({
  id: str(m.id),
  title: str(m.title),
  layer: str(m.layer),
  state: str(m.state),
  tasks: arr(m.tasks).map(t => ({ id: str(t.id), state: str(t.state), title: str(t.title), model: str(t.model), effort: str(t.effort) })),
  gapRound: num(m.gapRound),
  gapRounds: num(m.gapRounds),
  verifier: isObj(m.verifier) && m.verifier.result != null ? { result: str(m.verifier.result), sha: str(m.verifier.sha) } : null,
  security: isObj(m.security) ? { result: str(m.security.result), sha: str(m.security.sha), round: str(m.security.round) } : null,
})

const change = (c: Record<string, unknown>): FactoryStatusChange => {
  const cur = isObj(c.current) ? c.current : null
  const all = arr(c.needsAll).map(need)
  return {
    slug: str(c.slug),
    title: str(c.title),
    column: str(c.column),
    stage: str(c.stage),
    milestones: arr(c.milestones).map(milestone),
    current: cur ? { milestone: str(cur.milestone), index: num(cur.milestoneIndex), count: num(cur.milestoneCount) } : null,
    needs: all.length > 0 ? all : isObj(c.needs) ? [need(c.needs)] : [],
    questions: arr(c.questions).filter(q => q.open !== false).map(q => ({ id: str(q.id), milestone: str(q.milestone), text: str(q.text) })),
    failures: arr(c.failures).map(f => ({ milestone: str(f.milestone), text: str(f.text), sha: str(f.sha) })),
  }
}

/** Reads `--json` output into projects with their changes, or null when it is not the reader's JSON. */
export function parseProjects(stdout: string): FactoryStatusProject[] | null {
  let data: unknown
  try {
    data = JSON.parse(stdout)
  } catch {
    return null
  }
  if (!isObj(data) || !Array.isArray(data.projects)) return null
  return arr(data.projects).map(p => ({ name: str(p.name), changes: arr(p.changes).map(change) }))
}

/** The change a repo's pane shows: the running one, else one that needs you, else the newest. */
export const pickChange = (changes: FactoryStatusChange[]): FactoryStatusChange | undefined =>
  changes.find(c => c.current) ?? changes.find(c => c.column === 'needs-you') ?? changes[changes.length - 1]

export const BOARD_URL = 'http://127.0.0.1:8765/'

/** The bundled board script: a byte copy of the factory plugin's, which installs a launchd agent. */
export const boardPath = (pluginRoot: string) => join(pluginRoot, 'bin/factory-board.py')

export const installArgv = (pluginRoot: string) => ['python3', '-I', boardPath(pluginRoot), 'install']

/** HTTP status of the board, printed alone; with `wait`, retries a refused connection for a few seconds. */
export const probeArgv = (wait = false) => [
  'curl', '-s', '-o', '/dev/null', '-w', '%{http_code}', '--max-time', '2',
  ...(wait ? ['--retry', '8', '--retry-delay', '1', '--retry-connrefused'] : []),
  BOARD_URL,
]
