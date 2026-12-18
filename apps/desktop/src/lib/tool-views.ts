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
