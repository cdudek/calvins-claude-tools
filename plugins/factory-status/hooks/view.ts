import type { FactoryStatusChange, FactoryStatusNeed, FactoryStatusProject } from '../types/index'
import { BOARD_URL, pickChange } from './status'

/** One row of the pane: plain data, so the same rows draw on every surface and in tests. */
export type Line = { text: string; color?: string; bold?: boolean; dim?: boolean; wrap?: boolean }

const MERGED = ['merged', 'shipped']
const FAILURES_SHOWN = 3

/** "3h", "12m": how long since an ISO time, '' when unknown. */
export function age(since: string, now: number): string {
  const t = Date.parse(since)
  if (Number.isNaN(t)) return ''
  const m = Math.max(0, Math.round((now - t) / 60_000))
  return m < 60 ? `${m}m` : m < 2880 ? `${Math.floor(m / 60)}h` : `${Math.floor(m / 1440)}d`
}

const cut = (text: string, cols: number) => (cols > 1 && text.length > cols ? text.slice(0, cols - 1) + '…' : text)

function needLines(n: FactoryStatusNeed, now: number, cols: number): Line[] {
  const wait = age(n.since, now)
  return [
    { text: cut(`! ${n.text}${wait ? ` · waits ${wait}` : ''}`, cols), color: 'yellow' },
    ...(n.cmd ? [{ text: `  ${n.cmd}`, wrap: true }] : []),
  ]
}

function changeLines(c: FactoryStatusChange, now: number, cols: number): Line[] {
  const out: Line[] = [{ text: cut(`${c.slug} · ${c.stage || c.column} · [pane is read-only]`, cols), bold: true }]

  if (c.needs.length > 0) {
    out.push({ text: `Needs you (${c.needs.length})`, bold: true, color: 'yellow' })
    for (const n of c.needs) out.push(...needLines(n, now, cols))
  }

  const cur = c.current && c.milestones.find(m => m.id === c.current?.milestone)
  if (cur) {
    out.push({ text: cut(`Now: ${cur.id} · ${cur.title}${cur.layer ? ` · ${cur.layer}` : ''}`, cols), bold: true })
    for (const t of cur.tasks) {
      const how = [t.model, t.effort].filter(Boolean).join('/')
      out.push({ text: cut(`  ${t.id} ${t.state}${t.title ? ` ${t.title}` : ''}${how ? ` (${how})` : ''}`, cols) })
    }
    const facts = [
      cur.verifier ? `verifier ${cur.verifier.result}${cur.verifier.sha ? ` ${cur.verifier.sha}` : ''}` : '',
      cur.security ? `security ${cur.security.result}${cur.security.sha ? ` ${cur.security.sha}` : ''}` : '',
      cur.gapRounds > 0 ? `gap ${cur.gapRound}/${cur.gapRounds}` : '',
    ].filter(Boolean)
    if (facts.length > 0) out.push({ text: cut(`  ${facts.join(' · ')}`, cols), dim: true })
  }

  if (c.milestones.length > 0) {
    out.push({ text: 'Milestones', bold: true })
    const merged = c.milestones.filter(m => MERGED.includes(m.state))
    if (merged.length > 0) {
      const range = merged.length > 1 ? `${merged[0]!.id}..${merged[merged.length - 1]!.id}` : merged[0]!.id
      out.push({ text: cut(`  ${range} merged (${merged.length})`, cols), dim: true })
    }
    for (const m of c.milestones.filter(m => !MERGED.includes(m.state))) {
      out.push({ text: cut(`  ${m.id} ${m.state}${m.title ? ` ${m.title}` : ''}`, cols) })
    }
  }

  if (c.questions.length > 0) {
    out.push({ text: 'Questions', bold: true })
    for (const q of c.questions) out.push({ text: cut(`  ${q.id}${q.milestone ? ` (${q.milestone})` : ''} ${q.text}`, cols) })
  }

  if (c.failures.length > 0) {
    out.push({ text: 'Failures', bold: true })
    for (const f of c.failures.slice(-FAILURES_SHOWN)) {
      out.push({ text: cut(`  ${f.milestone} ${f.text}${f.sha ? ` ${f.sha}` : ''}`, cols), color: 'red' })
    }
  }
  return out
}

function overviewLines(projects: FactoryStatusProject[], now: number, cols: number): Line[] {
  const out: Line[] = []
  for (const p of projects) {
    for (const c of p.changes.filter(c => c.column !== 'done')) {
      const at = c.current ? ` ${c.current.milestone}${c.current.count > 0 ? ` (${c.current.index}/${c.current.count})` : ''}` : ''
      out.push({ text: cut(`${p.name} ${c.slug} ${c.stage || c.column}${at}`, cols) })
      for (const n of c.needs) out.push(...needLines(n, now, cols).map(l => ({ ...l, text: '  ' + l.text })))
    }
  }
  if (out.length === 0 && projects.length > 0) out.push({ text: 'No active factory changes.', dim: true })
  return out
}

/**
 * The pane's rows. `projects` is null until the first read returns; `inRepo` says
 * whether the session is in a factory repo (one change in full) or not (every project).
 */
export function paneLines(projects: FactoryStatusProject[] | null, inRepo: boolean, now: number, cols: number): Line[] {
  if (projects === null) return [{ text: 'Loading…', dim: true }]
  if (inRepo) {
    const c = pickChange(projects.flatMap(p => p.changes))
    return c ? changeLines(c, now, cols) : [{ text: 'No factory change in this repo.', dim: true }]
  }
  if (projects.length === 0) return [{ text: 'No factory projects found.', dim: true }]
  return [...overviewLines(projects, now, cols), { text: `Board: ${BOARD_URL}`, dim: true }]
}
