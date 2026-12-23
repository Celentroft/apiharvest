"""Which endpoints of a capture sign in, so that the client can do it again by itself."""

from __future__ import annotations

import re
from collections.abc import Iterable

from apiharvest.ingest.filter import PASSWORD_FIELD
from apiharvest.naming import snake

_SIGN_IN = re.compile(r"log-?[io]n|sign-?[io]n|auth|session|token|connect", re.IGNORECASE)
_NOT_SIGN_IN = re.compile(
    r"regist|sign-?up|sign-?out|log-?out|reset|forgot|recover|confirm|verify|change|update|"
    r"create-?account|invite",
    re.IGNORECASE,
)
# POST /users with an email and a password creates an account, it does not sign in.
_COLLECTION = re.compile(r"/(users|accounts|members|customers|profiles)/?$", re.IGNORECASE)
# new_password, password_confirmation, current_password: a change, not a sign-in.
_CHANGE_FIELD = re.compile(r"new|confirm|old|current|repeat|again", re.IGNORECASE)


# Fields that hold a one-time code whatever the route is called.
# "mfa_token" is not one: it names the pending sign-in.
_CODE_NAME = re.compile(
    r"^(otp|totp|(otp|totp)_?(code|token)|one_time_(code|password)|"
    r"(mfa|2fa|two_factor|verification|authenticator)_?code)$"
)
# "code" alone only counts on a route that names a second step.
_SECOND_STEP = re.compile(
    r"2fa|mfa|otp|two[-_]?factor|second[-_]?factor|challenge|"
    r"(log-?in|sign-?in|auth|session)[^ ]*/verify",
    re.IGNORECASE,
)
# Codes that confirm an address or turn 2FA on are not part of signing in.
_NOT_SECOND_STEP = re.compile(
    r"regist|sign-?up|reset|forgot|recover|verify[-_]?(e-?mail|phone)|enable|disable|setup|"
    r"enroll|change|update|invite",
    re.IGNORECASE,
)


def code_field(path: str, fields: Iterable[str]) -> str | None:
    """The field of a request that takes a one-time code."""
    for name in fields:
        plain = snake(name)
        if _CODE_NAME.match(plain) or (plain == "code" and _SECOND_STEP.search(path)):
            return name
    return None


def second_step_field(method: str, path: str, fields: Iterable[str]) -> str | None:
    """For the request that follows a password with a one-time code: its code field."""
    names = list(fields)
    found = code_field(path, names)
    others = [n for n in names if n != found and PASSWORD_FIELD.search(n)]
    if method != "POST" or others or _NOT_SECOND_STEP.search(path):
        return None
    return found


def sign_in_rank(method: str, path: str, fields: Iterable[str], *, gives_token: bool) -> int:
    """How surely a call signs in: 0 means it does not."""
    names = list(fields)
    code = code_field(path, names)
    passwords = [name for name in names if PASSWORD_FIELD.search(name) and name != code]
    if method != "POST" or len(passwords) != 1 or len(names) < 2:
        return 0
    if _NOT_SIGN_IN.search(path) or _COLLECTION.search(path):
        return 0
    if _CHANGE_FIELD.search(passwords[0]):
        return 0
    named = _SIGN_IN.search(path) is not None
    return 2 * named + gives_token
