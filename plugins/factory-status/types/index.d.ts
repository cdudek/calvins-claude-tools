export type FactoryStatusItem = { id: string; state: string }

export type FactoryStatusBoard = {
  /** The change's slug. */
  change: string
  title: string
  /** needs-you | building | ready | backlog | done */
  column: string
  milestones: FactoryStatusItem[]
  /** Tasks of the current milestone; empty when none runs. */
  tasks: FactoryStatusItem[]
  /** The needs-you text, or '' when nothing waits on the owner. */
  needs: string
  /** Where the owner acts on the needs text, or ''. */
  where: string
}

export type FactoryStatusNeed = { kind: string; text: string; cmd: string; where: string; since: string; milestone: string }

export type FactoryStatusTask = { id: string; state: string; title: string; model: string; effort: string }

export type FactoryStatusMilestone = {
  id: string
  title: string
  layer: string
  state: string
  tasks: FactoryStatusTask[]
  gapRound: number
  gapRounds: number
  verifier: { result: string; sha: string } | null
  security: { result: string; sha: string; round: string } | null
}

/** One change as the pane shows it; '' and [] where the reader gave nothing. */
export type FactoryStatusChange = {
  slug: string
  title: string
  column: string
  stage: string
  milestones: FactoryStatusMilestone[]
  /** The running milestone and its place in the plan, or null. */
  current: { milestone: string; index: number; count: number } | null
  needs: FactoryStatusNeed[]
  questions: { id: string; milestone: string; text: string }[]
  failures: { milestone: string; text: string; sha: string }[]
}

export type FactoryStatusProject = { name: string; changes: FactoryStatusChange[] }

declare module 'claude-code' {
  interface PluginState {
    'factory-status': {
      /** Repo root holding .factory/factory-status.py, or '' when none. */
      root: string
      /** The last status line, '' when no run is active. */
      line: string
      /** The band is hidden ([–] button); persisted in $.store. */
      hidden: boolean
      board: Shaped<FactoryStatusBoard | null>
      /** What the pane draws: the repo's project, or every project outside a repo; null until the first read returns. */
      projects: Shaped<FactoryStatusProject[] | null>
    }
  }
}
