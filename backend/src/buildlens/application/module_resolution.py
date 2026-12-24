"""``import-resolution.v2``: the one import resolver for Python and TypeScript/JavaScript.

The catalog, the architecture graph, the flow model and reviews all resolve imports here, so
they cannot disagree about what an import statement refers to. Everything is a pure function of
the inventory and of configuration files read as data. Nothing is executed, installed or read
from disk, and no other module may add its own path rules.

Public interface
----------------
* ``is_module_config(locator)``: the files whose text the resolver wants.
* ``config_text(chunks)``: that text, from the file's stored chunks.
* ``ModuleConfigs.from_texts({locator: text or None})``: parsed configuration. ``None`` means the
  file is inventoried but its text could not be read; that is evidence of a gap, not of absence.
  ``ModuleConfigs((ModuleConfig(locator, "tsconfig" | "package" | "python", facts), ...))``
  accepts facts parsed elsewhere.
* ``ModuleResolver(locators, configs)``

  - ``.python(importer, module=, name=, level=)``: ``name`` is given for ``from module import
    name`` only.
  - ``.typescript(importer, specifier)``: relative, alias, workspace and package specifiers.
  - ``.row(importer, row, python=)``: the same from a persisted ``import_references`` row.
  - ``.roots``: the Python import roots, repository-relative, sorted.

  Each returns an ``ImportResolution``.
* ``ExportResolver(resolver, {locator: ModuleSurface})``

  - ``.symbol(locator, name)`` follows package initialisers, barrels, ``export *`` and renamed or
    default exports to the module that defines the name, and returns a ``SymbolResolution``.
  - ``surface_from_rows(...)`` builds a ``ModuleSurface`` from persisted rows.

Statuses
--------
``resolved``    exactly one repository file; ``tier`` is ``derived``, or ``inferred`` when it
                rests on an assumption named in ``conditions``.
``ambiguous``   several files, or a file and an installed package, fit; ``candidates`` lists them.
``external``    positive evidence that the target is outside the repository: the standard
                library, a Node.js built-in, a URL, or a dependency some manifest declares.
``unresolved``  anything else, always with a ``reason``. It is never evidence of absence.

``may_target(locators)`` answers what a conformance rule needs: could this import, as far as the
resolver knows, refer to one of these files? It is false only when it can be shown.

Known limits: bundler aliases (Vite, webpack, Babel), ``setup.py``, ``sys.path`` edits, import
hooks and ``.pth`` files are not modelled. Such imports are unresolved unless another rule applies.
"""

from __future__ import annotations

import configparser
import hashlib
import json
import posixpath
import re
import tomllib
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import Any, Literal

from buildlens.domain.stdlib_modules import NODE_BUILTINS, PYTHON_STDLIB

IMPORT_RESOLUTION_VERSION = "import-resolution.v2"

ResolutionStatus = Literal["resolved", "ambiguous", "external", "unresolved"]
ResolutionTier = Literal["derived", "inferred", "unknown"]
ConfigKind = Literal["tsconfig", "package", "python"]
# The vocabulary of the persisted ``resolution_status`` columns.
StoredStatus = Literal["resolved", "ambiguous", "external", "not_found", "not_attempted"]

CANDIDATE_LIMIT = 20
MAX_HOPS = 8
MAX_EXTENDS = 5
NPM_SECTIONS = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")

# Reasons persisted as ``not_attempted``: the specifier needs configuration that is missing.
_ALIAS_REASONS = frozenset(
    {"ALIAS_NOT_RESOLVED", "MODULE_CONFIG_UNREADABLE", "NO_SPECIFIER", "ROOT_ABSOLUTE_SPECIFIER"}
)

_PY_MARKERS = frozenset({"pyproject.toml", "setup.py", "setup.cfg"})
_REQUIREMENTS = re.compile(r"(^|/)requirements([-_.][^/]*)?\.txt$|(^|/)requirements/[^/]+\.txt$")
_REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)")
_POETRY_TABLE = re.compile(r"^(dev-)?dependencies$")

# Standard-library names that are packages: only these can contain submodules, so ``platform.users``
# is never the standard library even though ``platform`` is. ``test`` is deliberately absent: it is
# CPython's own test suite, and a repository's ``test`` package is what ``import test`` means.
_STDLIB_PACKAGES = frozenset(
    {
        "asyncio", "collections", "compression", "concurrent", "ctypes", "curses", "dbm",
        "distutils", "email", "encodings", "ensurepip", "html", "http", "idlelib", "importlib",
        "json", "lib2to3", "logging", "multiprocessing", "os", "pathlib", "re", "sqlite3",
        "string", "sysconfig", "tkinter", "tomllib", "unittest", "urllib", "venv", "wsgiref",
        "xml", "xmlrpc", "zipfile", "zoneinfo",
    }
)  # fmt: skip

# ``import-distributions.v1``: import names whose distribution is named differently. Only a declared
# distribution counts, so a wrong row can never make an undeclared package external.
IMPORT_DISTRIBUTIONS: dict[str, tuple[str, ...]] = {
    "attr": ("attrs",),
    "bs4": ("beautifulsoup4",),
    "cv2": ("opencv-python", "opencv-python-headless", "opencv-contrib-python"),
    "Crypto": ("pycryptodome",),
    "dateutil": ("python-dateutil",),
    "docx": ("python-docx",),
    "dotenv": ("python-dotenv",),
    "fitz": ("pymupdf",),
    "git": ("gitpython",),
    "jose": ("python-jose",),
    "jwt": ("pyjwt",),
    "magic": ("python-magic",),
    "multipart": ("python-multipart",),
    "MySQLdb": ("mysqlclient",),
    "OpenSSL": ("pyopenssl",),
    "PIL": ("pillow",),
    "pkg_resources": ("setuptools",),
    "pptx": ("python-pptx",),
    "psycopg2": ("psycopg2-binary",),
    "rest_framework": ("djangorestframework",),
    "serial": ("pyserial",),
    "skimage": ("scikit-image",),
    "sklearn": ("scikit-learn",),
    "slugify": ("python-slugify",),
    "socketio": ("python-socketio",),
    "telegram": ("python-telegram-bot",),
    "yaml": ("pyyaml",),
    "zmq": ("pyzmq",),
}
# Top-level names shared by many distributions: ``google-cloud-storage`` provides ``google.cloud``.
_NAMESPACE_DISTRIBUTIONS = frozenset(
    {"azure", "backports", "google", "jaraco", "opentelemetry", "ruamel", "sphinxcontrib", "zope"}
)

_TS_EXTENSIONS = (".ts", ".tsx", ".d.ts", ".js", ".jsx", ".mts", ".cts", ".mjs", ".cjs")
_JS_TO_TS = {
    ".js": (".ts", ".tsx", ".d.ts"),
    ".jsx": (".tsx",),
    ".mjs": (".mts", ".d.mts"),
    ".cjs": (".cts", ".d.cts"),
}
_URL_LIKE = re.compile(r"^(https?:|data:|npm:|jsr:|//)", re.IGNORECASE)


