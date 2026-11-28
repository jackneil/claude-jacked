"""No test can print or forward a secret-named variable of the environment.

A failed assertion can print the whole process environment, for example the
``env=`` of a mocked ``subprocess.run`` call. So the root ``conftest.py`` and
the session fixture ``_no_secret_env`` (``tests/secret_env.py``, imported by
``tests/conftest.py``) remove each secret variable before the first test. A
test that needs such a variable sets a fake value itself.

The canary runs a probe test in a second pytest process. At its import, the
probe module keeps a copy of the environment (after the root scrub) and sets
a late secret-named variable (before the session fixture). The probe prints
the copy and the whole environment, as a failed assertion can. The canary secret
must not be in that output, the late variable must be gone, and a variable
with a name that only looks close must be there.
"""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from tests.secret_env import holds_credentials, is_secret, looks_secret, scrub_secret_env

ROOT = Path(__file__).resolve().parents[2]
PROBE_FLAG = "JACKED_ENV_CANARY_PROBE"
PROBE_MARK = "ENV-PROBE-RAN"
LATE_NAME = "JACKED_CANARY_LATE_TOKEN"

if os.environ.get(PROBE_FLAG) == "1":
    # The probe process only. The root conftest.py scrubbed before this import;
    # the session fixture of tests/conftest.py must remove the late variable.
    _IMPORT_ENV = sorted(os.environ.items())
    os.environ[LATE_NAME] = "set-during-collection"

# Common secret names, in the styles that the scrub must catch.
SECRET_NAMES = [
    "SERVICE_ACCESS_TOKEN",
    "SERVICE_ACCESS_TOKEN_SECRET",
    "SERVICE_API_KEY",
    "SERVICE_BEARER_TOKEN",
    "SERVICE_CLIENT_SECRET",
    "SERVICE_API_KEY_SECRET",
    "SERVICE_OAUTH2_CLIENT_SECRET",
    "EXAMPLE_API_KEY",
    "TOOL_MESSAGING_TOKEN",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "GITHUB_TOKEN",
    "GH_PAT",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_ACCESS_KEY_ID",
    "AWS_SESSION_TOKEN",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "DB_PASSWORD",
    "MYSQL_PASSWD",
    "PGPASSWORD",
    "OPENAI_APIKEY",
    "npm_config__authToken",
    "npm_config__dbPass",
    "SSH_AUTH_SOCK",
    "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
    # Three more secret words, and names that end with DSN.
    "GPG_PASSPHRASE",
    "SESSION_COOKIE",
    "SITE_COOKIES",
    "HTTP_AUTHORIZATION",
    "DATABASE_DSN",
    "SENTRY_DSN",
    "PGDSN",
    # The short forms and carriers PASS, CREDS, WEBHOOK, JWT and BEARER, as whole segments.
    "DB_PASS",
    "REDIS_PASS",
    "SMTP_PASS",
    "API_PASS",
    "AWS_CREDS",
    "SLACK_WEBHOOK_URL",
    "JWT",
    "SERVICE_JWT",
    "BEARER",
    "API_BEARER",
    # Tools whose secret variable has a plain name: the sshpass password and
    # the 1Password CLI session token.
    "SSHPASS",
    "OP_SESSION_abc",
    "OP_SESSION_my_team",
]
# Names that must stay. None of them holds a secret.
KEPT_NAMES = [
    "PATH",
    "PATHEXT",
    "HOME",
    "USERPROFILE",
    "GIT_AUTHOR_NAME",
    "GIT_ASKPASS",
    "TOKENIZERS_PARALLELISM",
    "JACKED_KEYCHAIN_ARGV_FALLBACK",
    "CLAUDE_CODE_CUSTOM_OAUTH_URL",
    "TOOL_MESSAGING_SOCKET",
    "SERVICE_OAUTH2_CLIENT_ID",
    "JACKED_TESTS_REAL_HOME",
    "PYTEST_XDIST_AUTO_NUM_WORKERS",
    "COOKIECUTTER_CONFIG",
    "DSN_TIMEOUT",
    # PWD is the working folder, and PASS inside a word stays.
    "PWD",
    "OLDPWD",
    "PASSTHROUGH_MODE",
    "COMPASS_HOME",
    PROBE_FLAG,
]

# Values with credentials in a URL (scheme://user:password@host), and values
# without them. Fake values only.
CREDENTIAL_VALUES = [
    "postgres://app:fake-password@db.example.invalid:5432/app",
    "redis://:fake-password@cache.example.invalid:6379/0",
    "https://user:fake@host.example.invalid",
    "amqp://guest:guest@localhost//",
    "first=1 second=mysql://root:fake@127.0.0.1/db",
    # Any userinfo is a credential, also a token as the user name.
    "https://fake-token@git.example.invalid/org/repo.git",
    "ssh://git@host.example.invalid/repo",
    # A generated password with a raw "/", "#" or "?" in the userinfo.
    "postgres://app:ab/cd+ef@db.example.invalid/app",
    "redis://default:p#ss@cache.example.invalid:6379",
    "mysql://root:fa?ke@db.example.invalid/db",
]
PLAIN_VALUES = [
    "https://example.invalid/path?a=b",
    "http://[::1]:8321/",
    "http://127.0.0.1:8321/api",
    "postgres://db.example.invalid/app",
    "user@example.invalid",
    "/usr/local/bin:/usr/bin:/bin",
    "",
]


