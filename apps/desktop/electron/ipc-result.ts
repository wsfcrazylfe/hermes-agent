/**
 * IPC result envelope for refusable invokes (the part of the old
 * `cloud-auth-errors.ts` that is not cloud-specific): every handler returns
 * one of the HermesIpcResult shapes, and preload unwraps it back into a
 * value or a rejection. The cloud sign-in sentinel branch is gone with the
 * Hermes Cloud surface.
 */
import { type HermesIpcResult, ipcNotFound, ipcOk } from '../../shared/src/cloud-signin-ipc'

import { isExpectedApiNotFound } from './api-expected-404'
import { TransferDestinationMismatch } from './transfer-destination'

export function withIpcResult<A extends unknown[], R>(
  handler: (...args: A) => Promise<R>
): (...args: A) => Promise<HermesIpcResult<R>> {
  return async (...args: A) => {
    try {
      return ipcOk(await handler(...args))
    } catch (error) {
      if (error instanceof TransferDestinationMismatch) {
        return { hermesIpc: 'transfer-target-changed' }
      }

      if (isExpectedApiNotFound(error)) {
        return ipcNotFound(error.message)
      }

      throw error
    }
  }
}
