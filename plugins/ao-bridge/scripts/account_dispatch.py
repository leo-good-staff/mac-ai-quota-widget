"""Request identity and strict dispatch policy, independent of the AO transport."""
import hashlib
import json
import re

from account_routing import executable, current_member


def digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).digest().hex("-", 4)


def request_key(value):
    if re.fullmatch(r"[\w.-]+", value) and not re.search(r"[a-fA-F0-9]{16}|sk-|sess_|^request-[0-9a-f]{12}$", value):
        return value
    return "request-" + digest(value).replace("-", "")[:12]


def identity_version(member):
    if not member or not current_member(member):
        return None
    return member["ao_identity_version"]


def intent(chosen, role, explicit, task_digest, member):
    return dict(role=role, candidate_key=chosen["candidate_key"], model=chosen["model"],
                binding_mode=chosen["binding_mode"], account_key=chosen["resolved_account"],
                explicit_pinned=explicit, identity_version=identity_version(member),
                mode="chat", effort=chosen.get("effort"), fast=bool(chosen.get("fast")),
                task_digest=task_digest, state="pending_gate", reject_code=None,
                session_id=None, prep_state="none", rotation_recorded=False)


def lock_error(cap, handoff):
    if executable(cap) and cap.get("independent_lock") is True:
        return None
    if handoff is True:
        return "ACCOUNT_HANDOFF_ENABLED_FOR_STRICT_PIN"
    if handoff is not False:
        return "ACCOUNT_HANDOFF_STATE_UNKNOWN"
    if not executable(cap):
        return "STRICT_ACCOUNT_RUNTIME_LOCK_UNSUPPORTED"


def deliver(platform, record, save, request, prompt, target):
    """Transport contract for a verified adapter. No AO lock parameter is assumed."""
    sid = record["session_id"]
    try:
        fresh = False
        if not sid:
            sid, fresh = platform.create_locked_empty(request, target, record["model"], record["effort"])
            if not sid:
                return "ACCOUNT_READBACK_UNAVAILABLE"
            save(state="created", session_id=sid, reject_code=None)

        def check(readback):
            actual, locked, owned, empty = readback
            if not isinstance(actual, str) or not actual or owned is not True or empty is not True:
                return "ACCOUNT_READBACK_UNAVAILABLE"
            if actual != target:
                return "ACCOUNT_EXEC_MISMATCH"
            if locked is not True:
                return "STRICT_ACCOUNT_RUNTIME_LOCK_UNSUPPORTED"

        initial = platform.inspect(sid, request)
        error = check(initial)
        if error:
            if fresh is True and initial[2] is True and initial[3] is True:
                _, _, owned, empty = platform.inspect(sid, request)
                if owned is True and empty is True:
                    platform.kill(sid)
                    save(state="killed", reject_code=error)
            return error
        if record["fast"] and record["prep_state"] != "ready":
            error = check(platform.inspect(sid, request))
            if error:
                return error
            if platform.prepare_fast_and_verify(sid, record["effort"]) is not True:
                return "FAST_NOT_READY"
            save(prep_state="ready")
        error = check(platform.inspect(sid, request))
        if error:
            return error
        save(state="delivery_uncertain")
        result = platform.send(sid, request, prompt)
        if isinstance(result, dict) and (result.get("outcome") == "sent" or result.get("duplicate") is True):
            save(state="delivered")
            return None
        return "DELIVERY_UNCERTAIN"
    except (OSError, ValueError, RuntimeError, TypeError):
        return "DELIVERY_UNCERTAIN" if record["state"] == "delivery_uncertain" else "ACCOUNT_READBACK_UNAVAILABLE"
