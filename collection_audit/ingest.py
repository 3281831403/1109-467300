"""Load saved Crossref ``works`` responses and merge them into work states.

Input layout accepted by :func:`load_corpus`:

* a JSON file that is a raw Crossref envelope
  (``{"status": "ok", "message": {...}}``) for one work, or a list envelope
  whose ``message.items`` contains many works;
* a saved-response bundle ``{"request": {"select": [...]},
  "response": <Crossref envelope>, "withdrawal": {...}}``;
* a raw work message (an object carrying ``DOI``);
* directories are scanned recursively for ``*.json``.

A sibling ``<file>.meta.json`` or ``<file>.request.json`` may supply request
metadata such as ``select``.

Versioning uses the Crossref ``deposited`` timestamp of each work message
(``deposited.timestamp`` milliseconds, falling back to ``date-time``).  For
each DOI snapshots are applied from older deposit to newer.  Date fields are
merged at field level: a date declaration present in a newer response
replaces that form's evidence; a field absent from a partial ``select``
response (the online/print date was not requested) keeps the earlier
evidence.  An explicit withdrawal declaration is terminal and removes the
work from the three lists.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .classify import FORM_FIELDS, FormEvidence, WithdrawalDeclaration, WorkState
from .dates import DateExpressionError, deposit_version_ms, parse_crossref_date


@dataclass
class SnapshotSource:
    """Provenance of one saved response file."""

    path: str
    select: tuple[str, ...] | None
    file_order: int
    note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "select": list(self.select) if self.select is not None else None,
            "note": self.note,
        }


@dataclass
class WorkContribution:
    """One DOI's slice of one saved response."""

    doi: str
    message: dict[str, Any]
    source: SnapshotSource
    deposit_ms: int | None
    withdrawal: dict[str, Any] | None = None


@dataclass
class Corpus:
    states: dict[str, WorkState] = field(default_factory=dict)
    sources: list[SnapshotSource] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _sidecar_meta(path: Path) -> dict[str, Any]:
    for candidate in (
        Path(str(path) + ".meta.json"),
        path.with_name(path.stem + ".request.json"),
    ):
        if candidate.is_file():
            try:
                data = _read_json(candidate)
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(data, dict):
                return data
    return {}


def _normalize_select(value: Any) -> tuple[str, ...] | None:
    if value is None:
        return None
    if isinstance(value, str):
        return tuple(part.strip() for part in value.split(",") if part.strip())
    if isinstance(value, (list, tuple)):
        return tuple(str(part) for part in value)
    return None


def _extract_withdrawal(
    message: dict[str, Any], bundle: dict[str, Any]
) -> dict[str, Any] | None:
    """Find an explicit withdrawal declaration in message or bundle."""

    for candidate in (message.get("withdrawal"), bundle.get("withdrawal")):
        if isinstance(candidate, dict) and candidate:
            return candidate
        if isinstance(candidate, str) and candidate.strip():
            return {"statement": candidate.strip()}
    if message.get("withdrawn") is True or bundle.get("withdrawn") is True:
        return {"statement": "应答明确标记 withdrawn=true"}
    withdrawn = message.get("withdrawn")
    if isinstance(withdrawn, dict) and withdrawn:
        return withdrawn
    if isinstance(withdrawn, str) and withdrawn.strip():
        return {"statement": withdrawn.strip()}
    return None


