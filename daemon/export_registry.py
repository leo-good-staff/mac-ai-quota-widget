"""Emit data-only defaults for clients reading snapshots from older daemons."""
import json

from ai_quota_daemon.providers import registry_defaults

if __name__ == "__main__":
    print(json.dumps({"provider_registry": registry_defaults()}, ensure_ascii=False))