# --------------------------------------------------------------------------- configuration files


@dataclass(frozen=True, slots=True)
class ModuleConfig:
    """Resolution facts of one configuration file.

    ``tsconfig``: ``extends``, ``baseUrl``, ``paths``, ``rootDir``, ``outDir``, ``references``.
    ``package``: ``name``, ``main``, ``module``, ``types``, ``exports``, ``imports``,
    ``workspaces`` and ``dependencies`` (names only; ``None`` or absent when not recorded).
    ``python``: ``name``, ``dependencies``, ``roots`` (directories relative to the file).
    """

    locator: str
    kind: ConfigKind
    facts: Mapping[str, Any] = field(default_factory=dict)
    readable: bool = True

    @property
    def directory(self) -> str:
        return posixpath.dirname(self.locator)


def _config_kind(locator: str) -> ConfigKind | None:
    name = posixpath.basename(locator)
    if name.startswith(("tsconfig", "jsconfig")) and name.endswith(".json"):
        return "tsconfig"
    if name == "package.json":
        return "package"
    if name in {"pyproject.toml", "setup.cfg"} or _REQUIREMENTS.search(locator):
        return "python"
    return None


def import_distributions(import_name: str) -> frozenset[str]:
    """Normalised distribution names that may provide a top-level import name."""
    return frozenset(
        _pep503(name) for name in (import_name, *IMPORT_DISTRIBUTIONS.get(import_name, ()))
    )


def is_module_config(locator: str) -> bool:
    return _config_kind(locator) is not None


def _pep503(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _strip_jsonc(source: str) -> str:
    """Drop comments and trailing commas; string literals are copied unchanged."""
    out: list[str] = []
    index, size = 0, len(source)
    while index < size:
        char = source[index]
        if char == '"':
            end = index + 1
            while end < size and source[end] != '"':
                end += 2 if source[end] == "\\" else 1
            out.append(source[index : end + 1])
            index = end + 1
        elif source.startswith("//", index):
            newline = source.find("\n", index)
            index = size if newline < 0 else newline
        elif source.startswith("/*", index):
            end = source.find("*/", index + 2)
            index = size if end < 0 else end + 2
        elif char in "}]":
            while out and out[-1].isspace():
                out.pop()
            if out and out[-1] == ",":
                out.pop()
            out.append(char)
            index += 1
        else:
            out.append(char)
            index += 1
    return "".join(out)


def _strings(value: Any, limit: int = 256) -> list[str]:
    return [v for v in value if isinstance(v, str)][:limit] if isinstance(value, list) else []


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _tsconfig_facts(text: str) -> dict[str, Any]:
    document = json.loads(_strip_jsonc(text))
    if not isinstance(document, dict):
        raise ValueError("not an object")
    options = document.get("compilerOptions")
    options = options if isinstance(options, dict) else {}
    paths = options.get("paths")
    extends = document.get("extends")
    references = document.get("references")
    return {
        "extends": extends if isinstance(extends, (str, list)) else None,
        "baseUrl": _text(options.get("baseUrl")),
        "paths": {str(k): _strings(v) for k, v in paths.items()}
        if isinstance(paths, dict)
        else None,
        "rootDir": _text(options.get("rootDir")),
        "outDir": _text(options.get("outDir")),
        "references": [
            item["path"]
            for item in (references if isinstance(references, list) else [])
            if isinstance(item, dict) and isinstance(item.get("path"), str)
        ],
    }


def _package_facts(text: str) -> dict[str, Any]:
    document = json.loads(text)
    if not isinstance(document, dict):
        raise ValueError("not an object")
    facts = {
        key: document[key]
        for key in ("name", "main", "module", "types", "exports", "imports", "workspaces")
        if key in document
    }
    facts["dependencies"] = sorted(
        {
            str(name)
            for section in NPM_SECTIONS
            if isinstance(document.get(section), dict)
            for name in document[section]
        }
    )
    return facts


def _requirement_names(values: Iterable[str]) -> list[str]:
    return [m.group(1) for v in values if (m := _REQUIREMENT_NAME.match(v)) is not None]


def _table(value: Any, *keys: str) -> dict[str, Any]:
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, dict) else {}


def _pyproject_facts(text: str) -> dict[str, Any]:
    document = tomllib.loads(text)
    project, poetry = _table(document, "project"), _table(document, "tool", "poetry")
    values = _strings(project.get("dependencies"))
    for group in _table(project, "optional-dependencies").values():
        values += _strings(group)
    for group in _table(document, "dependency-groups").values():
        values += _strings(group)
    names = _requirement_names(values)
    for source in (poetry, *_table(poetry, "group").values()):
        for key, table in (source if isinstance(source, dict) else {}).items():
            if _POETRY_TABLE.match(key) and isinstance(table, dict):
                names += [name for name in table if name != "python"]
    setuptools = _table(document, "tool", "setuptools")
    roots = _strings(_table(setuptools, "packages", "find").get("where"))
    default_root = _table(setuptools, "package-dir").get("")
    if isinstance(default_root, str):
        roots.append(default_root)
    roots += _strings(_table(document, "tool", "pytest", "ini_options").get("pythonpath"))
    for package in poetry.get("packages") or []:
        if isinstance(package, dict) and isinstance(package.get("from"), str):
            roots.append(package["from"])
    wheel = _table(document, "tool", "hatch", "build", "targets", "wheel")
    roots += [posixpath.dirname(value) for value in _strings(wheel.get("packages"))]
    return {
        "name": _text(project.get("name")) or _text(poetry.get("name")),
        "dependencies": sorted(set(names)),
        "roots": sorted(set(roots)),
    }


def _setup_cfg_facts(text: str) -> dict[str, Any]:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    parser.read_string(text)

    def lines(section: str, option: str) -> list[str]:
        return parser.get(section, option, fallback="").splitlines()

    values = lines("options", "install_requires")
    if parser.has_section("options.extras_require"):
        for option in parser.options("options.extras_require"):
            values += lines("options.extras_require", option)
    roots = [
        directory.strip()
        for line in lines("options", "package_dir")
        for package, equals, directory in [line.partition("=")]
        if equals and not package.strip()
    ]
    return {
        "name": parser.get("metadata", "name", fallback=None),
        "dependencies": sorted(set(_requirement_names(values))),
        "roots": sorted(set(roots)),
    }


def _requirements_facts(text: str) -> dict[str, Any]:
    lines = [line for line in text.splitlines() if not line.lstrip().startswith(("#", "-"))]
    return {"name": None, "dependencies": sorted(set(_requirement_names(lines))), "roots": []}


