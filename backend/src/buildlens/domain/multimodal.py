"""Immutable media evidence. Geometry is always in canonical top-left page pixels."""

import re
from collections.abc import Iterable
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from buildlens.domain.build_verification import Contract, Digest
from buildlens.domain.source import digest

MAX_UPLOAD = 8 * 1024**2
Axis = Annotated[int, Field(ge=0, le=4096, strict=True)]
Box = tuple[Axis, Axis, Axis, Axis]
Role = Literal[
    "intent",
    "observation",
    "implementation",
    "relationship",
    "change",
    "verification",
    "counterevidence",
]


class Admission(Contract):
    version: Literal["media.v1"] = "media.v1"
    mime: Literal["image/png", "image/jpeg", "application/pdf"]
    purpose: Literal["design", "specification", "diagram", "observation"]
    classification: Literal["local_only", "approval_required"] = "local_only"
    sha: Digest
    parent: UUID | None = None
    consent: Literal[True]


class Span(Contract):
    box: Box
    text: str = Field(min_length=1, max_length=2048)
    source: Literal["native", "ocr"]
    confidence: int = Field(ge=0, le=100)

    @model_validator(mode="after")
    def area(self) -> Self:
        x, y, r, b = self.box
        if r <= x or b <= y or "\0" in self.text:
            raise ValueError("Invalid positioned text")
        return self


class Page(Contract):
    width: Axis
    height: Axis
    sha: Digest
    spans: tuple[Span, ...] = Field(max_length=16000)
    ocr: Literal["unused", "applied", "unavailable"]

    @model_validator(mode="after")
    def bounds(self) -> Self:
        if not 0 < self.width * self.height <= 4_194_304 or any(
            s.box[2] > self.width or s.box[3] > self.height for s in self.spans
        ):
            raise ValueError("Page extent")
        return self


class Region(Contract):
    page: int
    order: int
    kind: str
    box: Box
    text: str
    parent: str | None = None
    links: tuple[tuple[str, str], ...] = ()
    sources: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return f"{self.page}.{self.order}"


def union(boxes: Iterable[Box]) -> Box:
    x, y, r, b = zip(*boxes, strict=True)
    return min(x), min(y), max(r), max(b)


def overlap(a: Box, b: Box) -> float:
    def size(v: Box) -> int:
        return (v[2] - v[0]) * (v[3] - v[1])

    common = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    return common / max(1, min(size(a), size(b)))


