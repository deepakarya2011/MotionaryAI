"""Context-aware credential scanner for generated MotionForge projects.

Scans generated and modified project files for genuine secrets (API keys, bearer
tokens, private keys, hardcoded passwords, service credentials) while avoiding
false positives on ordinary animation variables, CSS keyframes, SVG paths,
placeholders, and illustrative UI/documentation snippets.

Detected secret values are NEVER stored in findings, exceptions, or logs.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import List, Optional, Tuple


@dataclass(frozen=True)
class SecretFinding:
    """Safe, secret-free diagnostic for one detected credential."""

    file: str
    line: int
    rule_id: str
    category: str
    suggestion: str

    def format_error(self, prefix: str = "Generated file") -> str:
        if prefix == "Untrusted modified project":
            base = f"Untrusted modified project contains a credential-like string in {self.file}"
        else:
            base = f"{prefix} {self.file} appears to contain a credential"
        return (
            f"{base} "
            f"[category: {self.category}; rule: {self.rule_id}; line {self.line}]. "
            f"{self.suggestion} Project rejected."
        )


_SUGGESTION_API = (
    "Remove the real credential and use a placeholder like 'YOUR_API_KEY' or read configuration at runtime."
)
_SUGGESTION_AUTH = (
    "Remove the hardcoded token or password and use a safe placeholder like 'YOUR_TOKEN_HERE'."
)
_SUGGESTION_KEY = (
    "Never embed private key material in generated project files."
)

# High-confidence provider/credential signatures (scanned across all text files).
_PROVIDER_RULES: Tuple[Tuple[str, str, re.Pattern[str], str], ...] = (
    (
        "google_api_key",
        "Google / Gemini API Key",
        re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
        _SUGGESTION_API,
    ),
    (
        "openrouter_api_key",
        "OpenRouter API Key",
        re.compile(r"\bsk-or-v1-[0-9A-Za-z_-]{24,}\b"),
        _SUGGESTION_API,
    ),
    (
        "openai_api_key",
        "OpenAI / Anthropic API Key",
        re.compile(
            r"\bsk-(?:proj|svcacct|admin|ant-api\d*)-[A-Za-z0-9_-]{20,}\b"
            r"|\bsk-[A-Za-z0-9]{16,}T3BlbkFJ[A-Za-z0-9]{16,}\b"
            r"|\bsk-[A-Za-z0-9]{32,}\b"
        ),
        _SUGGESTION_API,
    ),
    (
        "github_pat",
        "GitHub Personal Access Token",
        re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{30,}\b"),
        _SUGGESTION_AUTH,
    ),
    (
        "aws_access_key",
        "AWS Access Key ID",
        re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
        _SUGGESTION_API,
    ),
    (
        "slack_token",
        "Slack API Token",
        re.compile(r"\bxox[baprs]-[0-9]{8,}-[0-9A-Za-z-]{10,}\b"),
        _SUGGESTION_AUTH,
    ),
    (
        "stripe_live_key",
        "Stripe Live Secret Key",
        re.compile(r"\b[rs]k_live_[0-9A-Za-z]{24,}\b"),
        _SUGGESTION_API,
    ),
    (
        "private_key_material",
        "Private Key Material",
        re.compile(
            r"-----BEGIN\s+(?:RSA\s+|EC\s+|DSA\s+|OPENSSH\s+|PGP\s+|ENCRYPTED\s+)?PRIVATE\s+KEY-----"
        ),
        _SUGGESTION_KEY,
    ),
)

# Bearer headers & explicit JWTs in code.
_BEARER_ASSIGN_RE = re.compile(
    r"""(?<![\w$-])['"]?(?:authorization|auth[_-]?header|bearer[_-]?token)['"]?\s*[:=]\s*(['"`])Bearer\s+([A-Za-z0-9._~+/=-]{12,})\1""",
    re.I,
)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\.[A-Za-z0-9_-]{12,}\b")

# Contextual secret assignments: qualified credential identifiers ONLY (never bare `key` or `token`).
_CREDENTIAL_ASSIGN_RE = re.compile(
    r"""(?<![\w$-])['"]?(?P<ident>api[_-]?key|api[_-]?secret|client[_-]?secret|secret[_-]?key|"""
    r"""access[_-]?token|auth[_-]?token|refresh[_-]?token|private[_-]?key|"""
    r"""service[_-]?key|gemini[_-]?key|openai[_-]?key|password|passwd|db[_-]?password)['"]?"""
    r"""\s*(?P<op>[:=])\s*(?P<quote>['"`])(?P<val>[^'"`\r\n]{4,})(?P=quote)""",
    re.I,
)
_HTML_DOC_LINE_RE = re.compile(r"<\s*(?:code|pre|samp)\b", re.I)

# Display-text / UI showcase wrappers where an inner code example string may be drawn on canvas/DOM.
_UI_SHOWCASE_CALL_RE = re.compile(
    r"""(?:ctx\.(?:fillText|strokeText)|fillText|strokeText|textContent|innerText|innerHTML|"""
    r"""createTextNode|console\.log|label\s*:|title\s*:|subtitle\s*:|code\s*:|snippet\s*:)""",
    re.I,
)

_PLACEHOLDER_MARKERS = (
    "...",
    "…",
    "***",
    "•••",
    "your_api_key",
    "your-api-key",
    "your_key",
    "your_token",
    "your_secret",
    "your_password",
    "replace_with",
    "replace-with",
    "placeholder",
    "insert_here",
    "enter_your",
    "paste_here",
    "add_your",
    "put_your",
    "example_",
    "_example",
    "sample_",
    "_sample",
    "dummy_",
    "_dummy",
    "fake_",
    "exposed",
    "redacted",
    "changeme",
    "change_me",
)

_NON_SECRET_LITERALS = {
    "undefined",
    "null",
    "true",
    "false",
    "none",
    "auto",
    "default",
    "custom",
    "local",
    "env",
    "process.env",
    "hidden",
    "masked",
}


def is_placeholder_value(value: str) -> bool:
    """Return True when ``value`` is clearly a masked/template placeholder rather than a secret."""
    text = (value or "").strip()
    if not text:
        return True
    lowered = text.lower()
    if lowered in _NON_SECRET_LITERALS:
        return True
    if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
        return True
    # Bracketed template markers like <API_KEY>, ${API_KEY}, {{TOKEN}}, [YOUR_KEY]
    if (
        (text.startswith("<") and text.endswith(">"))
        or (text.startswith("${") and text.endswith("}"))
        or (text.startswith("{{") and text.endswith("}}"))
        or (text.startswith("[") and text.endswith("]"))
    ):
        return True
    # Repeated single filler character (e.g. "xxxxxxxx", "00000000")
    alnum = [c for c in lowered if c.isalnum()]
    if len(alnum) >= 6 and len(set(alnum)) <= 2:
        return True
    # Generic English label with spaces (not a token/key/password like "my secret key")
    if " " in text and len(text.split()) >= 2 and lowered.startswith(("enter ", "paste ", "use ", "get ")):
        return True
    return False


def _is_line_comment(line: str, match_col: int) -> bool:
    """True if ``match_col`` falls after a `//` single-line comment or inside `<!-- ... -->`."""
    prefix = line[:match_col]
    # Count unescaped quotes to avoid treating `https://` or `"//"` in strings as comments.
    in_quote: Optional[str] = None
    escaped = False
    i = 0
    while i < len(prefix):
        ch = prefix[i]
        if escaped:
            escaped = False
            i += 1
            continue
        if ch == "\\" and in_quote in ("'", '"', "`"):
            escaped = True
            i += 1
            continue
        if in_quote:
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            in_quote = ch
        elif ch == "/" and i + 1 < len(prefix) and prefix[i + 1] == "/":
            return True
        i += 1
    return False


def _enclosing_string_quote(line: str, match_col: int) -> Optional[str]:
    """If ``match_col`` sits *inside* an enclosing JS string literal, return that outer quote."""
    prefix = line[:match_col]
    in_quote: Optional[str] = None
    escaped = False
    for ch in prefix:
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_quote is not None:
            escaped = True
            continue
        if in_quote:
            if ch == in_quote:
                in_quote = None
        elif ch in ("'", '"', "`"):
            in_quote = ch
    return in_quote


def _has_real_secret_shape(value: str) -> bool:
    """Minimum signal check so CSS colors, selectors, or short UI strings aren't flagged."""
    text = (value or "").strip()
    if len(text) < 6:
        return False
    # CSS colors / lengths / MIME types / filenames are never API secrets
    if re.fullmatch(r"#[0-9a-fA-F]{3,8}", text) or re.fullmatch(r"\d+(?:\.\d+)?(?:px|rem|em|%|vh|vw|s|ms)", text):
        return False
    if text.startswith(("assets/", "./", "../", "http://", "https://", "data:image/")):
        return False
    return True


def _is_illustrative_display_snippet(line: str, start_col: int, quote: str) -> bool:
    """True when a key assignment sits inside an outer UI text / documentation string."""
    outer_quote = _enclosing_string_quote(line, start_col)
    if outer_quote is not None and outer_quote != quote:
        return True
    # Also allow inside backtick / canvas draw calls showing documentation snippets
    prefix = line[:start_col]
    if outer_quote is not None and _UI_SHOWCASE_CALL_RE.search(prefix):
        return True
    return False


def _match_is_masked_provider_example(contents: str, start: int, end: int) -> bool:
    """True only if provider-token regex match is followed immediately by masking ellipsis."""
    trailing = contents[end:end + 12]
    return trailing.startswith(("...", "…", "***"))


def scan_file_for_secrets(filename: str, contents: str) -> List[SecretFinding]:
    """Scan a single generated/modified file and return any secret findings."""
    if not isinstance(contents, str) or not contents:
        return []
    suffix = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    is_markup_or_style = suffix in {".css", ".scss", ".less", ".svg"}
    findings: List[SecretFinding] = []
    seen: set[Tuple[int, str]] = set()

    def _add(line_no: int, rule_id: str, category: str, suggestion: str) -> None:
        key = (line_no, rule_id)
        if key not in seen:
            seen.add(key)
            findings.append(SecretFinding(
                file=filename,
                line=line_no,
                rule_id=rule_id,
                category=category,
                suggestion=suggestion,
            ))

    # 1. High-confidence provider key / PEM block patterns across all text files.
    for rule_id, category, pattern, suggestion in _PROVIDER_RULES:
        for match in pattern.finditer(contents):
            token = match.group(0)
            if is_placeholder_value(token) or _match_is_masked_provider_example(contents, match.start(), match.end()):
                continue
            line_no = contents.count("\n", 0, match.start()) + 1
            _add(line_no, rule_id, category, suggestion)

    if is_markup_or_style:
        return findings

    # 2. Contextual line scan for Bearer tokens, JWTs, and credential assignments in code/HTML.
    in_block_comment = False
    for line_no, raw_line in enumerate(contents.splitlines(), start=1):
        # Track /* ... */ block comments cleanly for contextual checks.
        stripped = raw_line.strip()
        if not stripped:
            continue

        # Bearer token assignments (`Authorization: "Bearer <real_token>"`)
        for match in _BEARER_ASSIGN_RE.finditer(raw_line):
            token_val = match.group(2)
            if is_placeholder_value(token_val):
                continue
            if _is_line_comment(raw_line, match.start()):
                continue
            if _is_illustrative_display_snippet(raw_line, match.start(), match.group(1)):
                continue
            _add(line_no, "bearer_token", "Bearer Authentication Token", _SUGGESTION_AUTH)

        # Standalone JWT tokens (`eyJ...`)
        for match in _JWT_RE.finditer(raw_line):
            if not is_placeholder_value(match.group(0)):
                _add(line_no, "jwt_token", "Signed JWT Token", _SUGGESTION_AUTH)

        # Contextual credential assignments (`const api_key = "..."`, `password: "..."`)
        for match in _CREDENTIAL_ASSIGN_RE.finditer(raw_line):
            ident = match.group("ident").lower()
            val = match.group("val")
            quote = match.group("quote")
            if is_placeholder_value(val) or not _has_real_secret_shape(val):
                continue
            if _is_line_comment(raw_line, match.start()):
                continue
            if in_block_comment and "/*" not in raw_line[:match.start()]:
                continue
            if suffix in {".html", ".htm"} and _HTML_DOC_LINE_RE.search(raw_line[:match.start()]):
                continue
            if _is_illustrative_display_snippet(raw_line, match.start(), quote):
                continue
            # Ignore object/JSX text properties like `{ apiKey: "none" }` or env lookups if templated
            category = "Hardcoded Password" if "pass" in ident or ident == "pwd" else "Hardcoded API Credential"
            suggestion = _SUGGESTION_AUTH if "pass" in ident or "token" in ident else _SUGGESTION_API
            _add(line_no, f"contextual_{ident}", category, suggestion)

        # Update simple block comment state across lines.
        opens = raw_line.count("/*")
        closes = raw_line.count("*/")
        if opens > closes:
            in_block_comment = True
        elif closes > opens:
            in_block_comment = False

    return findings


def scan_project_files(files: dict[str, str], vendor_names: set[str] | None = None) -> List[SecretFinding]:
    """Scan all non-vendor project files for secrets."""
    skip = vendor_names or set()
    all_findings: List[SecretFinding] = []
    for name, contents in files.items():
        if PurePosixPath(name.replace("\\", "/")).name in skip:
            continue
        all_findings.extend(scan_file_for_secrets(name, contents))
    return all_findings