def parse_module_config(locator: str, text: str | None) -> ModuleConfig | None:
    """One file's facts; ``None`` when the resolver does not use the file at all."""
    kind = _config_kind(locator)
    if kind is None:
        return None
    if text is None:
        return ModuleConfig(locator, kind, {}, False)
    name = posixpath.basename(locator)
    try:
        if kind == "tsconfig":
            facts = _tsconfig_facts(text)
        elif kind == "package":
            facts = _package_facts(text)
        elif name == "pyproject.toml":
            facts = _pyproject_facts(text)
        elif name == "setup.cfg":
            facts = _setup_cfg_facts(text)
        else:
            facts = _requirements_facts(text)
    except (ValueError, configparser.Error, RecursionError):
        return ModuleConfig(locator, kind, {}, False)
    return ModuleConfig(locator, kind, facts)


def config_text(chunks: Iterable[Mapping[str, Any]]) -> str | None:
    """The parseable text of one configuration file from its stored chunks.

    JSON members are stored without the punctuation between them, so the text is equivalent to
    the file rather than identical. No chunks, or a chunk that fails its hash, gives ``None``.
    """
    rows = sorted(chunks, key=lambda row: int(row["start_offset"]))
    if not rows:
        return None
    parts: list[str] = []
    end: int | None = None
    members = str(rows[0]["unit_anchor"]).startswith("json:[")
    for row in rows:
        content = str(row["content"])
        if hashlib.sha256(content.encode()).hexdigest() != row["content_hash"]:
            return None
        if end is not None and int(row["start_offset"]) != end:
            parts.append(",\n" if members and int(row["part_index"]) == 0 else "\n")
        parts.append(content)
        end = int(row["end_offset"])
    text = "".join(parts)
    return "{" + text + "}" if members else text


@dataclass(frozen=True, slots=True)
class ModuleConfigs:
    items: tuple[ModuleConfig, ...] = ()

    @classmethod
    def from_texts(cls, texts: Mapping[str, str | None]) -> ModuleConfigs:
        parsed = (parse_module_config(locator, texts[locator]) for locator in sorted(texts))
        return cls(tuple(item for item in parsed if item is not None))

    def of(self, kind: ConfigKind) -> dict[str, ModuleConfig]:
        return {item.locator: item for item in self.items if item.kind == kind}


# --------------------------------------------------------------------------- results


@dataclass(frozen=True, slots=True)
class ImportResolution:
    status: ResolutionStatus
    reason: str
    locator: str | None = None
    # Python only: ``from package import name`` named a module, so ``name`` is bound to it.
    submodule: bool = False
    tier: ResolutionTier = "unknown"
    conditions: tuple[str, ...] = ()
    # Repository files the import might mean. Exhaustive only when ``candidates_complete``. A
    # ``resolved`` import keeps the files that were passed over for the chosen one.
    candidates: tuple[str, ...] = ()
    candidates_complete: bool = False
    # Imported package for ``external`` and ``PACKAGE_NOT_DECLARED``.
    package: str | None = None
    # Configuration files the result depends on.
    basis: tuple[str, ...] = ()

    @property
    def stored_status(self) -> StoredStatus:
        if self.status == "unresolved":
            return "not_attempted" if self.reason in _ALIAS_REASONS else "not_found"
        return self.status

    def may_target(self, locators: Iterable[str]) -> bool:
        if self.status == "external":
            return False
        if self.status == "resolved":
            return not {self.locator, *self.candidates}.isdisjoint(locators)
        if self.candidates_complete:
            return not set(self.candidates).isdisjoint(locators)
        return True


def _resolved(
    locator: str,
    reason: str,
    *conditions: str,
    inferred: bool = False,
    submodule: bool = False,
    basis: Sequence[str] = (),
) -> ImportResolution:
    return ImportResolution(
        "resolved",
        reason,
        locator,
        submodule,
        "inferred" if inferred else "derived",
        tuple(sorted(set(conditions))),
        basis=tuple(basis),
    )


def _external(
    reason: str, package: str, *conditions: str, basis: Sequence[str] = ()
) -> ImportResolution:
    return ImportResolution(
        "external",
        reason,
        tier="derived",
        conditions=conditions,
        package=package,
        basis=tuple(basis),
    )


def _open(
    status: Literal["ambiguous", "unresolved"],
    reason: str,
    candidates: Iterable[str] = (),
    *,
    complete: bool = False,
    package: str | None = None,
    basis: Sequence[str] = (),
) -> ImportResolution:
    values = sorted(set(candidates))
    return ImportResolution(
        status,
        reason,
        conditions=(reason,),
        candidates=tuple(values[:CANDIDATE_LIMIT]),
        candidates_complete=complete and len(values) <= CANDIDATE_LIMIT,
        package=package,
        basis=tuple(basis),
    )


# --------------------------------------------------------------------------- Python


@dataclass(frozen=True, slots=True)
class _Hit:
    base: str
    locator: str
    submodule: bool