def layout(pages: tuple[Page, ...]) -> list[Region]:
    """Bounded row reconstruction. Only label table cells for repeated aligned columns."""
    result: list[Region] = []
    headings: dict[int, str] = {}
    sections: dict[str, str] = {}
    previous: Region | None = None
    for page_no, page in enumerate(pages, 1):
        rows: list[list[Span]] = []
        for span in sorted(page.spans, key=lambda s: (s.box[1], s.box[0], s.source)):
            if not span.text.strip():
                continue
            y = span.box[1]
            if not rows or y - rows[-1][0].box[1] > max(3, (span.box[3] - y) * 0.5):
                rows.append([])
            rows[-1].append(span)
        lines: list[tuple[list[tuple[Box, str]], tuple[str, ...]]] = []
        for row in rows:
            groups: list[list[Span]] = []
            for span in sorted(row, key=lambda s: (s.box[0], s.source)):
                if groups and any(
                    overlap(span.box, s.box) > 0.75 and s.source != span.source
                    for s in groups[-1][-24:]
                ):
                    continue
                if not groups or span.box[0] - groups[-1][-1].box[2] > max(24, page.width * 0.045):
                    groups.append([])
                groups[-1].append(span)
            items = []
            for group in groups:
                value = ""
                for i, s in enumerate(group):
                    if i and s.box[0] - group[i - 1].box[2] > (s.box[3] - s.box[1]) * 0.16:
                        value += " "
                    value += s.text
                items.append((union(s.box for s in group), value.strip()))
            lines.append((items, tuple(sorted({s.source for s in row}))))
        root = f"{page_no}.0"
        result.append(
            Region(page=page_no, order=0, kind="page", box=(0, 0, page.width, page.height), text="")
        )
        order = 0
        table: Region | None = None
        columns: list[str] = []
        for i, (cells, sources) in enumerate(lines):

            def aligned(
                j: int,
                cells: list[tuple[Box, str]] = cells,
                lines: list[tuple[list[tuple[Box, str]], tuple[str, ...]]] = lines,
            ) -> bool:
                return (
                    0 <= j < len(lines)
                    and len(cells) == len(lines[j][0])
                    and all(
                        abs(a[0][0] - b[0][0]) < 12 for a, b in zip(cells, lines[j][0], strict=True)
                    )
                )

            value = "  ".join(c[1] for c in cells)
            box = union(c[0] for c in cells)
            heading = re.match(r"^(\d+(?:\.\d+)*)(?:\.|\s)\s*[A-Z]", value)
            parent = headings[max(headings)] if headings else root
            links: list[tuple[str, str]] = []
            kind = "paragraph"
            if len(cells) > 1 and (aligned(i + 1) or aligned(i - 1)):
                if table is None or not aligned(i - 1):
                    order += 1
                    table = Region(
                        page=page_no, order=order, kind="table", parent=parent, box=box, text=""
                    )
                    result.append(table)
                    table_index = len(result) - 1
                    columns = []
                else:
                    table = table.model_copy(update={"box": union([table.box, box])})
                    result[table_index] = table
                for col, (bounds, content) in enumerate(cells):
                    order += 1
                    item = Region(
                        page=page_no,
                        order=order,
                        kind="cell",
                        box=bounds,
                        text=content,
                        parent=table.key,
                        sources=sources,
                        links=(
                            ("row", f"{table.key}.{i}"),
                            (
                                "column",
                                columns[col] if col < len(columns) else f"{page_no}.{order}",
                            ),
                        ),
                    )
                    if col >= len(columns):
                        columns.append(item.key)
                    result.append(item)
                previous = None
                continue
            table = None
            if heading:
                depth = heading[1].count(".") + 1
                headings = {k: v for k, v in headings.items() if k < depth}
                parent = headings[max(headings)] if headings else root
                kind = "section" if depth == 1 else "subsection"
                headings[depth] = sections[heading[1]] = f"{page_no}.{order + 1}"
            elif re.match(r"(?i)^fig(?:ure)?[ .]+\d+", value):
                kind = "caption"
                links.append(
                    (
                        "caption_of",
                        previous.key if previous and previous.kind == "diagram" else root,
                    )
                )
            elif re.search(r"->|→|←|<-|↔", value):
                kind = "diagram"
            elif re.match(r"^(def |class |function |import |const |\x60\x60\x60|[{}])", value):
                kind = "code"
            elif previous and re.match(r"(?i)^(except|unless|however|but\b)", value):
                links.append(("exception_to", previous.key))
            elif (
                previous
                and previous.kind in {"paragraph", "code"}
                and not re.search(r"[.!?:]$", previous.text)
            ):
                if previous.page != page_no:
                    links.append(("continues", previous.key))
                elif (
                    box[1] - previous.box[3] < max(10, box[3] - box[1])
                    and len(value) + len(previous.text) < 2048
                ):
                    previous = previous.model_copy(
                        update={
                            "text": previous.text + " " + value,
                            "box": union([previous.box, box]),
                            "sources": tuple(sorted(set(previous.sources + sources))),
                        }
                    )
                    result[-1] = previous
                    continue
            order += 1
            previous = Region(
                page=page_no,
                order=order,
                kind=kind,
                box=box,
                text=value,
                parent=parent,
                sources=sources,
                links=tuple(links),
            )
            result.append(previous)
        if len(result) > 2048:
            raise ValueError("Region limit")
    return [
        r.model_copy(
            update={
                "links": r.links
                + tuple(
                    ("references", sections[n])
                    for n in re.findall(r"(?i)section (\d+(?:\.\d+)*)", r.text)
                    if n in sections
                )
            }
        )
        for r in result
    ]


def topology(text: str) -> list[tuple[str, str, str]]:
    edges = []
    for line in text.splitlines():
        parts = re.split(r"\s*(->|<-|→|←|↔)\s*", line)
        for i in range(1, len(parts), 2):
            a, b = parts[i - 1].strip(), parts[i + 1].strip()
            if not a or not b or max(len(a), len(b)) > 100:
                continue
            if parts[i] in ("<-", "←"):
                a, b = b, a
            edges.append((a, b, "directed" if parts[i] != "↔" else "bidirectional"))
    return edges


class Evidence(Contract):
    revision: UUID
    key: str
    role: Role
    page: int
    box: Box
    text: str
    links: tuple[tuple[str, str], ...] = ()

    @property
    def identity(self) -> str:
        return digest([str(self.revision), self.key, self.role])


class EngineeringEvidenceSet(Contract):
    documents: dict[str, list[str]] = Field(default_factory=dict)
    encoder: str = "lexical.v1"
    items: tuple[Evidence, ...]
    missing: tuple[Role, ...]
    incomplete_context: bool
    policy: Literal["rrf", "weighted"]
