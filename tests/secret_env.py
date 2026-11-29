"""Remove each environment variable whose name looks like a secret, for the tests.

A failed assertion can print a whole environment: a mock call with ``env=``,
a dict compare, or the output of a child process. A real secret in that
output goes to the terminal, to the CI log and to each tool that reads them.
So no test environment holds a real secret:

- The root ``conftest.py`` calls :func:`scrub_secret_env` before any test
  module loads.
- The session fixture :func:`_no_secret_env` calls it again before the first
  test. It removes a variable that a plugin or a test module set during
  collection. ``tests/conftest.py`` imports the fixture.

Child processes of the tests get the scrubbed environment.

A variable is a secret (:func:`is_secret`) when its name looks like one, or
when its value holds a URL with credentials:

- The name: one of its segments is a secret word (:data:`SECRET_WORDS`), its
  plural, or ends with one of :data:`SUFFIX_WORDS` (``APIKEY``), or the name
  ends with DSN. The segments come from the underscores and from camelCase
  (``npm_config__authToken``). A tool whose secret variable has a plain name
  is named in :data:`TOOL_SECRET_NAMES` (``SSHPASS``) or
  :data:`TOOL_SECRET_PREFIXES` (``OP_SESSION_<account>``).
- The value: it holds a URL with userinfo, ``scheme://userinfo@host``. That
  is a user and a password (``redis://:password@host``), or a token as the
  user name (``https://token@host``). The userinfo is the text up to the
  first "@", so a generated password with a raw "/", "?" or "#" is found
  too. A value with an "@" later in a URL (``https://host/?to=a@b``) is
  removed too: that only removes a variable that is not a secret. The check
  reads the value only to decide. Nothing prints or logs a value:
  :func:`scrub_secret_env` gives names only.

A test that needs such a variable sets a fake value itself
(``monkeypatch.setenv``). No real value is allowed: no test reads one from the
environment of the developer or of CI.

Limit: a secret that matches no rule stays, for example a token in a variable
with a plain name that no tool rule names, or a name whose only secret word
is PWD (``MYSQL_PWD``): PWD is not a secret word, because it is the
working-folder variable.
"""

from __future__ import annotations

import os
import re
from collections.abc import MutableMapping

import pytest

SECRET_WORDS = frozenset({
    "KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "PAT", "AUTH",
    "PASSPHRASE", "COOKIE", "AUTHORIZATION",
    # Short forms and carriers of a secret. PWD is not here: it is the
    # working-folder variable.
    "PASS", "CREDS", "WEBHOOK", "JWT", "BEARER",
})
# A segment that ends with one of these is a secret word too: APIKEY, AUTHTOKEN,
# PGPASSWORD. PAT, AUTH and PASS are not here: PATH, OAUTH-style URLs, GIT_ASKPASS
# and PASSTHROUGH must stay.
SUFFIX_WORDS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD")
# Tools whose secret variable has a plain name: the password of sshpass, and
# the session token of the 1Password CLI (OP_SESSION_<account>). PASS and
# SESSION are not secret words: GIT_ASKPASS, COMPASS_HOME and a session id
# must stay.
TOOL_SECRET_NAMES = frozenset({"SSHPASS"})
TOOL_SECRET_PREFIXES = ("OP_SESSION_",)
_SEGMENT = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
# scheme://userinfo@: a user, a user and a password, or a token as the user.
# A token as the user is a credential too (https://token@host). The userinfo
# is the text up to the first "@" with no space: a generated password can
# hold a raw "/", "?" or "#".
_CREDENTIAL_URL = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^\s@]+@")


def name_segments(name: str) -> list[str]:
    """The segments of a variable name, in capitals.

    >>> name_segments("npm_config__authToken"), name_segments("SERVICE_OAUTH2_CLIENT_ID")
    (['NPM', 'CONFIG', 'AUTH', 'TOKEN'], ['SERVICE', 'OAUTH', '2', 'CLIENT', 'ID'])
    """
    return [segment.upper() for segment in _SEGMENT.findall(name)]


def looks_secret(name: str) -> bool:
    """Whether the name of an environment variable looks like a secret.

    >>> looks_secret("EXAMPLE_API_KEY"), looks_secret("GH_PAT"), looks_secret("GOOGLE_APPLICATION_CREDENTIALS")
    (True, True, True)
    >>> looks_secret("PATH"), looks_secret("GIT_AUTHOR_NAME"), looks_secret("JACKED_KEYCHAIN_ARGV_FALLBACK")
    (False, False, False)
    >>> looks_secret("SENTRY_DSN"), looks_secret("HTTP_AUTHORIZATION"), looks_secret("DSN_TIMEOUT")
    (True, True, False)
    >>> looks_secret("SSHPASS"), looks_secret("OP_SESSION_team"), looks_secret("GIT_ASKPASS")
    (True, True, False)
    """
    if name.upper().endswith("DSN"):
        return True
    if name.upper() in TOOL_SECRET_NAMES or name.upper().startswith(TOOL_SECRET_PREFIXES):
        return True
    for segment in name_segments(name):
        word = segment[:-1] if segment.endswith("S") and segment[:-1] in SECRET_WORDS else segment
        if word in SECRET_WORDS or word.endswith(SUFFIX_WORDS):
            return True
    return False


def holds_credentials(value: str) -> bool:
    """Whether the value holds a URL with userinfo (``scheme://userinfo@host``).

    >>> holds_credentials("redis://:fake@cache.example.invalid"), holds_credentials("https://fake@git.example.invalid")
    (True, True)
    >>> holds_credentials("postgres://app:a/b#c?d@db.example.invalid/app")
    True
    >>> holds_credentials("http://[::1]:8321/"), holds_credentials("user@example.invalid")
    (False, False)
    """
    return _CREDENTIAL_URL.search(value) is not None


def is_secret(name: str, value: str) -> bool:
    """Whether a variable is a secret: by its name, or by a credential URL in its value."""
    return looks_secret(name) or holds_credentials(value)


def scrub_secret_env(environ: MutableMapping[str, str] | None = None) -> list[str]:
    """Remove each secret variable (:func:`is_secret`). Give the removed names, never a value."""
    environ = os.environ if environ is None else environ
    removed = sorted(name for name, value in environ.items() if is_secret(name, value))
    for name in removed:
        environ.pop(name, None)
    return removed


@pytest.fixture(autouse=True, scope="session")
def _no_secret_env():
    """Remove each secret variable again, before the first test of the session.

    tests/conftest.py imports this fixture, so pytest uses it for each test.
    """
    scrub_secret_env()
