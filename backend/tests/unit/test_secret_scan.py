"""Credential recognition: recall per provider, precision on ordinary code, and bounded work.

Every token is assembled at run time from a seeded generator, so no token-shaped literal is
committed and none of them ever belonged to an account.
"""

import base64
import json
import random
import string
import subprocess
import time
from pathlib import Path

import pytest

from buildlens.domain.secret_scan import find_secret, find_secret_in
from buildlens.domain.source import (
    SCREENING_VERSION,
    ContentRejectedError,
    screen_content,
    screen_value,
)

BASE62 = string.ascii_letters + string.digits
HEX = "0123456789abcdef"
RANDOM = random.Random(20261223)


def pick(alphabet: str, size: int) -> str:
    return "".join(RANDOM.choice(alphabet) for _ in range(size))


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def jwt() -> str:
    header = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    return ".".join((header, b64(b'{"sub":"1","name":"n"}'), pick(BASE62, 43)))


def pem(label: str = "", newline: str = "\n") -> str:
    body = base64.b64encode(b"0\x82" + RANDOM.randbytes(200)).decode()
    lines = [body[index : index + 64] for index in range(0, len(body), 64)]
    name = f"{label}PRIVATE KEY-----"
    return newline.join(("-----BEGIN " + name, *lines, "-----END " + name))


PROVIDERS = {
    "github classic": "gh" + "p_" + pick(BASE62, 36),
    "github oauth": "gh" + "o_" + pick(BASE62, 36),
    "github app": "gh" + "s_" + pick(BASE62, 36),
    "github fine-grained": "github" + "_pat_" + pick(BASE62, 22) + "_" + pick(BASE62, 59),
    "aws key id": "AK" + "IA" + pick("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567", 16),
    "aws session id": "AS" + "IA" + pick("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567", 16),
    "anthropic": "sk-" + "ant-api03-" + pick(BASE62 + "-_", 93) + "AA",
    "openai legacy": "sk-" + pick(BASE62, 20) + "T3Blbk" + "FJ" + pick(BASE62, 20),
    "openai project": "sk-" + "proj-" + pick(BASE62 + "-_", 120) + "A",
    "slack bot": "xo" + "xb-" + pick("0123456789", 12) + "-" + pick(BASE62, 24),
    "slack user": "xo" + "xp-" + pick("0123456789", 12) + "-" + pick(HEX, 32),
    "slack webhook": "https://hooks.slack.com/" + f"services/T{pick(HEX, 8).upper()}/"
    f"B{pick(HEX, 8).upper()}/{pick(BASE62, 24)}",
    "google api": "AI" + "za" + pick(BASE62, 35),
    "google oauth": "GOC" + "SPX-" + pick(BASE62, 28),
    "stripe live": "sk_" + "live_" + pick(BASE62, 24),
    "stripe test": "sk_" + "test_" + pick(BASE62, 24),
    "stripe restricted": "rk_" + "live_" + pick(BASE62, 24),
    "gitlab": "gl" + "pat-" + pick(BASE62, 20),
    "npm": "np" + "m_" + pick(BASE62, 36),
    "pypi": "pypi" + "-AgE" + pick(BASE62, 100),
    "sendgrid": "S" + "G." + pick(BASE62, 22) + "." + pick(BASE62, 43),
    "twilio": "S" + "K" + pick(HEX, 32),
    "huggingface": "h" + "f_" + pick(BASE62, 34),
    "langsmith": "ls" + "v2_pt_" + pick(HEX, 32) + "_" + pick(HEX, 10),
    "jwt": jwt(),
    "telegram": pick("123456789", 9) + ":A" + "A" + pick(BASE62, 33),
    "pem": pem(),
    "pem rsa": pem("RSA "),
    "pem in service account json": json.dumps({"private_key": pem()}),
    "aws secret in env": "AWS_SECRET_ACCESS_KEY=" + pick(BASE62 + "+/", 40),
    "hex secret key": "SECRET_KEY = '" + pick(HEX, 64) + "'",
    "json api key": '{"apiKey": "' + pick(BASE62, 32) + '"}',
    "yaml token": "auth_token: " + pick(BASE62, 40),
    "typed python": 'client_secret: str = "' + pick(BASE62, 40) + '"',
    "go": 'apiSecret := "' + pick(BASE62, 40) + '"',
    "setenv": 'setenv("DB_PASSWORD", "' + pick(BASE62, 24) + '", 1)',
    "bearer": "Authorization: Bearer " + pick(BASE62, 40),
    "database url": "postgresql://app:" + pick(BASE62, 24) + "@db.internal.corp:5432/x",
}


@pytest.mark.parametrize("name", PROVIDERS)
def test_each_credential_form_is_recognised_in_every_embedding(name: str) -> None:
    value = PROVIDERS[name]
    for text in (
        value,
        f"before\n{value}\nafter",
        json.dumps({"content": f"line\n{value}\nnext"}),
        json.dumps({"outer": json.dumps({"content": f"line\n{value}\n"})}),
    ):
        assert find_secret(text) is not None, name
    assert find_secret_in({"rows": [{"content": value}, 3, None]}) is not None


