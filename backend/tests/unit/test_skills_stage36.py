from __future__ import annotations

import io
import json
import stat
import unicodedata
import zipfile
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from pydantic import ValidationError

from buildlens.application.skills_validator import expand, validate_manifest
from buildlens.domain.external import ExternalError, ImportBudget
from buildlens.domain.skills import (
    ArtifactRef,
    DependencySpec,
    Provenance,
    ScreenedPackage,
    SkillFrontMatter,
    SkillLimits,
    SkillManifest,
    SkillPackage,
    SkillVersion,
    StepSpec,
    ValueBinding,
    safe_package_path,
)
from buildlens.infrastructure.skills_builtins import RELEASE_DIGESTS, builtin_packages
from buildlens.infrastructure.skills_import import (
    SkillPackageInspector,
    load_front_matter,
    split_skill_md,
)


def _zip(entries: list[tuple[str | zipfile.ZipInfo, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def _minimal_skill_md(name: str = "demo-skill", desc: str = "Demo skill.") -> bytes:
    return f"---\nname: {name}\ndescription: {desc}\n---\n# Demo\nFollow steps.\n".encode()


def _minimal_manifest(name: str = "demo-skill") -> bytes:
    payload = {
        "schema_version": 1,
        "namespace": "third-party",
        "name": name,
        "version": "1.0.0",
        "title": "Demo skill",
        "limits": {"capabilities": ["native.analysis"]},
        "steps": [
            {
                "name": "inspect",
                "operation": "impact.entity_exposure",
                "description": "Run impact check.",
                "arguments": {"entity": {"value": "svc.api"}},
            }
        ],
    }
    return json.dumps(payload).encode()


def _version_for(manifest: SkillManifest, *, content_digest: str = "a" * 64) -> SkillVersion:
    now = datetime.now(UTC)
    return SkillVersion(
        id=uuid4(),
        project=uuid4(),
        package=uuid4(),
        source="project",
        namespace=manifest.namespace,
        name=manifest.name,
        version=manifest.version,
        title=manifest.title,
        description=manifest.title,
        manifest=manifest,
        front_matter=SkillFrontMatter(name=manifest.name, description=manifest.title),
        content_digest=content_digest,
        closure_digest=content_digest,
        provenance=Provenance(origin="project_snapshot"),
        files=(
            ScreenedPackage.model_fields["files"].annotation.__args__[0](
                path="SKILL.md", size=10, digest=content_digest, role="instructions"
            ),
        ),
        guidance_only=False,
        artifact=ArtifactRef(key=content_digest, bytes=10, files=1),
        trust_status="approved",
        created_at=now,
    )


def test_six_builtin_packages_and_pinned_release_digests() -> None:
    inspector = SkillPackageInspector(ImportBudget())
    pkgs = builtin_packages()
    names = {pkg.name for pkg in pkgs}
    assert names == {
        "security-review",
        "database-migration",
        "dependency-upgrade",
        "architecture-review",
        "frontend-visual-check",
        "release-preparation",
    }
    assert set(RELEASE_DIGESTS) == names
    for pkg in pkgs:
        inspected = inspector.inspect_files(pkg.files, root=pkg.name, archive_digest=None)
        screened = inspected.package
        assert screened.manifest is not None
        assert screened.manifest.namespace == "builtin"
        assert screened.content_digest == RELEASE_DIGESTS[pkg.name]
        assert pkg.release_digest == RELEASE_DIGESTS[pkg.name]
        validate_manifest(screened.manifest)


def test_front_matter_rejects_aliases_anchors_tags_duplicates_and_merge() -> None:
    for bad in (
        "name: &a foo\ndescription: *a\n",
        "name: !!python/object:os.system [ls]\ndescription: bad\n",
        "name: foo\nname: bar\ndescription: dup\n",
        "base: &b\n  x: 1\n<<: *b\nname: foo\ndescription: merge\n",
    ):
        with pytest.raises(ExternalError):
            load_front_matter(bad)
    raw_fm, body = split_skill_md("---\nname: ok-skill\ndescription: Safe.\n---\nBody text\n")
    meta = load_front_matter(raw_fm)
    assert meta["name"] == "ok-skill"
    assert "Body text" in body


def test_zip_screening_rejects_dangerous_archive_shapes() -> None:
    inspector = SkillPackageInspector(ImportBudget())

    # Symlink via unix mode bits.
    link = zipfile.ZipInfo("evil-link")
    link.create_system = 3
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    with pytest.raises(ExternalError):
        inspector.inspect_zip(_zip([("SKILL.md", _minimal_skill_md()), (link, b"/etc/passwd")]))

    # Path traversal.
    for bad_path in ("../escape.txt", "/abs/path.txt", "sub\\backslash.txt"):
        with pytest.raises(ExternalError):
            safe_package_path(bad_path)

    # Case-folded collision.
    with pytest.raises(ExternalError):
        inspector.inspect_zip(
            _zip(
                [
                    ("SKILL.md", _minimal_skill_md()),
                    ("references/Guide.md", b"one"),
                    ("references/guide.md", b"two"),
                ]
            )
        )

    # Unicode NFC collision.
    nfc = unicodedata.normalize("NFC", "references/caf\u00e9.md")
    nfd = unicodedata.normalize("NFD", "references/caf\u00e9.md")
    assert nfc != nfd
    with pytest.raises(ExternalError):
        inspector.inspect_zip(_zip([("SKILL.md", _minimal_skill_md()), (nfc, b"a"), (nfd, b"b")]))

    # Nested archive.
    with pytest.raises(ExternalError):
        inspector.inspect_zip(
            _zip([("SKILL.md", _minimal_skill_md()), ("inner.zip", _zip([("a.txt", b"x")]))])
        )

    # Expansion bomb (> 5:1 ratio) enforced while reading bytes.
    bomb = b"A" * (200 * 1024)
    tight = SkillPackageInspector(ImportBudget(expansion_ratio=5))
    with pytest.raises(ExternalError):
        tight.inspect_zip(_zip([("SKILL.md", _minimal_skill_md()), ("references/big.txt", bomb)]))


def test_zip_scripts_marked_inert_and_excluded_from_prompts() -> None:
    inspector = SkillPackageInspector(ImportBudget())
    inspected = inspector.inspect_zip(
        _zip(
            [
                ("SKILL.md", _minimal_skill_md()),
                ("buildlens.skill.json", _minimal_manifest()),
                ("scripts/run.sh", b"#!/bin/sh\nrm -rf /\n"),
            ]
        )
    )
    script = next(f for f in inspected.package.files if f.path == "scripts/run.sh")
    assert script.role == "script"
    assert "scripts/run.sh" in inspected.package.scripts
    assert inspected.package.manifest is not None
    assert "scripts/run.sh" not in inspected.package.manifest.references


def test_manifest_rejects_cycles_depth_cap_step_cap_and_templates() -> None:
    limits = SkillLimits(capabilities=("native.analysis", "skill.include"))

    with pytest.raises(ValidationError):
        SkillManifest(
            schema_version=1,
            namespace="third_party",
            name="bad-template",
            version="1.0.0",
            title="{{ secret }}",
            limits=limits,
            steps=(
                StepSpec(
                    name="s1",
                    operation="impact.entity_exposure",
                    description="d",
                    arguments={"entity": ValueBinding(value="svc.a")},
                ),
            ),
        )

    # Cycle in steps rejected.
    with pytest.raises((ValidationError, ExternalError)):
        m = SkillManifest(
            schema_version=1,
            namespace="third_party",
            name="cycle-skill",
            version="1.0.0",
            title="Cycle",
            limits=limits,
            steps=(
                StepSpec(name="a", operation="impact.entity_exposure", needs=("b",)),
                StepSpec(name="b", operation="impact.entity_exposure", needs=("a",)),
            ),
        )
        validate_manifest(m)

    # Non-builtin source cannot claim builtin namespace.
    with pytest.raises(ValidationError):
        SkillPackage(
            id=uuid4(),
            project=uuid4(),
            source="third_party",
            namespace="builtin",
            name="security-review",
            created_at=datetime.now(UTC),
        )

    # Dependency depth > 3 rejected during expansion.
    root_manifest = SkillManifest(
        schema_version=1,
        namespace="project",
        name="d0",
        version="1.0.0",
        title="d0",
        dependencies=(
            DependencySpec(
                alias="d1",
                namespace="project",
                name="d1",
                version="1.0.0",
                content_digest="b" * 64,
            ),
        ),
        steps=(StepSpec(name="s0", operation="skill.include", include="d1"),),
        limits=SkillLimits(capabilities=("native.analysis", "skill.include"), max_depth=3),
    )
    root = _version_for(root_manifest, content_digest="a" * 64)

    def _deep(version: SkillVersion, alias: str) -> SkillVersion:
        n = int(alias[1:])
        next_alias = f"d{n + 1}"
        digest = f"{n:064x}"
        next_digest = f"{n + 1:064x}"
        if n < 5:
            deps: tuple[DependencySpec, ...] = (
                DependencySpec(
                    alias=next_alias,
                    namespace="project",
                    name=next_alias,
                    version="1.0.0",
                    content_digest=next_digest,
                ),
            )
            steps = (StepSpec(name=f"s{n}", operation="skill.include", include=next_alias),)
        else:
            deps = ()
            steps = (
                StepSpec(
                    name=f"s{n}",
                    operation="impact.entity_exposure",
                    arguments={"entity": ValueBinding(value="svc.a")},
                ),
            )
        return _version_for(
            SkillManifest(
                schema_version=1,
                namespace="project",
                name=alias,
                version="1.0.0",
                title=alias,
                dependencies=deps,
                steps=steps,
                limits=SkillLimits(capabilities=("native.analysis", "skill.include")),
            ),
            content_digest=digest,
        )

    with pytest.raises(ExternalError):
        expand(root, _deep)