class _Python:
    def __init__(self, locators: frozenset[str], configs: ModuleConfigs) -> None:
        self.locators = locators
        self.projects = {""}
        for locator in locators:
            directory, name = posixpath.split(locator)
            if name in _PY_MARKERS:
                self.projects.add(directory)
        roots = set(self.projects)
        roots |= {posixpath.join(project, "src") for project in self.projects}
        self.declared: dict[str, list[str]] = defaultdict(list)
        own: set[str] = set()
        for item in configs.of("python").values():
            for value in item.facts.get("roots") or ():
                path = posixpath.normpath(posixpath.join(item.directory, value))
                if path != ".." and not path.startswith(("../", "/")):
                    roots.add("" if path == "." else path)
            for name in item.facts.get("dependencies") or ():
                self.declared[_pep503(name)].append(item.locator)
            if item.facts.get("name"):
                own.add(_pep503(str(item.facts["name"])))
        for name in own:  # a project's own name is not evidence of an installed package
            self.declared.pop(name, None)
        self.declared = dict(self.declared)
        self.roots = sorted(roots)
        self._modules: dict[str, list[str]] = defaultdict(list)
        self._directories: dict[str, set[str]] = defaultdict(set)
        for locator in locators:
            if not locator.endswith((".py", ".pyi")):
                continue
            directory, name = posixpath.split(locator)
            stem = name.rsplit(".", 1)[0]
            self._modules[posixpath.basename(directory) if stem == "__init__" else stem].append(
                locator
            )
            while directory and directory not in self._directories[posixpath.basename(directory)]:
                self._directories[posixpath.basename(directory)].add(directory)
                directory = posixpath.dirname(directory)

    def file(self, base: str, dotted: str) -> str | None:
        """The file Python loads for ``dotted`` below ``base``; a package wins over a module."""
        path = posixpath.join(base, *dotted.split(".")) if dotted else base
        for candidate in (
            posixpath.join(path, "__init__.py"),
            f"{path}.py",
            f"{path}.pyi",
            posixpath.join(path, "__init__.pyi"),
        ):
            if candidate in self.locators:
                return candidate
        return None

    def _hit(self, base: str, module: str, name: str) -> _Hit | None:
        if name:
            found = self.file(base, f"{module}.{name}")
            if found:
                return _Hit(base, found, True)
        found = self.file(base, module)
        return _Hit(base, found, False) if found else None

    def _hits(self, bases: Iterable[str], module: str, name: str, excluded: str = "") -> list[_Hit]:
        values: dict[str, _Hit] = {}
        for base in bases:
            hit = self._hit(base, module, name)
            if hit is not None and hit.locator != excluded:
                values.setdefault(hit.locator, hit)
        found = list(values.values())
        # A submodule beats a package of the same name that lacks it.
        return [hit for hit in found if hit.submodule] or found

    def _project(self, path: str) -> str:
        while path not in self.projects:
            path = posixpath.dirname(path)
        return path

    def _regular(self, base: str, head: str) -> bool:
        return self.file(base, head) is not None

    def _declaration(self, dotted: str) -> list[str]:
        parts = dotted.split(".")
        names = [_pep503(".".join(parts[:size])) for size in range(1, len(parts) + 1)]
        names += [_pep503(value) for value in IMPORT_DISTRIBUTIONS.get(parts[0], ())]
        for name in names:
            if name in self.declared:
                return self.declared[name]
        if parts[0] in _NAMESPACE_DISTRIBUTIONS:
            for name, sources in sorted(self.declared.items()):
                if name.startswith(parts[0] + "-"):
                    return sources
        return []

    def relative(self, importer: str, module: str, name: str, level: int) -> ImportResolution:
        base = posixpath.dirname(importer)
        for _ in range(level - 1):
            if not base:
                return _open("unresolved", "OUTSIDE_REPOSITORY")
            base = posixpath.dirname(base)
        hit = self._hit(base, module, name) if module else None
        if hit is None and not module:
            nested = self.file(base, name) if name else None
            initialiser = self.file(base, "")
            hit = (
                _Hit(base, nested, True)
                if nested
                else _Hit(base, initialiser, False)
                if initialiser and posixpath.dirname(initialiser) == base
                else None
            )
        if hit is None:
            return _open("unresolved", "MODULE_NOT_FOUND")
        return _resolved(hit.locator, "RELATIVE_IMPORT", submodule=hit.submodule)

    def absolute(self, importer: str, module: str, name: str) -> ImportResolution:
        head = module.split(".")[0]
        dotted = f"{module}.{name}" if name else module
        hits = self._hits(self.roots, module, name)
        standard = head in PYTHON_STDLIB and head != "test"
        declaration = self._declaration(module)
        if hits:
            return self._at_roots(importer, module, head, hits, standard, declaration)
        if standard:
            return _external("STANDARD_LIBRARY", head)
        if head in PYTHON_STDLIB and not self._modules.get(head):
            return _external("STANDARD_LIBRARY", head)
        local = self._local(importer, module, name, head, declaration)
        if local is not None:
            return local
        if declaration:
            return _external("DECLARED_DEPENDENCY", head, basis=declaration)
        if any(self._regular(root, head) for root in self.roots):
            return _open("unresolved", "MODULE_NOT_FOUND")
        return self._elsewhere(importer, dotted, module, head)

    def _at_roots(
        self,
        importer: str,
        module: str,
        head: str,
        hits: list[_Hit],
        standard: bool,
        declaration: list[str],
    ) -> ImportResolution:
        files = [hit.locator for hit in hits]
        regular = any(self._regular(hit.base, head) for hit in hits)
        deep = "." in module or any(hit.submodule for hit in hits)
        if standard and not (deep and head not in _STDLIB_PACKAGES):
            if not regular:  # a directory without __init__ never hides an installed package
                return _external("STANDARD_LIBRARY", head)
            return _open("ambiguous", "STANDARD_LIBRARY_SHADOWED", files, complete=True)
        project = self._project(posixpath.dirname(importer))
        if declaration:
            if not regular:
                return _external("DECLARED_DEPENDENCY", head, basis=declaration)
            if all(self._project(hit.base) == project for hit in hits):
                return _open(
                    "ambiguous",
                    "DECLARED_PACKAGE_SHADOWED",
                    files,
                    complete=True,
                    basis=declaration,
                )
        if len(hits) == 1:
            return _resolved(files[0], "PYTHON_ROOT", submodule=hits[0].submodule)
        near = [hit for hit in hits if self._project(hit.base) == project]
        if len(near) == 1:
            chosen = _resolved(
                near[0].locator,
                "PYTHON_ROOT",
                "NEAREST_PROJECT_ROOT",
                inferred=True,
                submodule=near[0].submodule,
            )
            others = sorted(set(files) - {near[0].locator})
            return replace(chosen, candidates=tuple(others[:CANDIDATE_LIMIT]))
        return _open("ambiguous", "SEVERAL_PYTHON_ROOTS", files, complete=True)

    def _local(
        self, importer: str, module: str, name: str, head: str, declaration: list[str]
    ) -> ImportResolution | None:
        """Directories that are on ``sys.path`` only because of how the program is started."""
        own = posixpath.dirname(importer)
        bases, cursor = [own], own
        while cursor:
            cursor = posixpath.dirname(cursor)
            bases.append(cursor)
        hits = self._hits(
            (base for base in bases if base not in self.roots), module, name, importer
        )
        if not hits:
            return None
        files = [hit.locator for hit in hits]
        beside = hits[0].base == own
        package = posixpath.join(own, "__init__.py") in self.locators
        if declaration:
            # Inside a package an absolute import does not see siblings; a script's does.
            if not beside or package or not self._regular(own, head):
                return None
            return _open(
                "ambiguous", "DECLARED_PACKAGE_SHADOWED", files, complete=True, basis=declaration
            )
        if len(hits) > 1:
            return _open("ambiguous", "SEVERAL_LOCAL_DIRECTORIES", files, complete=True)
        if beside and package and not self.declared:
            return _open("ambiguous", "SIBLING_OR_INSTALLED_PACKAGE", files, complete=True)
        condition = "SCRIPT_DIRECTORY_IMPORT" if beside else "ANCESTOR_DIRECTORY_IMPORT"
        return _resolved(files[0], condition, condition, inferred=True, submodule=hits[0].submodule)

    def _elsewhere(self, importer: str, dotted: str, module: str, head: str) -> ImportResolution:
        """No root, manifest or neighbour explains the name: list every file it could mean.

        Any ``sys.path`` entry inside the repository contains the first name as a module or a
        directory, so files below directories of that name are the complete candidate set.
        """
        candidates = {locator for locator in self._modules.get(head, ()) if locator != importer}
        for directory in self._directories.get(head, ()):
            base = posixpath.dirname(directory)
            for value in (dotted, module):
                found = self.file(base, value)
                if found and found != importer:
                    candidates.add(found)
        if candidates or self._directories.get(head):
            return _open("unresolved", "OUTSIDE_PYTHON_ROOTS", candidates, complete=True)
        return _open("unresolved", "PACKAGE_NOT_DECLARED", complete=True, package=head)


