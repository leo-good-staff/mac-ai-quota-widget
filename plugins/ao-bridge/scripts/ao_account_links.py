"""Private AO execution directory and one-to-one links to public quota identities."""
from collections import Counter
import hashlib
import os
from pathlib import Path
import re
import secrets

import account_routing as routing


def accounts_path(home=None):
    return Path(os.environ.get("AO_POOL_ACCOUNTS_FILE") or (home or Path.home()) / ".ao/state/ao-accounts.json").expanduser()


def links_path(home=None):
    return Path(os.environ.get("AO_POOL_ACCOUNT_LINKS_FILE") or (home or Path.home()) / ".ao/state/account-links.json").expanduser()


def version(value):
    if isinstance(value, str) and re.fullmatch(r"v1:[0-9a-f]{8}(?:-[0-9a-f]{8}){3}", value):
        return value


def _identifier(value):
    return value if isinstance(value, str) and value.strip() and "@" not in value and "\0" not in value else None


def _email(value):
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    if (normalized.count("@") != 1
            or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in normalized)):
        return None
    local, domain = normalized.split("@")
    return normalized if local and domain else None


def reconcile(previous, rows):
    """A slot survives sign-out. Its identity proof never survives missing evidence."""
    members = {(m["channel"], m["external_ref"]): m for m in previous}
    current = {}
    for row in rows or []:
        channel = "ao-" + str(row.get("provider"))
        ref = _identifier(row.get("id"))
        if channel not in routing.REGISTRY or not ref:
            continue
        slot = channel, ref
        if slot in current:
            current[slot].update(state="unknown", identity_verified=False, ao_identity_version=None)
            continue
        prior = members.get(slot, {})
        org = _identifier(row.get("orgId"))
        subject = _identifier(row.get("subjectId") or row.get("userId") or row.get("accountId"))
        auth = row.get("authentication") or {}
        state = auth.get("state") if isinstance(auth, dict) else None
        blocked = (row.get("signedIn") is False or row.get("loggedIn") is False
                   or state in ("broken", "signed_out", "unauthorized")
                   or row.get("problemKind") in ("other_org", "other_login", "signed_out", "broken", "unauthorized")
                   or row.get("errorCode") == "AGENT_ACCOUNT_SIGNED_OUT")
        active = (not blocked and row.get("state", "active") == "active"
                  and (row.get("signedIn") is True or state == "authorized" or row.get("identity_verified") is True)
                  and row.get("identity_verified", True) is True and row.get("identityVerified", True) is True)
        proof = None
        explicit_subject = any(row.get(key) is not None for key in ("subjectId", "userId", "accountId"))
        if active and explicit_subject and subject and subject != ref and org:
            material = f"ao:v1\0{channel}\0{subject}\0{org}".encode()
            proof = "v1:" + hashlib.sha256(material).digest()[:16].hex("-", 4)
        elif active and not explicit_subject:
            email = _email(row.get("email"))
            if email and (org or channel == "ao-agy"):
                material = f"ao:v1\0{channel}\0email:{email}\0{org or ''}".encode()
                proof = "v1:" + hashlib.sha256(material).digest()[:16].hex("-", 4)
        changed = proof and prior.get("ao_identity_version") not in (None, proof)
        current[slot] = dict(channel=channel, external_ref=ref,
                             ao_account_key=prior.get("ao_account_key") or "aoa_" + secrets.token_hex(6),
                             org_id=org, org_name=routing.label(row.get("orgName")),
                             alias=routing.label(row.get("alias")), ao_identity_version=proof,
                             claim_digest=version(row.get("claim_digest", row.get("claimDigest"))),
                             is_default=row.get("default") is True, identity_verified=bool(proof),
                             state="auth_blocked" if blocked else "active" if proof else "unknown",
                             gen=prior.get("gen", 1) + int(bool(changed)),
                             legacy_key_bindings=prior.get("legacy_key_bindings", []))
    for slot, member in members.items():
        if slot not in current:
            current[slot] = dict(member, state="offline" if rows is None else "account_missing",
                                 identity_verified=False, is_default=False)
    return list(current.values())