def _unwrap(data: Any, path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(envelope, bundle_meta)`` from any accepted JSON shape."""

    meta = _sidecar_meta(path)

    if isinstance(data, dict) and isinstance(data.get("response"), dict):
        bundle = dict(meta)
        request = data.get("request")
        if isinstance(request, dict):
            bundle.setdefault("request", request)
        for key in ("withdrawal", "withdrawn", "saved_at", "note"):
            if key in data:
                bundle.setdefault(key, data[key])
        return data["response"], bundle

    if isinstance(data, dict) and isinstance(data.get("message"), dict):
        return data, dict(meta)

    if isinstance(data, dict) and "DOI" in data:
        envelope = {"status": "ok", "message-type": "work", "message": data}
        return envelope, dict(meta)

    raise ValueError(f"{path}: unrecognised Crossref works response shape")


def _messages(envelope: dict[str, Any]) -> list[dict[str, Any]]:
    message = envelope.get("message")
    if not isinstance(message, dict):
        return []
    items = message.get("items")
    if isinstance(items, list):
        return [item for item in items if isinstance(item, dict)]
    return [message]


def collect_files(inputs: Iterable[str | Path]) -> list[Path]:
    files: list[Path] = []
    for raw in inputs:
        path = Path(raw)
        if path.is_dir():
            files.extend(
                candidate
                for candidate in sorted(path.rglob("*.json"))
                if candidate.is_file()
                and not candidate.name.endswith(".meta.json")
                and not candidate.name.endswith(".request.json")
            )
        elif path.is_file():
            files.append(path)
        else:
            raise FileNotFoundError(f"input path does not exist: {path}")
    unique = {path.resolve(): path for path in files}
    return [unique[key] for key in sorted(unique)]


def _merge_doi(doi: str, items: list[WorkContribution], errors: list[str]) -> WorkState:
    """Apply version-ordered field-level merge for one DOI."""

    state = WorkState(doi=doi)
    for item in items:
        state.snapshot_sources.append(item.source.to_dict())
        titles = item.message.get("title")
        # Contributions are applied oldest deposit first; the newest
        # response's title is the current display title.
        if isinstance(titles, list) and titles:
            state.titles = [str(title) for title in titles if title]

        if item.withdrawal is not None:
            declaration = item.withdrawal
            reason = declaration.get("reason")
            state.withdrawal = WithdrawalDeclaration(
                source=item.source.path,
                deposit_ms=item.deposit_ms,
                statement=str(declaration.get("statement") or "明确声明撤回"),
                reason=reason if isinstance(reason, str) and reason else None,
            )
            continue

        for form, field_name in FORM_FIELDS.items():
            try:
                expression = parse_crossref_date(
                    item.message.get(field_name), field=field_name
                )
            except DateExpressionError as exc:
                errors.append(f"{item.source.path} {doi} {field_name}: {exc}")
                continue

            if expression is not None:
                state.forms[form] = FormEvidence(
                    form=form,
                    field_name=field_name,
                    expression=expression,
                    source=item.source.path,
                    deposit_ms=item.deposit_ms,
                    select_requested=(
                        item.source.select is None or field_name in item.source.select
                    ),
                    inherited=False,
                )
                continue

            if field_name not in item.message and form in state.forms:
                previous = state.forms[form]
                # A partial select response that did not request the date
                # field must reuse the original evidence.  A full response
                # that simply omits the field likewise leaves the earlier
                # declaration on record; absence is never a withdrawal.
                if item.source.select is not None and (
                    field_name not in item.source.select
                ):
                    state.forms[form] = FormEvidence(
                        form=form,
                        field_name=field_name,
                        expression=previous.expression,
                        source=previous.source,
                        deposit_ms=previous.deposit_ms,
                        select_requested=False,
                        inherited=True,
                    )
    return state


def load_corpus(inputs: Iterable[str | Path]) -> Corpus:
    """Load all saved responses under ``inputs`` and merge by DOI."""

    corpus = Corpus()
    contributions: list[WorkContribution] = []
    files = collect_files(inputs)

    for order, path in enumerate(files):
        display = str(path)
        try:
            data = _read_json(path)
            envelope, bundle = _unwrap(data, path)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            corpus.errors.append(f"{display}: {exc}")
            continue

        request_meta = bundle.get("request") if isinstance(bundle, dict) else None
        select_value = (
            request_meta.get("select") if isinstance(request_meta, dict) else None
        )
        if select_value is None and isinstance(bundle, dict):
            select_value = bundle.get("select")
        select = _normalize_select(select_value)

        source = SnapshotSource(
            path=display,
            select=select,
            file_order=order,
            note=bundle.get("note") if isinstance(bundle, dict) else None,
        )
        corpus.sources.append(source)

        for message in _messages(envelope):
            doi = message.get("DOI")
            if not isinstance(doi, str) or not doi:
                corpus.errors.append(f"{display}: work message without DOI skipped")
                continue
            contributions.append(
                WorkContribution(
                    doi=doi,
                    message=message,
                    source=source,
                    deposit_ms=deposit_version_ms(message.get("deposited")),
                    withdrawal=_extract_withdrawal(message, bundle),
                )
            )

    by_doi: dict[str, list[WorkContribution]] = {}
    for contribution in contributions:
        by_doi.setdefault(contribution.doi, []).append(contribution)

    for doi, items in by_doi.items():
        items.sort(
            key=lambda item: (
                item.deposit_ms is None,
                item.deposit_ms if item.deposit_ms is not None else 0,
                item.source.file_order,
            )
        )
        corpus.states[doi] = _merge_doi(doi, items, corpus.errors)

    return corpus