# --------------------------------------------------------------------------- TypeScript


def _package_name(specifier: str) -> str:
    parts = specifier.split("/")
    return "/".join(parts[:2]) if specifier.startswith("@") else parts[0]


def _pattern(specifier: str, patterns: Mapping[str, Any]) -> tuple[Any, str] | None:
    """The value and ``*`` text of the exact or longest-prefix pattern (TypeScript, Node)."""
    if specifier in patterns:
        return patterns[specifier], ""
    best: tuple[int, Any, str] | None = None
    for pattern, value in patterns.items():
        prefix, star, suffix = pattern.partition("*")
        if (
            star
            and len(specifier) >= len(prefix) + len(suffix)
            and specifier.startswith(prefix)
            and specifier.endswith(suffix)
            and (best is None or len(prefix) > best[0])
        ):
            best = (len(prefix), value, specifier[len(prefix) : len(specifier) - len(suffix)])
    return (best[1], best[2]) if best else None


def _conditional(entry: Any, depth: int = 0) -> list[str]:
    """Targets of an ``exports``/``imports`` entry: import > default > types > require."""
    if isinstance(entry, str):
        return [entry]
    values: list[str] = []
    if depth < 6 and isinstance(entry, dict):
        for condition in ("source", "import", "default", "types", "require", "node", "browser"):
            values += _conditional(entry.get(condition), depth + 1)
    elif depth < 6 and isinstance(entry, list):
        for item in entry:
            values += _conditional(item, depth + 1)
    return values


def _entry_targets(facts: Mapping[str, Any], subpath: str) -> list[str]:
    """Paths, relative to the package, that ``package`` or ``package/subpath`` may load."""
    exports = facts.get("exports")
    key = "./" + subpath if subpath else "."
    values: list[str] = []
    if isinstance(exports, dict) and any(str(name).startswith(".") for name in exports):
        found = _pattern(key, exports)
        if found:
            values += [target.replace("*", found[1]) for target in _conditional(found[0])]
    elif exports is not None and not subpath:
        values += _conditional(exports)
    if not subpath:
        values += [facts[k] for k in ("types", "module", "main") if isinstance(facts.get(k), str)]
    return values