@pytest.mark.parametrize("name", SECRET_NAMES)
def test_a_secret_name_looks_secret(name):
    assert looks_secret(name)


@pytest.mark.parametrize("name", KEPT_NAMES)
def test_a_name_that_only_looks_close_stays(name):
    assert not looks_secret(name)


@pytest.mark.parametrize("value", CREDENTIAL_VALUES)
def test_a_value_with_a_credential_url_is_secret_whatever_its_name(value):
    assert holds_credentials(value) and is_secret("JACKED_ENDPOINT", value)


@pytest.mark.parametrize("value", PLAIN_VALUES)
def test_a_value_with_no_credential_url_stays(value):
    assert not holds_credentials(value) and not is_secret("JACKED_ENDPOINT", value)


def test_the_session_has_no_variable_that_looks_secret():
    # Only names go into the message, never values.
    assert sorted(name for name, value in os.environ.items() if is_secret(name, value)) == []


def test_the_scrub_removes_by_name_and_keeps_the_rest():
    environ = {
        "EXAMPLE_API_KEY": "fake",
        "GIT_AUTHOR_NAME": "kept",
        "SSH_AUTH_SOCK": "/tmp/agent",
        "JACKED_ENDPOINT": "postgres://app:fake@db.example.invalid/app",
        "JACKED_HOMEPAGE": "https://example.invalid/",
    }

    removed = scrub_secret_env(environ)

    assert removed == ["EXAMPLE_API_KEY", "JACKED_ENDPOINT", "SSH_AUTH_SOCK"]
    assert environ == {"GIT_AUTHOR_NAME": "kept", "JACKED_HOMEPAGE": "https://example.invalid/"}


@pytest.mark.skipif(os.environ.get(PROBE_FLAG) != "1", reason="the canary test runs this probe")
def test_probe_prints_the_whole_environment():
    print(PROBE_MARK, _IMPORT_ENV, sorted(os.environ.items()))
    print("LATE-PRESENT" if LATE_NAME in os.environ else "LATE-ABSENT")


def test_a_test_that_prints_the_environment_prints_no_secret():
    secret = "leakcheck-" + uuid.uuid4().hex
    kept = "kept-" + uuid.uuid4().hex
    # One fake secret for each rule: a secret word, the three more words, a
    # name that ends with DSN, and a credential URL under a plain name.
    fakes = {
        "JACKED_CANARY_API_KEY": secret,
        "JACKED_CANARY_PASSPHRASE": secret + "-passphrase",
        "JACKED_CANARY_COOKIE": secret + "-cookie",
        "JACKED_CANARY_AUTHORIZATION": "Bearer " + secret + "-authorization",
        "JACKED_CANARYDSN": "dsn-" + secret,
        "JACKED_CANARY_ENDPOINT": f"postgres://canary:{secret}-url@db.example.invalid/app",
        # Each short form or carrier, and a token as the user name of a URL.
        "JACKED_CANARY_DB_PASS": secret + "-pass",
        "JACKED_CANARY_CREDS": secret + "-creds",
        "JACKED_CANARY_WEBHOOK": "https://hooks.example.invalid/" + secret,
        "JACKED_CANARY_JWT": "eyJ." + secret,
        "JACKED_CANARY_BEARER": secret + "-bearer",
        "JACKED_CANARY_REPO": f"https://{secret}-token@git.example.invalid/org/repo.git",
        # Only the suffix rule catches APIKEY, and only the plural rule catches COOKIES.
        "JACKED_CANARY_APIKEY": secret + "-apikey",
        "JACKED_CANARY_COOKIES": secret + "-cookies",
    }
    if os.name != "nt":
        # Only the camelCase split catches dbPass (the segments DB and PASS).
        # Windows gives each name in capitals, so it has no camelCase name.
        fakes["JACKED_CANARY_dbPass"] = secret + "-camel"
    plain = {"JACKED_CANARY_AUTHOR": kept, "JACKED_CANARY_HOMEPAGE": f"https://example.invalid/{kept}-url"}
    env = {**os.environ, **fakes, **plain, PROBE_FLAG: "1"}

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-s", "-p", "no:cacheprovider",
         f"{Path(__file__).relative_to(ROOT).as_posix()}::test_probe_prints_the_whole_environment"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=300,
    )
    output = result.stdout + result.stderr

    # Booleans only: a failed compare must not print the output.
    ran, leaked = PROBE_MARK in output, secret in output
    kept_shown = kept in output and f"{kept}-url" in output
    late_gone = "LATE-ABSENT" in output
    assert ran, f"the probe did not run (exit {result.returncode})"
    assert not leaked, "the canary secret reached the output of a test (the root conftest.py scrub)"
    assert late_gone, "a secret-named variable set during collection reached a test (the session fixture)"
    assert kept_shown, "the probe output lost a variable that only looks close to a secret"


def test_the_module_doctests_pass():
    import doctest

    import tests.secret_env as module

    result = doctest.testmod(module)
    assert result.attempted and not result.failed
