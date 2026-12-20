/**
 * Build-time product variant flag (vite define, from HERMES_DESKTOP_VARIANT).
 * The pandora variant hides upstream-only surfaces: the update machinery
 * (its feed is upstream's) and the cloud machine lifecycle.
 * In dev (no define) it reads as false.
 */
declare const __PANDORA_VARIANT__: boolean | undefined

export const IS_PANDORA: boolean =
  typeof __PANDORA_VARIANT__ !== 'undefined' && __PANDORA_VARIANT__ === true
