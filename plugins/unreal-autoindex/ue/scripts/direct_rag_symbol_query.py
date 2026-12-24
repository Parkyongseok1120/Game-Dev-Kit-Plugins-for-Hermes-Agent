#!/usr/bin/env python
"""Factual symbol retrieval for the independent Direct RAG server."""

from __future__ import annotations

import difflib
import re
from pathlib import Path
from typing import Any

from direct_rag_readonly_db import connect_readonly
from direct_rag_sql import fetch_like_rows, tokenize

IDENTIFIER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
CAMEL_SPLIT_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")


def _identifier_terms(value: str) -> list[str]:
    terms: list[str] = []
    for token in IDENTIFIER_RE.findall(value):
        for part in (token, *CAMEL_SPLIT_RE.split(token)):
            if len(part) > 1 and part.casefold() not in {item.casefold() for item in terms}:
                terms.append(part)
    for token in tokenize(value):
        if token.casefold() not in {item.casefold() for item in terms}:
            terms.append(token)
    return terms[:24]


def split_target(query: str) -> tuple[str, str] | None:
    """(owner, name) of `Name`, `Owner::Name`, `Owner.Name` or `Owner->Name(...)`; None for free text."""

    parts = [part.strip() for part in re.split(r"::|->|\.", query.split("(")[0].strip().rstrip(";"))]
    if not parts or not all(IDENTIFIER_RE.fullmatch(part) for part in parts):
        return None
    return (parts[-2] if len(parts) > 1 else ""), parts[-1]


def _same_type(asked: str, known: str) -> bool:
    asked, known = asked.casefold(), known.casefold()
    return asked == known or asked == known[1:]      # `Character` is accepted for `ACharacter`


def _types_by_file(index: Path, locators: set[str], expected_generation: str | None) -> dict[str, list[tuple[str, str]]]:
    """The reflected types each file declares: a member row carries its file, not its class."""

    found: dict[str, list[tuple[str, str]]] = {}
    connection = connect_readonly(index, expected_generation=expected_generation)
    try:
        if not {"symbol_name", "symbol_kind"} <= {str(row[1]) for row in connection.execute("pragma table_info(chunks)")}:
            return found
        for locator, name, kind in connection.execute(
            f"select distinct locator, symbol_name, symbol_kind from chunks where symbol_kind in ('class','struct','interface')"
            f" and locator in ({','.join('?' for _ in locators)})",
            sorted(locators),
        ):
            # UINTERFACE rows are named UThing, the functions live in IThing
            found.setdefault(str(locator), []).append(("I" + name[1:] if kind == "interface" else str(name), str(kind)))
    finally:
        connection.close()
    return found


def _mark_owners(index: Path, owner: str, name: str, rows: list[dict[str, Any]], expected_generation: str | None) -> None:
    """Set `owner_match` (same / in_file / other) on the rows called `name`, and `qualified_name` where it is certain."""

    named = [row for row in rows if str(row.get("symbol_name") or "").casefold() == name.casefold()]
    named = [row for row in named if row.get("symbol_kind") in {"function", "property"}]
    if not named:
        return
    types = _types_by_file(index, {str(row.get("locator") or "") for row in named}, expected_generation)
    for row in named:
        # UFUNCTION is not allowed in a struct, UPROPERTY is
        owners = [item for item, kind in types.get(str(row.get("locator") or ""), [])
                  if kind != "struct" or row["symbol_kind"] == "property"]
        if len(owners) == 1:
            row["qualified_name"] = f"{owners[0]}::{row['symbol_name']}"
            row["owner_match"] = "same" if _same_type(owner, owners[0]) else "other"
        elif owners:
            row["owner_match"] = "in_file" if any(_same_type(owner, item) for item in owners) else "other"


OWNER_SCORE = {"same": 1.0, "in_file": 0.98, "": 0.96, "other": 0.95}


def _target_score(target: tuple[str, str], row: dict[str, Any]) -> float:
    owner, name = (part.casefold() for part in target)
    symbol = str(row.get("symbol_name") or "").casefold()
    if symbol == name:
        return OWNER_SCORE[str(row.get("owner_match") or "")] if owner else 1.0
    if owner and symbol == f"{owner}::{name}":
        return 1.0
    is_type = row.get("symbol_kind") in {"class", "struct", "interface", "enum"}
    return 0.97 if owner and symbol == owner and is_type else 0.0


def _similarity(query: str, row: dict[str, Any]) -> float:
    query_fold = query.casefold()
    symbol = str(row.get("symbol_name") or "")
    symbol_fold = symbol.casefold()
    if symbol_fold == query_fold:
        return 1.0
    if symbol_fold and (symbol_fold in query_fold or query_fold in symbol_fold):
        return 0.94
    ratio = difflib.SequenceMatcher(None, query_fold, symbol_fold).ratio() if symbol else 0.0
    query_parts = {part.casefold() for part in _identifier_terms(query)}
    symbol_parts = {part.casefold() for part in _identifier_terms(symbol)}
    overlap = len(query_parts & symbol_parts)
    if overlap:
        ratio = max(ratio, min(0.92, 0.45 + 0.16 * overlap))
    haystack = " ".join(
        str(row.get(name) or "") for name in ("title", "locator", "text")
    ).casefold()
    if query_fold and query_fold in haystack:
        ratio = max(ratio, 0.82)
    elif any(len(part) > 2 and part in haystack for part in query_parts):
        ratio = max(ratio, 0.64)
    return ratio


def symbol_candidates(
    index: Path,
    query: str,
    *,
    limit: int,
    projects: list[str] | None = None,
    project_roots: list[str] | None = None,
    expected_generation: str | None = None,
) -> list[dict[str, Any]]:
    terms = _identifier_terms(query) or [query]
    target = split_target(query)
    exact_names = [*(["::".join(target)] if target[0] else []), target[1], *([target[0]] if target[0] else [])] if target else []
    rows = fetch_like_rows(
        index,
        [query, *terms],
        projects=projects,
        project_roots=project_roots,
        limit=max(limit * 5, 80),
        expected_generation=expected_generation,
        exact_names=exact_names,
    )
    if target and target[0]:
        _mark_owners(index, *target, rows, expected_generation)
    scored: list[dict[str, Any]] = []
    for row in rows:
        score = _similarity(query, row)
        if target and target[0]:
            score = _target_score(target, row) or min(score, 0.94)
        if score < 0.25:
            continue
        item = dict(row)
        item["semantic_score"] = score
        item["rank_score"] = -score * 100.0
        item["resolved_mode"] = "api_lookup"
        scored.append(item)
    scored.sort(
        key=lambda row: (
            -float(row.get("semantic_score") or 0.0),
            str(row.get("symbol_name") or "").casefold(),
            str(row.get("locator") or "").casefold(),
        )
    )
    return scored[:limit]


def symbol_lookup(
    index: Path,
    query: str,
    *,
    top_k: int = 8,
    symbol_kind: str = "",
    projects: list[str] | None = None,
    project_roots: list[str] | None = None,
    expected_generation: str | None = None,
) -> list[dict[str, Any]]:
    rows = symbol_candidates(
        index,
        query,
        limit=max(top_k * 4, 32),
        projects=projects,
        project_roots=project_roots,
        expected_generation=expected_generation,
    )
    if symbol_kind:
        expected = symbol_kind.casefold()
        rows = [row for row in rows if str(row.get("symbol_kind") or "").casefold() == expected]
    return rows[:top_k]


__all__ = ["split_target", "symbol_candidates", "symbol_lookup"]
