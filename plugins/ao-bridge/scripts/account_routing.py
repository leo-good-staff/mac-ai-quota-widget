"""Account and bucket policy. No host I/O, discovery or execution."""
import hashlib
import re

NATIVE = {"codex": "ao-codex", "agy-gemini": "ao-agy", "agy-claude": "ao-agy"}
REGISTRY = {"ao-codex": "codex", "ao-agy": "antigravity"}


def pool_revision(content: bytes) -> str:
    """Keep the full SHA-256 without exposing long unbroken hex strings."""
    return hashlib.sha256(content).digest().hex("-", 4)


def account_key(value):
    if value is None:
        return "default"
    if (not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", value)
            or re.search("[a-f0-9]{16}|^sk-|^sess_", value)):
        raise ValueError("账号键无效")
    return value


def label(value):
    if (isinstance(value, str) and re.fullmatch(r"[\w .()/+-]{1,64}", value)
            and not re.search("[a-fA-F0-9]{16}|sk-|sess_", value)):
        return value
    return None


def capability(provider):
    native = provider in NATIVE
    return dict(quota_provider=provider, quota_scope="multi_native" if native else "single_only",
                exec_scope="native_selectable" if native else "inspect_only",
                manage_mode="ao_desktop_managed" if native else "local_registry",
                runtime_lock_basis="observable_only" if native else "none",
                runtime_lock_verified=False, exec_verified=False)


def executable(cap):
    return (cap.get("exec_scope") in {"native_selectable", "isolated_exec"}
            and cap.get("quota_scope") in {"multi_native", "multi_isolated"}
            and cap.get("pre_delivery_verify", True) is True
            and cap.get("runtime_lock_basis") == "platform_native_lock"
            and cap.get("runtime_lock_verified") is True and cap.get("exec_verified") is True)


def current_member(member):
    return (member.get("identity_verified") is True and member.get("state") == "active"
            and bool(re.fullmatch(r"v1:[0-9a-f]{8}(?:-[0-9a-f]{8}){3}", str(member.get("ao_identity_version")))))


def bucket_error(row):
    states = [str(row.get(k, "")).lower() for k in ("status", "error_code", "auth_state", "state")]
    if "account_missing" in states or "removed" in states:
        return "account_missing"
    if any(s in ("signed_out", "broken", "unauthorized", "auth_blocked",
                 "agent_account_signed_out") for s in states):
        return "auth_blocked"
    if "unsupported" in states:
        return "unsupported"
    if row.get("status") != "ok" or row.get("error_code"):
        return "limits_missing" if "limits_missing" in states else "unknown"


def channel_accounts(buckets):
    channels = {channel: {} for channel in REGISTRY}
    for bucket, view in buckets.items():
        provider, key = bucket.split("::")
        accounts = channels[NATIVE[provider]]
        cap = capability(provider)
        cap.pop("quota_provider")
        item = accounts.setdefault(key, dict(account_key=key, alias=view["alias"], org_name=view["org_name"],
                                             is_default=view["is_default"], auth_state="unknown", buckets={}, **cap))
        item["buckets"][provider] = {k: view[k] for k in ("remaining_pct", "status", "error_code",
                                                           "paired", "link_state", "recommendation_eligible")}
        if view["error_code"] in ("auth_blocked", "account_missing"):
            item["auth_state"] = view["error_code"]
        elif view["status"] == "ok" and item["auth_state"] == "unknown":
            item["auth_state"] = "ok"
    return {channel: list(items.values()) for channel, items in channels.items()}


def binding(entry, provider, buckets):
    raw = account_key(entry.get("account"))
    options = [v for k, v in buckets.items() if k.startswith(provider + "::")]
    key = raw
    if raw == "default" and options:
        # Keep a healthy default. If none is available prefer the largest measured reserve.
        eligible = [v for v in options if v["recommendation_eligible"]]
        defaults = [v for v in eligible if v["is_default"] and v["remaining_pct"] > 5]
        if len(defaults) == 1:
            key = defaults[0]["account_key"]
        elif eligible:
            key = max(eligible, key=lambda v: v["remaining_pct"])["account_key"]
        else:
            key = next((v["account_key"] for v in options if v["is_default"]), options[0]["account_key"])
    elif raw.startswith("acc_"):
        matches = [v["account_key"] for v in options if raw in v["legacy_keys"]]
        if len(matches) == 1:
            key = matches[0]
    bucket = f"{provider}::{key}"
    view = buckets.get(bucket, {})
    return dict(account=raw, resolved_account=key, intended_ao_account_key=key, bucket_key=bucket,
                binding_mode="auto" if raw == "default" else "strict",
                account_alias=view.get("alias"), org_name=view.get("org_name"))