class _TypeScript:
    def __init__(self, locators: frozenset[str], configs: ModuleConfigs) -> None:
        self.locators = locators
        self.tsconfigs = configs.of("tsconfig")
        self.manifests = {item.directory: item for item in configs.of("package").values()}
        self.workspaces: dict[str, ModuleConfig] = {}
        for item in configs.of("package").values():
            name = item.facts.get("name")
            if isinstance(name, str) and name:
                self.workspaces.setdefault(name, item)
        self._configs_by_directory: dict[str, list[ModuleConfig]] = defaultdict(list)
        for item in self.tsconfigs.values():
            self._configs_by_directory[item.directory].append(item)

    # ----------------------------------------------------------------- files

    def probe(self, path: str, importer: str = "", *, directory: bool = False) -> str | None:
        path = posixpath.normpath(path) if path else ""
        path = "" if path == "." else path
        if path.startswith(("../", "/")) or path == "..":
            return None
        candidates: list[str] = []
        if path and not directory:
            stem, extension = posixpath.splitext(path)
            sources = [stem + value for value in _JS_TO_TS.get(extension, ())]
            exact = [path]
            # TypeScript loads ``a.ts`` for ``./a.js`` even when compiled output lies beside it.
            typescript = importer.endswith((".ts", ".tsx", ".mts", ".cts"))
            candidates += [*sources, *exact] if typescript else [*exact, *sources]
            candidates += [path + value for value in _TS_EXTENSIONS]
        found = next((item for item in candidates if item in self.locators), None)
        if found:
            return found
        manifest = self.manifests.get(path)
        if manifest is not None and path:
            for target in _entry_targets(manifest.facts, ""):
                inner = posixpath.normpath(posixpath.join(path, target))
                if inner.startswith(path + "/") and (found := self.probe(inner, importer)):
                    return found
        index = (posixpath.join(path, "index" + value) for value in _TS_EXTENSIONS)
        return next((item for item in index if item in self.locators), None)

    # ----------------------------------------------------------------- tsconfig

    def _extended(self, item: ModuleConfig, value: str) -> ModuleConfig | None:
        if value.startswith("."):
            target = posixpath.normpath(posixpath.join(item.directory, value))
        else:
            name = _package_name(value)
            package = self.workspaces.get(name)
            if package is None:
                return None
            target = posixpath.normpath(posixpath.join(package.directory, value[len(name) + 1 :]))
        for candidate in (target, target + ".json", posixpath.join(target, "tsconfig.json")):
            found = self.tsconfigs.get(posixpath.normpath(candidate))
            if found is not None:
                return found
        return None

    def _options(
        self, item: ModuleConfig, depth: int = 0
    ) -> tuple[str | None, dict[str, list[str]] | None, str, list[str], bool]:
        """(baseUrl directory, paths, directory of ``paths``, files used, every file readable)."""
        base_url: str | None = None
        paths: dict[str, list[str]] | None = None
        directory, used, readable = item.directory, [item.locator], item.readable
        extends = item.facts.get("extends")
        for value in [extends] if isinstance(extends, str) else _strings(extends):
            parent = self._extended(item, value)
            if parent is None or depth >= MAX_EXTENDS:
                # A published base (``@tsconfig/node20``) cannot name this repository's files.
                readable = readable and not value.startswith(".")
                continue
            inherited = self._options(parent, depth + 1)
            base_url = inherited[0] if inherited[0] is not None else base_url
            if inherited[1] is not None:
                paths, directory = inherited[1], inherited[2]
            used += inherited[3]
            readable = readable and inherited[4]
        if item.facts.get("baseUrl") is not None:
            own = str(item.facts["baseUrl"]).replace("${configDir}", ".")
            base_url = posixpath.normpath(posixpath.join(item.directory, own))
        if item.facts.get("paths") is not None:
            paths, directory = item.facts["paths"], item.directory
        return base_url, paths, directory, used, readable

    def _nearest(self, importer: str) -> list[ModuleConfig]:
        """The configuration that covers a file, with the projects a solution file references."""
        directory = posixpath.dirname(importer)
        while True:
            found = {
                posixpath.basename(c.locator): c for c in self._configs_by_directory[directory]
            }
            for name in (
                "tsconfig.json",
                "jsconfig.json",
                "tsconfig.app.json",
                "tsconfig.base.json",
            ):
                if name not in found:
                    continue
                first = found[name]
                values = [first]
                for reference in _strings(first.facts.get("references")):
                    target = posixpath.normpath(posixpath.join(first.directory, reference))
                    for candidate in (target, posixpath.join(target, "tsconfig.json")):
                        item = self.tsconfigs.get(candidate)
                        # A referenced project elsewhere covers its own files, not this one.
                        if item is not None and importer.startswith(
                            item.directory + "/" if item.directory else ""
                        ):
                            values.append(item)
                return values
            if not directory:
                return []
            directory = posixpath.dirname(directory)

    def _alias(
        self, importer: str, specifier: str
    ) -> tuple[ImportResolution | None, bool, bool, list[str]]:
        """(result, a pattern matched, every config was readable, files used)."""
        results: dict[str, ImportResolution] = {}
        matched, readable, basis = False, True, []
        for item in self._nearest(importer):
            base_url, paths, directory, used, complete = self._options(item)
            readable = readable and complete
            basis += used
            pattern = _pattern(specifier, paths or {})
            root = base_url if base_url is not None else directory
            if pattern is not None:
                # A catch-all ``*`` pattern says nothing about whether the name is an alias.
                matched = matched or pattern[1] != specifier
                for target in pattern[0]:
                    text = target.replace("${configDir}", ".").replace("*", pattern[1])
                    found = self.probe(posixpath.join(root, text), importer)
                    if found:
                        results[found] = _resolved(
                            found, "TSCONFIG_PATHS", "TSCONFIG_PATHS_TRUSTED", basis=used
                        )
                        break
                else:
                    pattern = None
            if pattern is None and base_url is not None and not specifier.startswith("/"):
                found = self.probe(posixpath.join(base_url, specifier), importer)
                if found:
                    results[found] = _resolved(
                        found, "TSCONFIG_BASEURL", "TSCONFIG_BASEURL_TRUSTED", basis=used
                    )
        basis = list(dict.fromkeys(basis))
        if len(results) > 1:
            return (
                _open("ambiguous", "SEVERAL_TSCONFIGS", results, complete=True, basis=basis),
                True,
                readable,
                basis,
            )
        return next(iter(results.values()), None), matched, readable, basis

    # ----------------------------------------------------------------- packages

    def _package_chain(self, importer: str) -> list[ModuleConfig]:
        values, directory = [], posixpath.dirname(importer)
        while True:
            if directory in self.manifests:
                values.append(self.manifests[directory])
            if not directory:
                return values
            directory = posixpath.dirname(directory)

    def _package_file(
        self, package: ModuleConfig, targets: Sequence[str], importer: str
    ) -> ImportResolution | None:
        """The source file behind package-relative targets, through literal or assumed outDir."""
        directory, basis = package.directory, [package.locator]
        paths = [posixpath.normpath(posixpath.join(directory, target)) for target in targets]
        for path in paths:
            found = self.probe(path, importer)
            if found:
                return _resolved(
                    found, "WORKSPACE_PACKAGE", "WORKSPACE_PACKAGE_SOURCE", basis=basis
                )
        config = self.tsconfigs.get(posixpath.join(directory, "tsconfig.json"))
        out = config.facts.get("outDir") if config else None
        source = config.facts.get("rootDir") if config else None
        if config is not None and out and source:
            out_dir = posixpath.normpath(posixpath.join(directory, out))
            source_dir = posixpath.normpath(posixpath.join(directory, source))
            for path in paths:
                if path.startswith(out_dir + "/"):
                    found = self._source(source_dir + path[len(out_dir) :], importer)
                    if found:
                        return _resolved(
                            found,
                            "WORKSPACE_PACKAGE",
                            "WORKSPACE_DIST_TO_SOURCE_MAPPED",
                            inferred=True,
                            basis=[*basis, config.locator],
                        )
        for target in targets:
            parts = posixpath.normpath(target).split("/")
            if parts[0] in {"dist", "build", "lib", "out"} and len(parts) > 1:
                tail = parts[1:]
                if len(tail) > 1 and tail[0] in {"esm", "cjs", "types", "src"}:
                    tail = tail[1:]
                found = self._source(posixpath.join(directory, "src", *tail), importer)
                if found:
                    return _resolved(
                        found,
                        "WORKSPACE_PACKAGE",
                        "WORKSPACE_DIST_TO_SOURCE_ASSUMED",
                        inferred=True,
                        basis=basis,
                    )
        return None

    def _source(self, path: str, importer: str) -> str | None:
        stem = posixpath.splitext(path)[0]
        return self.probe(stem[:-2] if stem.endswith(".d") else stem, importer)

    def _workspace(self, importer: str, specifier: str) -> ImportResolution | None:
        name = _package_name(specifier)
        package = self.workspaces.get(name)
        if package is None:
            return None
        subpath = specifier[len(name) :].lstrip("/")
        found = self._package_file(package, _entry_targets(package.facts, subpath), importer)
        if found is not None:
            return found
        fallback = [subpath, posixpath.join("src", subpath)] if subpath else ["index", "src/index"]
        for value in fallback:
            path = self.probe(posixpath.join(package.directory, value), importer)
            if path:
                exact = value == subpath
                return _resolved(
                    path,
                    "WORKSPACE_PACKAGE",
                    "WORKSPACE_PACKAGE_SOURCE" if exact else "WORKSPACE_ENTRY_ASSUMED",
                    inferred=not exact,
                    basis=[package.locator],
                )
        return _open("unresolved", "WORKSPACE_PACKAGE_NOT_RESOLVED", basis=[package.locator])

    def _subpath_import(self, importer: str, specifier: str) -> ImportResolution | None:
        """Node.js ``imports``: the nearest package.json maps ``#name``."""
        chain = self._package_chain(importer)
        entries = chain[0].facts.get("imports") if chain else None
        found = _pattern(specifier, entries) if isinstance(entries, dict) else None
        if not found:
            return None
        targets = [target.replace("*", found[1]) for target in _conditional(found[0])]
        local = [target for target in targets if target.startswith(".")]
        result = self._package_file(chain[0], local, importer)
        if result is not None:
            return replace(
                result,
                reason="PACKAGE_IMPORTS",
                conditions=tuple(sorted({*result.conditions, "PACKAGE_IMPORTS_TRUSTED"})),
            )
        return self._bare(importer, targets[0]) if targets and not local else None

    # ----------------------------------------------------------------- entry points

    def resolve(self, importer: str, specifier: str | None) -> ImportResolution:
        if not specifier:
            return _open("unresolved", "NO_SPECIFIER")
        if specifier in {".", ".."} or specifier.startswith(("./", "../")):
            return self._relative(importer, specifier)
        if specifier.startswith("node:"):
            return _external("NODE_BUILTIN", specifier)
        if _URL_LIKE.match(specifier):
            return _external("REMOTE_SPECIFIER", specifier)
        if specifier.startswith("#"):
            mapped = self._subpath_import(importer, specifier)
            if mapped is not None:
                return mapped
        return self._bare(importer, specifier)

    def _relative(self, importer: str, specifier: str) -> ImportResolution:
        path = posixpath.normpath(posixpath.join(posixpath.dirname(importer), specifier))
        if path == ".." or path.startswith("../"):
            return _open("unresolved", "OUTSIDE_REPOSITORY")
        directory = specifier.endswith(("/", "/.", "/..")) or specifier in {".", ".."}
        found = self.probe(path, importer, directory=directory)
        if found:
            return _resolved(found, "RELATIVE_IMPORT")
        plain = specifier.split("?", 1)[0]
        if plain != specifier:
            stripped = self._relative(importer, plain)
            if stripped.status == "resolved":
                return replace(stripped, conditions=("BUNDLER_QUERY_IGNORED",))
        return _open("unresolved", "MODULE_NOT_FOUND")

    def _bare(self, importer: str, specifier: str) -> ImportResolution:
        alias, matched, readable, basis = self._alias(importer, specifier)
        if alias is not None:
            return alias
        if specifier.startswith("/"):
            return _open("unresolved", "ROOT_ABSOLUTE_SPECIFIER")
        workspace = self._workspace(importer, specifier)
        if workspace is not None:
            return workspace
        package = _package_name(specifier)
        if package in NODE_BUILTINS or specifier in NODE_BUILTINS:
            return _external("NODE_BUILTIN", package)
        chain = self._package_chain(importer)
        others = [item for item in self.manifests.values() if item not in chain]
        types = "@types/" + package.removeprefix("@").replace("/", "__")
        for scope, conditions in ((chain, ()), (others, ("DECLARED_OUTSIDE_SCOPE",))):
            for item in scope:
                names = item.facts.get("dependencies") or ()
                if package in names or types in names:
                    return _external(
                        "DECLARED_DEPENDENCY", package, *conditions, basis=[item.locator]
                    )
        if not readable or any(not item.readable for item in chain):
            return _open("unresolved", "MODULE_CONFIG_UNREADABLE", basis=basis)
        if matched:
            return _open("unresolved", "ALIAS_TARGET_NOT_FOUND", basis=basis)
        if specifier.startswith(("@/", "~", "#", "$")):
            return _open("unresolved", "ALIAS_NOT_RESOLVED", basis=basis)
        return _open("unresolved", "PACKAGE_NOT_DECLARED", package=package, basis=basis)


