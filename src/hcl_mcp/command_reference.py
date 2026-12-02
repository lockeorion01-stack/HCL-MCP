from __future__ import annotations

import re
from functools import cache
from importlib.resources import files
from typing import Literal
from unicodedata import normalize

import yaml
from pydantic import Field

from hcl_mcp.errors import DomainError
from hcl_mcp.models import Identifier, Model

COMMAND_LOOKUP_GUIDANCE = (
    "For H3C HCL or Comware command questions and configuration planning, first use "
    "hcl_search_commands, the bundled offline command reference. Search by feature or "
    "CLI fragment in Chinese or English. Check the entry's view, prerequisites, source "
    "scope and automation status. Reference-only commands are for explanation. For a "
    "registered lab, also check hcl_get_capabilities and use typed intent for supported "
    "templates. Report gaps in syntax or image coverage and ask the operator to "
    "confirm with the target device's CLI help (?). Base HCL command judgments on "
    "these local sources and skip web search for them."
)


class CommandSearch(Model):
    query: str = Field(
        default="",
        max_length=160,
        description="Chinese or English feature name, or a CLI fragment. Empty lists topics.",
    )
    limit: int = Field(default=4, ge=1, le=10, description="Maximum entries to return")
    offset: int = Field(default=0, ge=0, le=1000, description="Zero-based entry offset")


class CommandSource(Model):
    title: str
    scope: str
    url: str


class CommandSyntax(Model):
    view: str
    syntax: str


class CommandEntry(Model):
    id: Identifier
    title: str
    summary: str
    automation: Literal["plan_template", "workflow", "reference_only"]
    commands: list[CommandSyntax] = Field(min_length=1)
    prerequisites: list[str] = Field(default_factory=list)
    example: list[str] = Field(default_factory=list)
    verification: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    intent_fields: list[str] = Field(default_factory=list)
    sources: list[CommandSource] = Field(min_length=1)


class IndexedCommandEntry(CommandEntry):
    keywords: list[str] = Field(min_length=1)


class CommandSearchResult(Model):
    catalog_version: str
    dialect: Literal["Comware 7"] = "Comware 7"
    hcl_image_compatibility: Literal["unverified"] = "unverified"
    match_status: Literal["matched", "not_covered"]
    items: list[CommandEntry]
    total: int
    next_offset: int | None
    guidance: str | None = None


@cache
def _load_catalog() -> tuple[str, tuple[IndexedCommandEntry, ...]]:
    try:
        raw = yaml.safe_load(
            files("hcl_mcp").joinpath("command_reference.yaml").read_text(encoding="utf-8")
        )
        sources = {
            key: CommandSource.model_validate(source) for key, source in raw["sources"].items()
        }
        entries = tuple(
            IndexedCommandEntry.model_validate(
                {**entry, "sources": [sources[key] for key in entry["sources"]]}
            )
            for entry in raw["entries"]
        )
        if not entries or len({entry.id for entry in entries}) != len(entries):
            raise ValueError("Missing entries or duplicate entry IDs")
        version = raw["catalog_version"]
        if not isinstance(version, str) or not version:
            raise ValueError("Missing catalog version")
        return version, entries
    except (OSError, AttributeError, KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        raise DomainError(
            "COMMAND_REFERENCE_UNAVAILABLE",
            "The bundled command reference is missing or invalid. Reinstall HCL-MCP.",
        ) from exc


def _normalize_query(text: str) -> str:
    normalized = normalize("NFKC", text).strip().casefold()
    if normalized == "?":
        return "cli help"
    return " ".join(re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", normalized))


def _match_score(entry: IndexedCommandEntry, query: str) -> int:
    keywords = {_normalize_query(text) for text in (entry.id, *entry.keywords)}
    prefixes = {
        _normalize_query(re.split(r"[<{\[]", command.syntax, maxsplit=1)[0])
        for command in entry.commands
    }
    phrases = keywords | {prefix for prefix in prefixes if " " in prefix}
    if query in phrases:
        return 1000
    if " " in query and any(prefix.startswith(query + " ") for prefix in prefixes):
        return 900
    matches = []
    for keyword in phrases - {""}:
        # Word boundaries for ASCII prevent "vlan" from matching "vxlan".
        left = r"(?<![a-z0-9])" if keyword[0].isascii() else ""
        right = r"(?![a-z0-9])" if keyword[-1].isascii() else ""
        if re.search(left + re.escape(keyword) + right, query):
            matches.append(len(keyword))
    return max(matches, default=0) * 10 + len(matches)


def search_commands(params: CommandSearch) -> CommandSearchResult:
    version, entries = _load_catalog()
    query = _normalize_query(params.query)
    if not params.query.strip():
        matches = list(entries)
    elif query:
        ranked = sorted(
            ((_match_score(entry, query), entry) for entry in entries),
            key=lambda pair: (-pair[0], pair[1].id),
        )
        matches = [entry for score, entry in ranked if score > 0]
    else:
        matches = []

    end = params.offset + params.limit
    return CommandSearchResult(
        catalog_version=version,
        match_status="matched" if matches else "not_covered",
        items=matches[params.offset : end],
        total=len(matches),
        next_offset=end if end < len(matches) else None,
        guidance=(
            None
            if matches
            else "未找到对应条目。可换用 CLI 片段或功能名，或在目标镜像的 CLI 中用 ? 核对。"
        ),
    )
