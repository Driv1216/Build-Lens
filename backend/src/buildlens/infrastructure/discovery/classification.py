"""Name-based, deterministic Stage 2 classification."""

from pathlib import PurePosixPath

from buildlens.domain.eligibility import generated_reason

_EXACT = {
    "dockerfile": "Dockerfile",
    "containerfile": "Dockerfile",
    "makefile": "Makefile",
    "rakefile": "Ruby",
    "gemfile": "Ruby",
}
_SUFFIXES = {
    ".d.ts": "TypeScript",
    ".test.tsx": "TypeScript",
    ".py": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".pyi": "Python",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".mts": "TypeScript",
    ".cts": "TypeScript",
    ".java": "Java",
    ".kt": "Kotlin",
    ".kts": "Kotlin",
    ".go": "Go",
    ".rs": "Rust",
    ".c": "C",
    ".h": "C",
    ".cc": "C++",
    ".cpp": "C++",
    ".cxx": "C++",
    ".hh": "C++",
    ".hpp": "C++",
    ".hxx": "C++",
    ".cs": "C#",
    ".rb": "Ruby",
    ".php": "PHP",
    ".swift": "Swift",
    ".scala": "Scala",
    ".sc": "Scala",
    ".clj": "Clojure",
    ".cljs": "Clojure",
    ".cljc": "Clojure",
    ".dart": "Dart",
    ".ex": "Elixir",
    ".exs": "Elixir",
    ".erl": "Erlang",
    ".groovy": "Groovy",
    ".gradle": "Groovy",
    ".hs": "Haskell",
    ".jl": "Julia",
    ".lua": "Lua",
    ".pl": "Perl",
    ".pm": "Perl",
    ".ps1": "PowerShell",
    ".psm1": "PowerShell",
    ".r": "R",
    ".svelte": "Svelte",
    ".vue": "Vue",
    ".sh": "Shell",
    ".bash": "Shell",
    ".sql": "SQL",
    ".html": "HTML",
    ".htm": "HTML",
    ".css": "CSS",
    ".scss": "SCSS",
    ".sass": "Sass",
    ".less": "Less",
    ".graphql": "GraphQL",
    ".proto": "Protocol Buffers",
    ".tf": "Terraform",
    ".json": "JSON",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".toml": "TOML",
    ".xml": "XML",
    ".md": "Markdown",
    ".rst": "reStructuredText",
}
_BINARY = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".pdf",
    ".zip",
    ".gz",
    ".tar",
    ".mp3",
    ".mp4",
    ".woff",
    ".woff2",
    ".ttf",
    ".ico",
    ".sqlite",
    ".db",
    ".exe",
    ".so",
    ".dylib",
    ".class",
}
_MANIFESTS = {
    "package.json",
    "package-lock.json",
    "pyproject.toml",
    "poetry.lock",
    "cargo.toml",
    "cargo.lock",
    "go.mod",
    "go.sum",
    "requirements.txt",
}


def classify(locator: str) -> tuple[str | None, tuple[str, ...], str]:
    path = PurePosixPath(locator)
    name = path.name.lower()
    suffixes = "".join(path.suffixes).lower()
    language = _EXACT.get(name)
    if language is None and name.startswith("dockerfile."):
        language = "Dockerfile"
    if language is None:
        for suffix, candidate in sorted(
            _SUFFIXES.items(), key=lambda item: len(item[0]), reverse=True
        ):
            if suffixes.endswith(suffix):
                language = candidate
                break
    tags: set[str] = set()
    components = {part.lower() for part in path.parts}
    if language and language not in {"JSON", "YAML", "TOML", "XML", "Markdown", "reStructuredText"}:
        tags.add("source")
    if (
        "test" in components
        or "tests" in components
        or "__tests__" in components
        or name.startswith("test_")
        or name.endswith(("_test.py", "_test.go"))
        or ".test." in name
        or ".spec." in name
    ):
        tags.update(("source", "test"))
    if (
        name.startswith("readme")
        or "docs" in components
        or language in {"Markdown", "reStructuredText"}
    ):
        tags.add("documentation")
    if name in _MANIFESTS:
        tags.update(("configuration", "manifest"))
    if generated_reason(locator):
        tags.add("generated")
    if "migration" in components or "migrations" in components:
        tags.add("migration")
    if not tags:
        tags.add("unknown")
    hint = (
        "binary"
        if any(suffixes.endswith(suffix) for suffix in _BINARY)
        else ("text" if language else "unknown")
    )
    return language, tuple(sorted(tags)), hint
