"""Discover trusted, installed Python modules only. No user plugin search path."""
from collections import Counter
from functools import cache
from importlib import import_module
from pathlib import Path
import warnings

from ..base import Channel, ProviderPlugin


@cache
def builtin_plugins() -> tuple[ProviderPlugin, ...]:
    candidates = []
    for path in sorted(Path(__file__).parent.glob("[a-z]*.py")):
        if path.is_symlink() or not path.is_file() or not path.stem.isidentifier():
            continue
        try:
            module = import_module(f".{path.stem}", __name__)
            for cls in vars(module).values():
                if isinstance(cls, type) and cls.__module__ == module.__name__ and issubclass(cls, ProviderPlugin):
                    plugin = cls()
                    plugin.validate()
                    candidates.append(plugin)
        except Exception as exc:
            warnings.warn(f"Skipping invalid provider {path.name} ({type(exc).__name__})")

    # An alias may never claim another provider or channel. Never resolve
    # competing owners by import order, display name or a configurable rank.
    owners: dict[str, list[ProviderPlugin]] = {}
    for p in candidates:
        for key in {p.provider_id, *p.channel_ids}:
            owners.setdefault(key, []).append(p)
    accepted = []
    for p in candidates:
        if any(len(owners[k]) > 1 for k in (p.provider_id, *p.channel_ids)):
            warnings.warn(f"Conflicting provider/channel ID for {p.provider_id}")
            continue
        accepted.append(p)
    aliases = Counter(alias for p in accepted for alias in p.aliases)
    for p in accepted:
        p.aliases = tuple(a for a in p.aliases if a not in owners and aliases[a] == 1)
    return tuple(sorted(accepted, key=lambda p: (p.order, p.provider_id)))


@cache
def catalog() -> dict[str, tuple[str, Channel]]:
    return {ch.id: (p.provider_id, ch) for p in builtin_plugins() for ch in p.channels}


def registry_defaults():
    return [p.to_registry_entry(False) for p in builtin_plugins()]