# --------------------------------------------------------------------------- resolver


class ModuleResolver:
    """Resolves import statements against one inventory. Results are cached per instance."""

    def __init__(self, locators: Iterable[str], configs: ModuleConfigs | None = None) -> None:
        self.locators = frozenset(locators)
        self.configs = configs or ModuleConfigs()
        self._cache: dict[tuple[Any, ...], ImportResolution] = {}

    @cached_property
    def _python(self) -> _Python:
        return _Python(self.locators, self.configs)

    @cached_property
    def _typescript(self) -> _TypeScript:
        return _TypeScript(self.locators, self.configs)

    @property
    def roots(self) -> list[str]:
        return self._python.roots

    def python(
        self, importer: str, *, module: str | None, name: str | None = None, level: int = 0
    ) -> ImportResolution:
        module, name = module or "", "" if name in {None, "*"} else str(name)
        key = ("py", importer, module, name, level)
        value = self._cache.get(key)
        if value is None:
            if level:
                value = self._python.relative(importer, module, name, level)
            elif not module:
                value = _open("unresolved", "NO_SPECIFIER")
            else:
                value = self._python.absolute(importer, module, name)
            self._cache[key] = value
        return value

    def typescript(self, importer: str, specifier: str | None) -> ImportResolution:
        key = ("ts", importer, specifier)
        value = self._cache.get(key)
        if value is None:
            value = self._cache[key] = self._typescript.resolve(importer, specifier)
        return value

    def row(self, importer: str, row: Mapping[str, Any], *, python: bool) -> ImportResolution:
        """Resolve one persisted ``import_references`` row."""
        if not python:
            return self.typescript(importer, row.get("from_module"))
        if row["form"] == "from":
            return self.python(
                importer,
                module=row.get("from_module"),
                name=str(row["name"]),
                level=int(row.get("level") or 0),
            )
        return self.python(importer, module=str(row["name"]))


# --------------------------------------------------------------------------- exported symbols


@dataclass(frozen=True, slots=True)
class ImportBinding:
    """A module-level name bound by an import. ``name`` is ``None`` when it binds a module."""

    module: str | None
    name: str | None
    level: int = 0


@dataclass(frozen=True, slots=True)
class ExportEntry:
    """``kind``: named, default, reexport, reexport_all, commonjs or dunder_all."""

    kind: str
    name: str
    local_name: str | None = None
    source_module: str | None = None


@dataclass(frozen=True, slots=True)
class ModuleSurface:
    """What one module declares, imports and exports at its top level."""

    python: bool
    declarations: frozenset[str] = frozenset()
    bindings: Mapping[str, tuple[ImportBinding, ...]] = field(default_factory=dict)
    exports: tuple[ExportEntry, ...] = ()
    # Python ``from module import *`` statements, as ``(module, level)``.
    stars: tuple[tuple[str | None, int], ...] = ()


@dataclass(frozen=True, slots=True)
class SymbolResolution:
    """Where an exported name is defined.

    ``name`` is the top-level name inside ``locator``; ``None`` means the module itself.
    ``declared`` is false for a value (a constant, for example) that is not a declaration.
    ``hops`` lists the modules passed through, the queried one first.
    """

    status: ResolutionStatus
    reason: str
    locator: str | None = None
    name: str | None = None
    declared: bool = False
    tier: ResolutionTier = "unknown"
    conditions: tuple[str, ...] = ()
    hops: tuple[str, ...] = ()


def surface_from_rows(
    *,
    python: bool,
    declarations: Iterable[str],
    imports: Iterable[Mapping[str, Any]],
    exports: Iterable[Mapping[str, Any]] = (),
) -> ModuleSurface:
    """A surface from persisted rows; imports inside functions bind no module-level name."""
    bindings: dict[str, list[ImportBinding]] = defaultdict(list)
    stars: list[tuple[str | None, int]] = []
    for row in imports:
        if row.get("owner_symbol_id"):
            continue
        form, name, alias = row["form"], str(row["name"]), row.get("alias")
        module, level = row.get("from_module"), int(row.get("level") or 0)
        if form == "import":
            # ``import a.b`` binds ``a``; ``import a.b as c`` binds the module ``a.b``.
            target = name if alias else name.split(".")[0]
            binding = ImportBinding(target, None)
            local = str(alias or target)
        elif form == "from" and name == "*":
            stars.append((module, level))
            continue
        elif form in {"from", "es_import", "es_import_type", "require"} and name:
            binding = ImportBinding(module, None if name == "*" else name, level)
            local = str(alias or name)
        else:
            continue
        if binding not in bindings[local]:
            bindings[local].append(binding)
    return ModuleSurface(
        python,
        frozenset(declarations),
        {name: tuple(values) for name, values in bindings.items()},
        tuple(
            ExportEntry(str(r["kind"]), str(r["name"]), r.get("local_name"), r.get("source_module"))
            for r in exports
        ),
        tuple(stars),
    )


