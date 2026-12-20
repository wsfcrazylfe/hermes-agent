/**
 * neutral-wire.ts
 *
 * Desktop-side wire-name translation for connections that go through the
 * Pandora proxy. The live gateway speaks ``X-Hermes-*`` headers; a desktop
 * client pointed at the proxy instead speaks neutral names
 * (``X-Session-Key`` / ``X-Session-Token`` / ``X-Session-Id`` /
 * ``X-Gateway-Ticket`` / ``X-Token``). The proxy translates names only —
 * values, bodies, and WebSocket frames are untouched.
 *
 * Detection (any one is enough):
 *   - connection config ``neutralWire: true`` (global flag)
 *   - the request URL host contains ``proxyMarker`` (default ``pandora-proxy``)
 *   - a registry connection whose origin matches the URL and carries
 *     ``neutralWire: true`` (per-connection opt-in)
 *
 * Default off: when none of the above match, every helper below is a no-op
 * and the desktop keeps attaching ``X-Hermes-*`` exactly as before.
 */

export const GATEWAY_TO_NEUTRAL: Record<string, string> = {
  'X-Hermes-Session-Key': 'X-Session-Key',
  'X-Hermes-Session-Token': 'X-Session-Token',
  'X-Hermes-Session-Id': 'X-Session-Id',
  'X-Hermes-Gateway-Ticket': 'X-Gateway-Ticket',
  'X-Hermes-Token': 'X-Token'
}

export const NEUTRAL_TO_GATEWAY: Record<string, string> = Object.fromEntries(
  Object.entries(GATEWAY_TO_NEUTRAL).map(([g, n]) => [n, g])
)

export const DEFAULT_PROXY_MARKER = 'pandora-proxy'

export interface NeutralWireOptions {
  /** Global opt-in from connection config. */
  neutralWire?: boolean
  /** Host-substring marker (default 'pandora-proxy'). */
  proxyMarker?: string
  /** Per-connection opt-in: a registry connection matching this origin. */
  connectionNeutralWire?: boolean
}

function hostnameOf(url: string): string {
  try {
    return new URL(url).hostname.toLowerCase()
  } catch {
    return ''
  }
}

/** True when a request to *url* should use neutral wire names. */
export function isNeutralWireTarget(url: string, options: NeutralWireOptions = {}): boolean {
  if (options.neutralWire === true || options.connectionNeutralWire === true) {
    return true
  }
  const marker = (options.proxyMarker ?? DEFAULT_PROXY_MARKER).toLowerCase()
  return marker !== '' && hostnameOf(url).includes(marker)
}

/**
 * Return a copy of *headers* with ``X-Hermes-*`` keys renamed to their
 * neutral counterparts when *url* is a neutral-wire target. No-op (same
 * object identity preserved via a fresh copy) otherwise. Values are never
 * modified; only names change. Unknown header names pass through untouched.
 */
export function neutralizeWireHeaders(
  headers: Record<string, string> | undefined,
  url: string,
  options: NeutralWireOptions = {}
): Record<string, string> {
  if (!headers) {
    return {}
  }
  if (!isNeutralWireTarget(url, options)) {
    return { ...headers }
  }
  const out: Record<string, string> = {}
  for (const [name, value] of Object.entries(headers)) {
    const neutral = GATEWAY_TO_NEUTRAL[name]
    out[neutral ?? name] = value
  }
  return out
}

/**
 * Reverse mapping for response headers (gateway -> neutral), used where the
 * desktop reads a gateway-named response header back. Same no-op rule.
 */
export function deneutralizeWireHeaders(
  headers: Record<string, string> | undefined,
  url: string,
  options: NeutralWireOptions = {}
): Record<string, string> {
  if (!headers) {
    return {}
  }
  if (!isNeutralWireTarget(url, options)) {
    return { ...headers }
  }
  const out: Record<string, string> = {}
  for (const [name, value] of Object.entries(headers)) {
    const neutral = NEUTRAL_TO_GATEWAY[name]
    out[neutral ?? name] = value
  }
  return out
}
