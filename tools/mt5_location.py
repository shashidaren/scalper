#!/usr/bin/env python3
"""Which server/terminal are we actually connected to? Read-only, no credentials.

The broker-clock offsets come from another repository's Gold collector, so the
only thing that ties them to *this* terminal is a stated claim. A claim is worth
something only if it can be checked, so the publishers stamp what MT5 reports
and the probe/readers compare it with the claim. Nothing here logs in, reads a
password or touches an account balance — `account_info().server` and
`terminal_info().path` are identity, not secrets, and the login is never stored.
"""
import hashlib

# Attributes we read, in one place so the AST test can pin the surface.
LOCATION_FIELDS = ("server", "path", "company")


def _text(value):
    """Trimmed text; `None` is empty, never the string "None"."""
    if value is None:
        return ""
    try:
        value = str(value).strip()
    except (TypeError, ValueError):
        return ""
    return "" if value.lower() in ("none", "null") else value


def read_location(mt5):
    """`{server, path, company}` as MT5 reports them; empty strings if absent.

    `server` comes from `account_info()` (terminal_info has no server field);
    `path` is the terminal directory, which differs per Wine prefix. Both are
    stable per install and neither is a credential.
    """
    terminal = account = None
    try:
        terminal = mt5.terminal_info()
    except (AttributeError, RuntimeError):
        terminal = None
    try:
        account = mt5.account_info()
    except (AttributeError, RuntimeError):
        account = None
    return {
        "server": _text(getattr(account, "server", "")),
        "path": _text(getattr(terminal, "path", "")),
        "company": _text(getattr(account, "company", "")),
    }


def fingerprint(location):
    """Short, non-secret digest of the identity that a claim can be pinned to."""
    parts = [str((location or {}).get(key) or "").strip()
             for key in ("server", "path")]
    if not any(parts):
        return ""
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:16]


def describe(location):
    """One human line: the server name, or a refusal that says what is missing."""
    location = location or {}
    server = _text(location.get("server"))
    if not server:
        return "no server reported by MT5"
    path = _text(location.get("path"))
    return f"{server} ({path})" if path else server


def compare(claim, reported):
    """`(ok, reason)` — does the snapshot's reported location satisfy the claim?

    `claim` is what the operator stated; `reported` is what the publisher read
    from MT5 in this run. Server names must match exactly (case/space folded);
    a claim that also names the terminal path must match that too. Anything
    unproven is a refusal, never a match by default.
    """
    claim = claim or {}
    reported = reported or {}
    wanted = _text(claim.get("server"))
    found = _text(reported.get("server"))
    if not wanted:
        return False, "the claim does not name a server"
    if not found:
        return False, ("the snapshot carries no server location — restart the publisher "
                       "from the current checkout so it stamps one")
    if wanted.casefold() != found.casefold():
        return False, (f"the claim names '{wanted}' but this terminal reports '{found}'")
    wanted_path = _text(claim.get("path"))
    found_path = _text(reported.get("path"))
    if wanted_path and found_path and wanted_path != found_path:
        return False, (f"the claim was taken on terminal path {wanted_path} but this "
                       f"snapshot comes from {found_path}")
    return True, f"matches the terminal's own report: {found}"
