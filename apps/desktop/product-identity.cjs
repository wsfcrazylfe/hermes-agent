// The desktop product identity — THE single source for every name-shaped
// value a variant owns. HERMES_DESKTOP_VARIANT=light builds "Hermes
// Light", the remote-only client; everything else is full "Hermes".
//
// Consumed at build time by electron-builder.config.cjs (packaging
// identity). electron/product-identity.ts is the typed runtime accessor.
// @ts-check
/// <reference types="node" />
'use strict'

const variants = {
  '': { display: 'Hermes', kebab: 'hermes', pascal: 'Hermes' },
  light: {
    display: 'Hermes Light',
    kebab: 'hermes-light',
    pascal: 'HermesLight'
  },
  pandora: {
    display: 'Pandora',
    kebab: 'pandora',
    pascal: 'Pandora'
  },
  bundled: {
    display: 'Hermes Agent',
    kebab: 'hermes-bundled',
    pascal: 'HermesBundled'
  }
}

const variant = process.env.HERMES_DESKTOP_VARIANT || ''
if (!['', 'light', 'bundled', 'store', 'pandora'].includes(variant)) {
  throw new Error(`Unknown HERMES_DESKTOP_VARIANT ${variant}. expected one of (empty), light, bundled, store, pandora`)
}

// 'store' is a Store-submission packaging identity layered on the bundled
// variant: same Electron app (displayName/appId/appNamePascal -> shared
// userData + single-instance lock with the out-of-store install), different
// MSIX package identity. The Store re-signs on submission.
const store = variant === 'store'
const pandora = variant === 'pandora'
// Pandora is a rebranded remote-only client: it runs the Light shape (no
// runtime, no feed, external update owner) under its own OS identity.
const light = variant === 'light' || pandora
const name = variants[store ? 'bundled' : (variant || '')]

// The electron-updater feed channel this build PUBLISHES to. A canary
// tag (canary.YYYYMMDDTHHMMSSZ-vX.Y.Z) writes canary.yml / light-canary.yml;
// stable tags write latest.yml / light.yml. Keyed on the payload tag so
// the one release workflow serves both channels — a canary build can
// never overwrite the stable feed file, and vice versa.
const canary = /^canary\.20\d{6}T\d{6}Z-v\d+\.\d+\.\d+$/.test(process.env.HERMES_PAYLOAD_TAG || '')

// Nonstable installs own their package family and local desktop state. The
// seven-character commit suffix also names the CLI and fits MSIX's name cap.
const buildCommitEnv = process.env.HERMES_BUILD_COMMIT || ''
const buildCommit = /^[a-f0-9]{40}$/.test(buildCommitEnv) ? buildCommitEnv.slice(0, 7) : null
// A commit build's claim tag (commit.YYYYMMDDTHHMMSSZ-vX.Y.Z) names a commit build: it must carry the
// commit identity, never fall through to the stable identity and its `latest` feed.
if (/^commit\./.test(process.env.HERMES_PAYLOAD_TAG || '') && !buildCommit) {
  throw new Error('A commit build tag requires HERMES_BUILD_COMMIT (the commit identity)')
}
const displayName = buildCommit
  ? `${name.display} ${buildCommit}`
  : canary
    ? `${name.display} Canary`
    : name.display

const kebabSuffix = buildCommit ? `-${buildCommit}` : canary ? '-canary' : ''
const pascalSuffix = buildCommit ? `Commit${buildCommit}` : canary ? 'Canary' : ''
const cliBase = pandora ? 'pandora' : light ? 'hermes-light' : 'hermes'
const cliName = `${cliBase}${kebabSuffix}`
// A canary builds the Store package too (the canary runs every stable lane), but only stable
// releases ever submit one: canary publication never reaches the Store job.
if (store && buildCommit) {
  throw new Error('Store packaging is only eligible for release tags')
}

/** @typedef {import("./product-identity.d.cts")} ProductIdentity */

// The pandora variant carries Pandora's own package identity (matching the
// Pandora Windows client, com.pandora.client.windows): the OS must never see
// the upstream Hermes brand — appId drives AppUserModelId (taskbar grouping,
// notification identity), the PE version resource and the userData family.
const pandoraAppId = pandora ? 'com.pandora.client.windows' : null

/** @type {ProductIdentity} */
const identity = {
  store,
  light,
  pandora,
  displayName,
  appId: pandoraAppId ?? `com.nousresearch.${name.kebab}${kebabSuffix}`,
  // Store and commit builds do not publish a release feed.
  // Store, commit and pandora builds never publish a feed: the pandora variant
  // is a rebranded remote client — publishing to the upstream Hermes feed
  // would leak this build's identity there and could never be served to it.
  channel: store || buildCommit || pandora ? null : light ? (canary ? 'light-canary' : 'light') : (canary ? 'canary' : 'latest'),
  appNamePascal: `${name.pascal}${pascalSuffix}`,
  artifactNamePascal: name.pascal,
  windowsExecutableName: kebabSuffix ? cliName : displayName,
  cliName,
  // Pandora's MSIX identity matches its own Windows package
  // (Pandora.Desktop), never the upstream NousResearch.* family.
  msixAppIdWithOrg: pandora ? `Pandora.Desktop${pascalSuffix}` : `NousResearch.${name.pascal}${pascalSuffix}`,
  ...(store
    ? {
        storeMsix: {
          // Partner Center publisher identity (the account's publisher ID) —
          // validated + re-signed by the Store on submission. Canary builds use
          // a distinct non-production identity name so a staged canary bundle
          // can never pass for a stable Partner Center submission.
          identityName: canary ? 'NousResearchInc.HermesAgentCanary' : 'NousResearchInc.HermesAgent',
          publisher: 'CN=EE6D86E4-606F-4E38-B940-AD7248C9D519',
          publisherDisplayName: 'Nous Research Inc.'
        }
      }
    : {})
}

const { channelBuildRequest } = require('../../scripts/msix-shared.mjs')
const request = channelBuildRequest()

// A channel created with --branding stable copies stable's identity, so it IS
// the regular app. It must also run like one: a token would make the runtime
// pin a userData dir and single-instance lock that installed stable doesn't use.
// The updater reads the token from the stamped request, not from this export.
const officialChannel =
  request !== null &&
  ['appId', 'displayName', 'appNamePascal', 'artifactNamePascal', 'windowsExecutableName', 'cliName', 'msixAppIdWithOrg'].every(
    key => request.identity[key] === identity[key]
  )

module.exports = !request
  ? identity
  : Object.freeze(
      officialChannel
        ? { ...identity, channel: request.channel }
        : { ...request.identity, store: false, light: false, channel: request.channel }
    )
