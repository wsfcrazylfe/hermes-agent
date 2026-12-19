import { useStore } from '@nanostores/react'
import type { FC } from 'react'

import { useSessionView } from '@/app/chat/session-view'
import { useContributions } from '@/contrib'
import { ContribBoundary, ContribRender } from '@/contrib/react/boundary'
import { TURN_FOOTER_AREA, type TurnFooterContribution, type TurnFooterProps } from '@/lib/tool-views'

/**
 * Renders the plugin footer claimed for this assistant response (area
 * `transcript.turnFooter`) — the per-turn seat a cost/usage line takes, mirroring
 * the dsh turn cost entry. No claim renders nothing; a claim that throws
 * degrades to a chip in ITS slot (a footer is decoration, never load-bearing).
 */
export const TurnCostSlot: FC<TurnFooterProps> = props => {
  const contributions = useContributions(TURN_FOOTER_AREA)
  const view = useSessionView()
  const storedId = useStore(view.$storedId)
  const runtimeId = useStore(view.$runtimeId)
  const sessionId = storedId || runtimeId || null

  for (const c of contributions) {
    const data = c.data as TurnFooterContribution | undefined

    if (data !== undefined && typeof data.render === 'function') {
      const { messageId, turnOrdinal } = props
      const renderFooter = () => data.render({ messageId, sessionId, turnOrdinal })

      return (
        <ContribBoundary id={c.id} variant="chip">
          <ContribRender render={renderFooter} />
        </ContribBoundary>
      )
    }
  }

  return null
}
