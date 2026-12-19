import type { ReactNode } from 'react'

/**
 * The transcript's tool-view slot: a plugin claims a tool name (exact match on
 * the runtime's `toolName`) and draws that call's row itself — the same seam
 * dsh exposes as `tool.call.toolview`. With no claim the built-in tool row
 * stays; a claim that throws falls back to it too.
 */
export const TOOL_VIEW_AREA = 'transcript.toolView'

/** What the claim receives for one tool call. `args` and `result` are the raw
 *  wire values (a streaming call may have partial args and no result yet). */
export interface ToolViewProps {
  toolName: string
  args: unknown
  result: unknown
  isError?: boolean
  toolCallId?: string
  /** The session whose transcript renders this call (stored id, else runtime
   *  id), or null while that chat has no session yet. */
  sessionId: string | null
}

export interface ToolViewContribution {
  /** Tool names this contribution claims. First claim wins per name. */
  tools: readonly string[]
  render: (props: ToolViewProps) => ReactNode
}

/**
 * The transcript's per-turn footer slot: a plugin draws a turn-level footer
 * (e.g. that turn's token/cost line — the dsh "turn cost entry" seam) under the
 * tail row of an assistant response. Only a response group's tail message mounts
 * it, and only a claim renders anything.
 */
export const TURN_FOOTER_AREA = 'transcript.turnFooter'

/** What the claim receives for one assistant response. */
export interface TurnFooterProps {
  /** The session whose transcript renders the turn (stored id, else runtime id). */
  sessionId: string | null
  /** Message id of the response tail the footer sits under. */
  messageId: string
  /** 1-based index of this assistant response within the transcript. */
  turnOrdinal: number
}

export interface TurnFooterContribution {
  render: (props: TurnFooterProps) => ReactNode
}
