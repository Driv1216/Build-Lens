"""Recognise credentials in text without naming, returning or logging the match.

Two kinds of evidence are accepted: a provider's own token shape, and a random-looking value
assigned to a name that says it is a secret. Every pattern starts at a fixed literal and has
bounded repetition, so the work is linear in the input.

Limits: short or word-like passwords, UUID-shaped keys and secrets split, encoded or encrypted by
the author are not recognised. A clean result means "nothing recognisable", never "no secret".
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass

GITHUB_TOKEN = "RECOGNIZABLE_GITHUB_TOKEN"
PRIVATE_KEY = "PRIVATE_KEY_MATERIAL"
PROVIDER_CREDENTIAL = "PROVIDER_CREDENTIAL"
CREDENTIAL_ASSIGNMENT = "CREDENTIAL_ASSIGNMENT"


@dataclass(frozen=True, slots=True)
class SecretFinding:
    """A stable code and the rule that fired. The matched text is deliberately absent."""

    code: str
    rule: str


# A token may follow an escaped line break when the text is a JSON string inside another string.
_START = r"(?:(?<![A-Za-z0-9_])|(?<=\\[nrt]))"
_END = r"(?![A-Za-z0-9_])"
_WORD = r"[A-Za-z0-9_-]"

# (rule, literals of which one must be present, pattern)
_PROVIDERS: tuple[tuple[str, tuple[str, ...], re.Pattern[str]], ...] = tuple(
    (rule, literals, re.compile(_START + pattern + _END))
    for rule, literals, pattern in (
        (
            "github-token",
            ("ghp_", "gho_", "ghu_", "ghs_", "ghr_"),
            r"gh[opusr]_[A-Za-z0-9]{36,255}",
        ),
        ("github-fine-grained", ("github_pat_",), r"github_pat_[A-Za-z0-9_]{60,255}"),
        ("aws-access-key-id", ("AKIA", "ASIA"), r"(?:AKIA|ASIA)[A-Z2-7]{16}"),
        ("anthropic", ("sk-ant-",), rf"sk-ant-[a-z]{{2,8}}[0-9]{{2}}-{_WORD}{{20,255}}"),
        ("openai", ("T3BlbkFJ",), rf"sk-{_WORD}{{16,180}}"),
        ("openai-project", ("sk-proj-", "sk-svcacct-"), rf"sk-(?:proj|svcacct)-{_WORD}{{40,255}}"),
        ("slack-token", ("xox",), r"xox[abeoprs]-[A-Za-z0-9-]{20,255}"),
        ("slack-app-token", ("xapp-",), r"xapp-[0-9]-[A-Za-z0-9-]{30,255}"),
        (
            "slack-webhook",
            ("hooks.slack.com/services/T",),
            r"hooks\.slack\.com/services/T[A-Z0-9]{6,14}/B[A-Z0-9]{6,14}/[A-Za-z0-9]{18,64}",
        ),
        (
            "discord-webhook",
            ("/api/webhooks/",),
            rf"discord(?:app)?\.com/api/webhooks/[0-9]{{17,20}}/{_WORD}{{60,100}}",
        ),
        ("google-api-key", ("AIza",), rf"AIza{_WORD}{{35}}"),
        ("google-oauth-secret", ("GOCSPX-",), rf"GOCSPX-{_WORD}{{28}}"),
        ("google-access-token", ("ya29.",), rf"ya29\.{_WORD}{{40,2048}}"),
        (
            "stripe",
            ("k_live_", "k_test_"),
            r"[sr]k_(?:live|test)_[A-Za-z0-9]{16,255}",
        ),
        ("stripe-webhook", ("whsec_",), r"whsec_[A-Za-z0-9+/]{32,128}={0,2}"),
        (
            "gitlab",
            ("glpat-", "gldt-", "glrt-", "glptt-", "glcbt-"),
            rf"gl(?:pat|dt|rt|ptt|cbt)-{_WORD}{{20,255}}",
        ),
        ("npm", ("npm_",), r"npm_[A-Za-z0-9]{36}"),
        ("pypi", ("pypi-AgE",), rf"pypi-AgE{_WORD}{{50,1024}}"),
        ("sendgrid", ("SG.",), rf"SG\.{_WORD}{{16,32}}\.{_WORD}{{32,64}}"),
        ("twilio", ("SK",), r"SK[0-9a-f]{32}"),
        ("huggingface", ("hf_",), r"hf_[A-Za-z0-9]{34,64}"),
        ("groq", ("gsk_",), r"gsk_[A-Za-z0-9]{48,64}"),
        ("xai", ("xai-",), r"xai-[A-Za-z0-9]{60,100}"),
        ("langsmith", ("lsv2_",), r"lsv2_(?:pt|sk)_[0-9a-f]{32}_[0-9a-f]{10}"),
        ("digitalocean", ("_v1_",), r"do[opr]_v1_[0-9a-f]{64}"),
        ("shopify", ("shp",), r"shp(?:at|ca|pa|ss)_[0-9a-fA-F]{32}"),
        ("databricks", ("dapi",), r"dapi[0-9a-f]{32}"),
        ("linear", ("lin_api_",), r"lin_api_[A-Za-z0-9]{40}"),
        ("notion", ("ntn_",), r"ntn_[A-Za-z0-9]{40,64}"),
        ("telegram-bot", (":AA",), rf"[0-9]{{8,10}}:AA{_WORD}{{33}}"),
        ("vault", ("hvs.",), rf"hvs\.{_WORD}{{24,255}}"),
        ("docker", ("dckr_",), rf"dckr_(?:pat|oat)_{_WORD}{{24,64}}"),
        ("postman", ("PMAK-",), r"PMAK-[0-9a-f]{24}-[0-9a-f]{34}"),
        ("grafana", ("glsa_",), r"glsa_[A-Za-z0-9]{32}_[0-9a-f]{8}"),
        ("supabase", ("sb_secret_",), rf"sb_secret_{_WORD}{{20,64}}"),
        ("azure-storage-key", ("AccountKey=",), r"AccountKey=[A-Za-z0-9+/]{86}=="),
        ("age-secret-key", ("AGE-SECRET-KEY-1",), r"AGE-SECRET-KEY-1[0-9A-Z]{58}"),
    )
)
_JWT = re.compile(
    r"(?:(?<![A-Za-z0-9_-])|(?<=\\[nrt]))"
    rf"(eyJ{_WORD}{{10,1024}})\.eyJ{_WORD}{{8,8192}}\.{_WORD}{{20,1024}}" + _END
)
_KEY_HEADER = re.compile(r"-----BEGIN (?:[A-Z0-9]{1,12} ){0,3}PRIVATE KEY(?: BLOCK)?-----")
_KEY_BODY_LIMIT = 16_384
_KEY_NOISE = re.compile(r"\\[nrt]|[\s\"'`,\\]")
_BASE64_RUN = re.compile(r"[A-Za-z0-9+/]*")

_SECRET_HINT = re.compile(
    r"secret|token|password|passwd|passphrase|pwd|credential|key|bearer", re.IGNORECASE
)
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,80}")
_IDENTIFIER_TAIL = re.compile(r"[A-Za-z0-9_-]{0,80}\Z")
_QUOTE = r"\\{0,7}[\"'`]"
_VALUE = r"([A-Za-z0-9+/=_.~!@#$%^&*-]{20,512})"
_ASSIGNED = re.compile(
    rf"(?:{_QUOTE})?\]?[ \t]{{0,16}}"
    r"(?::[ \t]{0,4}[A-Za-z][A-Za-z0-9_.\[\]| ]{0,40}=(?!=)|:=|=>|=(?!=)|:)"
    rf"[ \t]{{0,16}}(?:(?:[rbuf]{{1,2}})?{_QUOTE})?{_VALUE}"
)
_ARGUMENT = re.compile(rf"{_QUOTE}[ \t]{{0,8}},[ \t]{{0,8}}{_QUOTE}{_VALUE}{_QUOTE}")
_BEARER = re.compile(rf"[ \t]{{1,4}}{_VALUE}")
_URL_PASSWORD = re.compile(
    r"://[A-Za-z0-9_.%+-]{0,64}:([A-Za-z0-9_.%+~!$&*=-]{12,256})@([A-Za-z0-9.-]{1,253})"
)
_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
_SECRET_WORDS = frozenset(
    {"secret", "secrets", "token", "password", "passwd", "passphrase", "pwd", "credential"}
    | {"credentials", "apikey", "secretkey", "accesskey", "privatekey", "authtoken"}
)
_KEY_QUALIFIERS = frozenset(
    {"api", "access", "private", "secret", "auth", "signing", "encryption", "master", "account"}
)
# A name containing one of these describes a credential rather than holding one.
_DESCRIPTIVE_WORDS = frozenset(
    "hash digest sha sha1 sha256 fingerprint checksum id ids name type url uri path file count "
    "limit policy version revision public ref reference kind label field header param status "
    "state length size budget max min endpoint prefix suffix pattern regex format schema code "
    "message contract placeholder example".split()
)
_PLACEHOLDERS = re.compile(
    r"example|your|placeholder|changeme|change-me|change_me|dummy|sample|fake|redacted|mock|"
    r"insert|replace|xxxx|todo|abcdefgh|12345678|deadbeef|synthetic|not-a-|test",
    re.IGNORECASE,
)
_UUID = re.compile(r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}")
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "db", "postgres", "redis"})


def _varied(value: str) -> bool:
    """Reject a token shape filled with a placeholder such as ``xxxx`` or ``0000``."""
    return len(set(value)) >= 8


def _entropy(value: str) -> float:
    size = len(value)
    return -sum(n / size * math.log2(n / size) for n in Counter(value).values())


def _random(value: str) -> bool:
    """Whether a value looks generated: many symbols, mixed classes and frequent class changes.

    Identifiers, paths, model names and dates change between letters and digits rarely; random
    text does so in roughly half of all positions.
    """
    if _UUID.fullmatch(value) or _PLACEHOLDERS.search(value):
        return False
    # Dotted names join short words; a generated part must be random by itself.
    longest = max(value.split("."), key=len)
    core = "".join(character for character in longest if character.isalnum())
    size = len(core)
    digits = sum(character.isdigit() for character in core)
    if size < 20 or not digits or digits == size:
        return False
    if all(character in "0123456789abcdef" for character in core.lower()):
        return size >= 32 and _entropy(core.lower()) >= 3.0
    classes = [0 if c.isdigit() else 1 if c.isupper() else 2 for c in core]
    changes = sum(a != b for a, b in zip(classes, classes[1:], strict=False))
    return changes / (size - 1) >= (0.28 if digits > 1 else 0.42) and _entropy(core) >= 3.5


def _names_secret(identifier: str) -> bool:
    words = [word.lower() for word in _WORDS.findall(identifier)]
    if any(word in _DESCRIPTIVE_WORDS for word in words):
        return False
    return any(word in _SECRET_WORDS for word in words) or any(
        left in _KEY_QUALIFIERS and right in {"key", "keys"}
        for left, right in zip(words, words[1:], strict=False)
    )


def _private_key(text: str) -> bool:
    for header in _KEY_HEADER.finditer(text):
        window = text[header.end() : header.end() + _KEY_BODY_LIMIT].partition("-----")[0]
        lines = [line for line in window.splitlines() if ": " not in line]
        body = _BASE64_RUN.match(_KEY_NOISE.sub("", "\n".join(lines)))
        encoded = body.group(0) if body else ""
        try:
            data = base64.b64decode(encoded[: len(encoded) // 4 * 4])
        except binascii.Error:
            continue
        if "OPENSSH" in header.group(0):
            if data.startswith(b"openssh-key-v1\x00"):
                return True
        elif "PGP" in header.group(0):
            if len(data) >= 64 and _varied(encoded):
                return True
        elif len(data) >= 32 and data[:1] == b"0":
            return True
        elif len(data) >= 256 and "Proc-Type:" in window and _varied(encoded):
            return True
    return False


def _jwt(text: str) -> bool:
    if ".eyJ" not in text:
        return False
    for match in _JWT.finditer(text):
        header = match.group(1)
        try:
            value = json.loads(base64.urlsafe_b64decode(header + "=" * (-len(header) % 4)))
        except (ValueError, RecursionError):
            continue
        if isinstance(value, dict) and "alg" in value:
            return True
    return False


def _provider(text: str) -> str | None:
    for rule, literals, pattern in _PROVIDERS:
        if not any(literal in text for literal in literals):
            continue
        for match in pattern.finditer(text):
            value = match.group(0)
            if rule == "openai" and "T3BlbkFJ" not in value:
                continue
            if rule == "aws-access-key-id" and value.endswith("EXAMPLE"):
                continue
            if _varied(value[4:]):
                return rule
    return "jwt" if _jwt(text) else None


def _assignment(text: str) -> bool:
    done = 0
    for hint in _SECRET_HINT.finditer(text):
        if hint.start() < done:
            continue
        before = _IDENTIFIER_TAIL.search(text[max(0, hint.start() - 80) : hint.start()])
        name = (before.group(0) if before else "") + (
            following.group(0) if (following := _IDENTIFIER.match(text, hint.start())) else ""
        )
        done = following.end() if following else hint.end()
        if name.lower() == "bearer":
            value = _BEARER.match(text, done)
        elif _names_secret(name):
            value = _ASSIGNED.match(text, done) or _ARGUMENT.match(text, done)
        else:
            continue
        if value is None or text[value.end() : value.end() + 1] in {"(", "[", "{"}:
            continue
        done = value.end()
        if _random(value.group(1)):
            return True
    return False


def _url_password(text: str) -> bool:
    return "://" in text and any(
        match.group(2).lower() not in _LOCAL_HOSTS and _random_password(match.group(1))
        for match in _URL_PASSWORD.finditer(text)
    )


def _random_password(value: str) -> bool:
    letters = sum(character.isalpha() for character in value)
    digits = sum(character.isdigit() for character in value)
    if letters < 4 or digits < 2 or _PLACEHOLDERS.search(value) or "$" in value:
        return False
    core = [0 if c.isdigit() else 1 if c.isupper() else 2 for c in value if c.isalnum()]
    changes = sum(a != b for a, b in zip(core, core[1:], strict=False))
    return changes >= 0.28 * (len(core) - 1) and _entropy(value) >= 3.0


def find_secret(text: str) -> SecretFinding | None:
    """Return the first recognised credential evidence in one text, or None."""
    if "PRIVATE KEY" in text and _private_key(text):
        return SecretFinding(PRIVATE_KEY, "private-key")
    rule = _provider(text)
    if rule is not None:
        code = GITHUB_TOKEN if rule.startswith("github") else PROVIDER_CREDENTIAL
        return SecretFinding(code, rule)
    if _assignment(text):
        return SecretFinding(CREDENTIAL_ASSIGNMENT, "random-value-for-secret-name")
    if _url_password(text):
        return SecretFinding(CREDENTIAL_ASSIGNMENT, "url-password")
    return None


def _entries(value: object) -> Iterator[str]:
    pending = [value]
    while pending:
        item = pending.pop()
        if isinstance(item, str):
            yield item
        elif isinstance(item, Mapping):
            for key, nested in item.items():
                if isinstance(nested, str) and _names_secret(str(key)):
                    # Keep the name beside its value: that pairing is the evidence.
                    yield f'{key}="{nested}"'
                else:
                    pending.append(key)
                pending.append(nested)
        elif isinstance(item, Sequence) and not isinstance(item, bytes | bytearray):
            pending.extend(item)


def find_secret_in(value: object) -> SecretFinding | None:
    """Screen every string of a JSON-like value, before escaping can hide its line structure."""
    for text in _entries(value):
        finding = find_secret(text)
        if finding is not None:
            return finding
    return None