_Trail = tuple[tuple[str, str], ...]


class ExportResolver:
    """Follows a name from the module it is imported from to the module that defines it."""

    def __init__(self, resolver: ModuleResolver, surfaces: Mapping[str, ModuleSurface]) -> None:
        self._resolver = resolver
        self._surfaces = surfaces
        self._cache: dict[tuple[str, str], SymbolResolution] = {}

    def symbol(self, locator: str, name: str) -> SymbolResolution:
        key = (locator, name)
        if key not in self._cache:
            self._cache[key] = self._symbol(locator, name, ())
        return self._cache[key]

    def _symbol(self, locator: str, name: str, trail: _Trail) -> SymbolResolution:
        hops = tuple(dict.fromkeys([*(item[0] for item in trail), locator]))
        if (locator, name) in trail:
            return SymbolResolution("unresolved", "REEXPORT_CYCLE", hops=hops)
        if len(trail) >= MAX_HOPS:
            return SymbolResolution("unresolved", "REEXPORT_DEPTH", hops=hops)
        surface = self._surfaces.get(locator)
        if surface is None:
            return SymbolResolution("unresolved", "MODULE_NOT_ANALYSED", hops=hops)
        trail = (*trail, (locator, name))
        values = (
            self._python(locator, surface, name, trail, hops)
            if surface.python
            else self._typescript(locator, surface, name, trail, hops)
        )
        return _single(values, hops)

    def _here(self, locator: str, name: str, declared: bool, hops: Any) -> SymbolResolution:
        return SymbolResolution(
            "resolved", "DEFINED_HERE", locator, name, declared, "derived", hops=hops
        )

    def _follow(
        self, target: ImportResolution, name: str | None, trail: _Trail, hops: tuple[str, ...]
    ) -> SymbolResolution:
        if target.status != "resolved" or target.locator is None:
            return SymbolResolution(
                target.status, target.reason, conditions=target.conditions, hops=hops
            )
        if name is None or target.submodule:
            return SymbolResolution(
                "resolved", "MODULE", target.locator, None, True, target.tier,
                target.conditions, (*hops, target.locator),
            )  # fmt: skip
        found = self._symbol(target.locator, name, trail)
        inferred = found.status == "resolved" and target.tier == "inferred"
        return replace(
            found,
            tier="inferred" if inferred else found.tier,
            conditions=tuple(sorted({*found.conditions, *target.conditions})),
        )

    def _binding(
        self, locator: str, surface: ModuleSurface, name: str, trail: _Trail, hops: tuple[str, ...]
    ) -> list[SymbolResolution]:
        values = []
        for item in surface.bindings.get(name, ()):
            target = (
                self._resolver.python(locator, module=item.module, name=item.name, level=item.level)
                if surface.python
                else self._resolver.typescript(locator, item.module)
            )
            values.append(self._follow(target, item.name, trail, hops))
        return values

    def _python(
        self, locator: str, surface: ModuleSurface, name: str, trail: _Trail, hops: tuple[str, ...]
    ) -> list[SymbolResolution]:
        values = [self._here(locator, name, True, hops)] if name in surface.declarations else []
        values += self._binding(locator, surface, name, trail, hops)
        if values:
            return values
        if not name.startswith("_"):
            for module, level in surface.stars:
                target = self._resolver.python(locator, module=module, level=level)
                values.append(self._follow(target, name, trail, hops))
        values = _stars(values)
        if values:
            return values
        if posixpath.basename(locator).startswith("__init__."):
            nested = self._resolver.python(locator, module=None, name=name, level=1)
            if nested.status == "resolved" and nested.submodule:
                return [self._follow(nested, None, trail, hops)]
        return []

    def _typescript(
        self, locator: str, surface: ModuleSurface, name: str, trail: _Trail, hops: tuple[str, ...]
    ) -> list[SymbolResolution]:
        values: list[SymbolResolution] = []
        for entry in surface.exports:
            if entry.name != name:
                continue
            if entry.kind == "reexport":
                target = self._resolver.typescript(locator, entry.source_module)
                values.append(self._follow(target, entry.local_name or name, trail, hops))
            elif entry.kind == "reexport_all":  # export * as name from "module"
                target = self._resolver.typescript(locator, entry.source_module)
                values.append(self._follow(target, None, trail, hops))
            elif entry.kind in {"named", "default", "commonjs"}:
                assumed = entry.kind == "commonjs" and entry.local_name is None
                local = entry.local_name or (None if entry.kind == "default" else name)
                if local is None:
                    values.append(self._here(locator, "default", False, hops))
                elif local in surface.declarations:
                    found = self._here(locator, local, True, hops)
                    if assumed:  # ``exports.f = value`` does not record what ``value`` names
                        found = replace(
                            found, tier="inferred", conditions=("COMMONJS_LOCAL_NAME_ASSUMED",)
                        )
                    values.append(found)
                elif local in surface.bindings:
                    values += self._binding(locator, surface, local, trail, hops)
                else:
                    values.append(self._here(locator, local, False, hops))
        if name == "default" and not values:
            for entry in surface.exports:
                if entry.kind == "commonjs" and entry.name in {"export=", "module.exports"}:
                    local = entry.local_name
                    declared = local in surface.declarations
                    values.append(self._here(locator, local or "default", declared, hops))
        if values or name == "default":
            return values
        for entry in surface.exports:
            if entry.kind == "reexport_all" and entry.name == "*":
                target = self._resolver.typescript(locator, entry.source_module)
                values.append(self._follow(target, name, trail, hops))
        return _stars(values)


def _stars(values: list[SymbolResolution]) -> list[SymbolResolution]:
    """Routes through ``*``: modules that lack the name drop out; opaque ones weaken the rest."""
    values = [value for value in values if value.reason not in {"NAME_NOT_FOUND", "REEXPORT_CYCLE"}]
    resolved = [value for value in values if value.status == "resolved"]
    if resolved and len(resolved) < len(values):
        return [
            replace(
                value,
                tier="inferred",
                conditions=tuple(sorted({*value.conditions, "OPAQUE_STAR_EXPORT"})),
            )
            for value in resolved
        ]
    return values


def _single(values: list[SymbolResolution], hops: tuple[str, ...]) -> SymbolResolution:
    """One answer from every route a name can take; disagreement is ambiguity, not a guess."""
    if not values:
        return SymbolResolution("unresolved", "NAME_NOT_FOUND", hops=hops)
    distinct = {(value.status, value.locator, value.name): value for value in values}
    if len(distinct) == 1:
        return next(iter(distinct.values()))
    known = [value for value in distinct.values() if value.reason != "REEXPORT_CYCLE"]
    if len(known) == 1:
        return known[0]
    return SymbolResolution(
        "ambiguous", "SEVERAL_DEFINITIONS", conditions=("SEVERAL_DEFINITIONS",), hops=hops
    )
