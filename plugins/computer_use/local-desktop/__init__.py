"""Built-in ``local-desktop`` computer-use provider: capture/input on the local
desktop through SSH (see :mod:`plugins.computer_use.local-desktop.backend`)."""

from __future__ import annotations

from tools.computer_use.backend import ComputerUseBackend, ComputerUseProvider


class LocalDesktopProvider(ComputerUseProvider):
    name = "local-desktop"
    display_name = "local-desktop (SSH -> local machine)"

    def create_backend(self, *, permission_mode: str) -> ComputerUseBackend:
        from .backend import LocalDesktopBackend, SshCommandRunner, load_config
        config = load_config()
        return LocalDesktopBackend(config=config, runner=SshCommandRunner(config),
                                   permission_mode=permission_mode)

    def is_available(self) -> bool:
        """Cheap check: SSH client present and a target configured (no network, no spawn)."""
        try:
            from .backend import load_config, ssh_available
            return bool(load_config().target) and ssh_available()
        except Exception:
            return False

    def doctor(self):
        from .backend import doctor_main
        return doctor_main()


def register(ctx):
    ctx.register_computer_use_provider(LocalDesktopProvider())
