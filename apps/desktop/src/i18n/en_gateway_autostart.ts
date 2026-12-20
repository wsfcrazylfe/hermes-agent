import type { GatewayAutostartCopy } from './types_gateway_autostart'

export const enGatewayAutostart: GatewayAutostartCopy = {
  sectionTitle: 'Startup',
  title: 'Run Pandora in the background at login',
  tooltip:
    'Routines and phone connections work without opening the app. If this is off, open Pandora after you log in to use them.',
  changeLater: 'You can change this anytime in Settings → Gateway.',
  infoLabel: 'About running Pandora in the background',
  status: {
    updating: 'Updating…',
    activeLaunchd: 'Active · macOS LaunchAgent',
    activeSystemd: 'Active · systemd user service',
    activeWindows: 'Active · Windows login startup',
    activeGeneric: 'Active · login service installed'
  },
  applyFailed: "Couldn't turn on running in the background. You can change this later in Settings.",
  loadFailed: "Couldn't read the background setting",
  saveFailed: "Couldn't change the background setting",
  unavailable: {
    managed: 'Your system configuration manages this, so Pandora cannot change it here.',
    aliasUnavailable:
      'Turn on the Pandora app execution alias in Windows Settings > Apps > Advanced app settings > App execution aliases, then try again.',
    container: 'Not available when Pandora runs in a container.',
    unsupported: "This computer can't run Pandora in the background at login."
  }
}
