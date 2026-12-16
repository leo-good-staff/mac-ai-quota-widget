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
]