def test_a_match_is_never_echoed() -> None:
    for value in PROVIDERS.values():
        with pytest.raises(ContentRejectedError) as failure:
            screen_content(value)
        finding = find_secret(value)
        assert finding is not None
        assert str(failure.value) == failure.value.code == finding.code
        shown = repr(finding) + repr(failure.value)
        assert not any(value[i : i + 12] in shown for i in range(max(1, len(value) - 12)))
        assert failure.value.__cause__ is None


def test_a_secret_name_and_its_value_are_kept_together() -> None:
    value = pick(BASE62, 40)
    assert find_secret_in({"content": value}) is None
    with pytest.raises(ContentRejectedError, match="CREDENTIAL_ASSIGNMENT"):
        screen_value({"headers": [{"api_key": value}]})


@pytest.mark.parametrize(
    ("alphabet", "size", "floor"),
    [(BASE62, 24, 0.96), (BASE62, 40, 0.99), (HEX, 32, 0.95), (HEX, 64, 0.99), (BASE62, 20, 0.94)],
)
def test_generic_assignment_recall(alphabet: str, size: int, floor: float) -> None:
    generator = random.Random(7)
    hits = sum(
        find_secret("API_KEY=" + "".join(generator.choices(alphabet, k=size))) is not None
        for _ in range(2000)
    )
    assert hits / 2000 >= floor


@pytest.mark.parametrize(
    "text",
    [
        'password="password"\napi_key="YOUR_API_KEY"\n',
        'token = "00000000-1111-2222-3333-444455556666"',
        'commit = "0914cedd33939cd9ef76e03269e62bcbffa18568"',
        'tokenizer_revision: "233902d25c440f23af6f7d6e94d2946bac0bee0a"',
        'token_digest = "821d1aa69520101d6e0737f78a042ae25b19e5cb9160701909d10434f4aeb0ae"',
        '"integrity": "sha512-Zm9vYmFyYmF6cXV4MTIzNDU2Nzg5MGFiY2RlZmdoaWprbG1ub3A3cXJzdHU5dg=="',
        "token = lexer.next_significant_token2(stream, position1)",
        "private_key = ed25519.Ed25519PrivateKey.generate()",
        'secret = os.environ["BUILDLENS_OPENAI_API_KEY_2"]',
        "api_key: SecretStr | None = None",
        'PASSWORD = "${POSTGRES_PASSWORD_FROM_VAULT_V2}"',
        'key = "stage10.grounded-prompt.v1.sha256.answer2"',
        'monkey = "aB3dE6gH9jK2mN5pQ8sT1vW4yZ7cF0hJ"',
        'access_key = "AKIAIOSFODNN7EXAMPLE"',
        "postgresql+psycopg://postgres:postgres@127.0.0.1:5432/buildlens",
        "postgresql://user:password@db.example.com/app",
        "-----BEGIN PRIVATE KEY-----\nMIIE...\n-----END PRIVATE KEY-----",
        "-----BEGIN CERTIFICATE-----\nMIIDdzCCAl+gAwIBAgIE\n-----END CERTIFICATE-----",
        "data:image/png;base64," + base64.b64encode(random.Random(1).randbytes(4000)).decode(),
        "task-force-sk-learn-pipeline-with-several-words",
        "ghp_" + "x" * 36,
    ],
)
def test_ordinary_text_is_not_a_secret(text: str) -> None:
    assert find_secret(text) is None
    assert find_secret(json.dumps({"content": text})) is None


def test_work_stays_linear_on_hostile_text() -> None:
    size = 200_000
    shapes = [
        "key ", "token=", "-sk-T3BlbkFJ", "-eyJ", ".eyJ", "://a:", "-----BEGIN PRIVATE KEY-----",
        "pypi-AgE", "_-token", "bearer ", '"', "\\", "a", "token \t", "A" * 63 + "=",
        "token: a|", 'token", "' + "a" * 30,
    ]  # fmt: skip
    for shape in shapes:
        text = shape * (size // len(shape))
        started = time.process_time()
        find_secret(text)
        assert time.process_time() - started < 1.5, shape
    text = "-----BEGIN PRIVATE KEY-----" + " " * size
    started = time.process_time()
    assert find_secret(text) is None
    assert time.process_time() - started < 1.5


def test_this_repository_is_not_flagged_beyond_known_fixtures() -> None:
    root = Path(__file__).resolve().parents[3]
    listed = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, capture_output=True, text=True, check=False
    )
    if listed.returncode:
        pytest.skip("the source checkout is not a Git repository")
    flagged = []
    for name in filter(None, listed.stdout.split("\0")):
        path = root / name
        if path.is_symlink() or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        if find_secret(text) is not None:
            flagged.append(name)
    # Three tests commit a synthetic GitHub token; the guest stack commits a throwaway password.
    assert set(flagged) <= {
        "backend/runner/guest/service_stack.go",
        "backend/tests/unit/test_foundation_security.py",
        "backend/tests/unit/test_milestone_g_eval.py",
        "backend/tests/unit/test_processing_processors.py",
    }


def test_the_policy_version_changed_with_the_detector() -> None:
    assert SCREENING_VERSION == "secret-screen.v3"