def directory(data):
    if not data or data.get("version") != 1 or not isinstance(data.get("members"), list):
        return []
    members = []
    refs = set()
    for row in data["members"]:
        if not isinstance(row, dict) or row.get("channel") not in routing.REGISTRY:
            continue
        key, ref = row.get("ao_account_key"), _identifier(row.get("external_ref"))
        if not ref or not isinstance(key, str) or not re.fullmatch("aoa_[0-9a-f]{12}", key):
            continue
        if not isinstance(row.get("gen"), int):
            continue
        if not isinstance(row.get("legacy_key_bindings"), list):
            row["legacy_key_bindings"] = []
        refs.add(ref)
        members.append(row)
    counts = Counter(m["ao_account_key"] for m in members)
    slots = Counter((m["channel"], m["external_ref"]) for m in members if routing.current_member(m))
    for m in members:
        if slots[m["channel"], m["external_ref"]] > 1:
            m.update(identity_verified=False, state="unknown")
        for field in ("alias", "org_name"):
            value = routing.label(m.get(field))
            m[field] = value if value not in refs else None
    return [m for m in members if counts[m["ao_account_key"]] == 1 and m["ao_account_key"] not in refs]


def quota_version(row):
    digest = version(row.get("claim_digest"))
    if (row.get("identity_verified") is True and digest and _identifier(row.get("org_id"))
            and type(row.get("gen")) is int):
        return dict(claim_digest=digest, org_id=row["org_id"], gen=row["gen"])


def _conflict(member, qv):
    return any(member.get(k) and member[k] != qv[k] for k in ("claim_digest", "org_id"))


def pair(channel, members, quotas, links, unlinked, command=None):
    """Reserve both endpoints even for stale links. Never silently replace their proofs."""
    if command and command.channel == channel and command.action == "unlink":
        for link in links.copy():
            if (link.get("channel") == channel and link["ao_account_key"] == command.ao_account
                    and (not command.quota_account or link["quota_account_key"] == command.quota_account)):
                links.remove(link)
                unlinked.add(command.ao_account)
    existing = [x for x in links if x.get("channel") == channel]
    e_count = Counter(x["ao_account_key"] for x in existing)
    q_count = Counter(x["quota_account_key"] for x in existing)
    e_claims = Counter(m.get("claim_digest") for m in members.values() if routing.current_member(m))
    q_claims = Counter(v["claim_digest"] for v in quotas.values() if v)
    by_claim = {v["claim_digest"]: key for key, v in quotas.items() if v}
    by_key = {x["ao_account_key"]: x for x in existing}
    if command and command.channel == channel and command.action == "link":
        e, q = command.ao_account, command.quota_account
        if e_count[e] or q_count[q]:
            raise ValueError("LINK_CONFLICT")
        member = members.get(e, {})
        qv = quotas.get(q)
        if not routing.current_member(member) or not qv or _conflict(member, qv):
            raise ValueError("LINK_IDENTITY_CONFLICT")
        link = dict(channel=channel, ao_account_key=e, quota_account_key=q, basis="user_confirmed_link",
                    ao_identity_version=member["ao_identity_version"], quota_identity_version=qv)
        links.append(link)
        unlinked.discard(e)
        by_key[e] = link
        e_count[e] = q_count[q] = 1

    paired = {}
    for e, member in members.items():
        if not routing.current_member(member):
            continue
        digest = version(member.get("claim_digest"))
        unique = digest and e_claims[digest] == q_claims[digest] == 1
        link = by_key.get(e)
        if not link:
            if not unique or e in unlinked:
                continue
            q = by_claim[digest]
            if q_count[q] or _conflict(member, quotas[q]):
                continue
            link = dict(channel=channel, ao_account_key=e, quota_account_key=q, basis="canonical_id_match",
                        ao_identity_version=member["ao_identity_version"], quota_identity_version=quotas[q])
            links.append(link)
            e_count[e] = q_count[q] = 1
        q = link["quota_account_key"]
        qv = quotas.get(q)
        if (e_count[e] == q_count[q] == 1 and qv and not _conflict(member, qv)
                and link.get("ao_identity_version") == member["ao_identity_version"]
                and link.get("quota_identity_version") == qv
                and (link.get("basis") == "user_confirmed_link" or
                     (link.get("basis") == "canonical_id_match" and unique and digest == qv["claim_digest"]))):
            paired[e] = q
    return paired