def candidates(rows, buckets, provider_for, *, merge=True, pin=None):
    """Use the original index for editing, the resolved key for runtime state."""
    result = {}
    ambiguous = set()
    for i, row in enumerate(rows):
        if merge and not row.get("enabled", True):
            continue
        fields = binding(dict(row, account=pin) if pin else row, provider_for(row), buckets)
        key = f"{row['channel']}|{row['model']}|{fields['resolved_account']}"
        if row.get("enabled", True) and fields["resolved_account"].startswith("acc_"):
            ambiguous.add((row["channel"], row["model"]))
        index = key if merge else i
        previous = result.get(index)
        if previous:
            previous["merged_indices"].append(i)
            if account_key(row.get("account")) == "default":
                continue
        result[index] = dict(row, **fields, candidate_key=key,
                             merged_indices=previous["merged_indices"] if previous else [i])
    for row in result.values():
        if (row["channel"], row["model"]) in ambiguous and (
                row["binding_mode"] == "auto" or row["resolved_account"].startswith("acc_")):
            row["rebind_required"] = True
    return list(result.values())


def has_account_quotas(quotas):
    # A managed default still requires identity checks when the snapshot is absent.
    return any("::" in key or (key in NATIVE and view.get("error_code") == "account_missing")
               for key, view in (quotas or {}).items())


def quota(entry, provider, quotas):
    if entry.get("rebind_required"):
        return dict(routing_effect="blocked", quota_state="unknown", error_code="ACCOUNT_REBIND_REQUIRED",
                    remaining_pct=None, recommendation_eligible=False)
    if entry.get("resolved_account", "default") == "default":
        return quotas.get(provider, {})
    return quotas.get(entry["bucket_key"], dict(routing_effect="blocked", quota_state="blocked",
                                                error_code="account_missing", remaining_pct=None))


def public_binding(entry):
    return {k: entry[k] for k in ("candidate_key", "account", "resolved_account", "account_alias",
                                  "org_name", "bucket_key", "binding_mode", "merged_indices", "intended_ao_account_key") if k in entry}


def state_key(entry):
    return entry.get("candidate_key") or entry["model"]


def lookup(table, entry):
    key = state_key(entry)
    if key in table:
        return table[key]
    if entry.get("resolved_account", "default") == "default":
        return table.get(entry["model"])
    return None


def unavailable(view):
    return (view.get("routing_effect") == "blocked" or
            (view.get("recommendation_eligible") is False and view.get("remaining_pct") is None
             and not view.get("unpaired_default")))


def skip_reason(view, cooldown):
    if view.get("error_code") == "ACCOUNT_REBIND_REQUIRED":
        return "ACCOUNT_REBIND_REQUIRED"
    if cooldown:
        return "cooldown"
    if view.get("routing_effect") == "blocked":
        return "account_missing" if view.get("error_code") in ("account_missing", "unsupported") else "auth_blocked"
    if unavailable(view):
        return "unpaired"
    pct = view.get("remaining_pct")
    if pct is not None and pct <= 5:
        return "exhausted" if pct <= 0 else "low_quota"


def pin(rows, requested, buckets, provider_for):
    """Resolve a unique key or alias in this role. A fixed row may never be rebound."""
    providers = {provider_for(e) for e in rows if e.get("enabled", True)}
    options = {(NATIVE[p], v["account_key"]): v["alias"] for k, v in buckets.items()
               if (p := k.split("::")[0]) in providers}
    for row in rows:
        if row.get("enabled", True) and provider_for(row) in NATIVE and row.get("account"):
            options.setdefault((row["channel"], account_key(row["account"])), None)
    targets = [t for t in options if t[1] == requested] or [
        t for t, alias in options.items() if alias and alias == requested]
    if len(targets) > 1:
        raise ValueError("ACCOUNT_AMBIGUOUS")
    if not targets or requested == "default":
        raise ValueError("ACCOUNT_SPEC_CONFLICT")
    channel, key = targets[0]
    result = []
    for row in rows:
        if (row["channel"] != channel or provider_for(row) not in NATIVE
                or account_key(row.get("account")) not in ("default", key)):
            result.append(dict(row, enabled=False))
        else:
            result.append(row)
    if not any(e.get("enabled", True) for e in result):
        raise ValueError("ACCOUNT_SPEC_CONFLICT")
    return result, key
