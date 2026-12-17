"""Built-in orthogonal provider plugins."""

from .antigravity import AntigravityProvider
from .bailian import BailianProvider
from .codex import CodexProvider
from .kimi import KimiProvider
from .minimax import MiniMaxProvider
from .workbuddy import WorkBuddyProvider

__all__ = [
    "AntigravityProvider",
    "BailianProvider",
    "CodexProvider",
    "KimiProvider",
    "MiniMaxProvider",
    "WorkBuddyProvider",
    "builtin_plugins",
]


def builtin_plugins() -> tuple[
    CodexProvider
    | AntigravityProvider
    | KimiProvider
    | BailianProvider
    | MiniMaxProvider
    | WorkBuddyProvider,
    ...,
]:
    """Return built-in provider instances in canonical display order."""
    return (
        CodexProvider(),
        AntigravityProvider(),
        KimiProvider(),
        BailianProvider(),
        MiniMaxProvider(),
        WorkBuddyProvider(),
    )
