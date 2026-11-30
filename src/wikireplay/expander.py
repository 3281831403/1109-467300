"""Template expansion over the local archive, built on mwparserfromhell.

Only plain templates, parameter defaults, the
onlyinclude/noinclude/includeonly visibility tags and the archived
template renames are honoured. An explicitly empty parameter stays
empty; a default is used only when the parameter was never passed.
Loops are not unrolled from previously kept expansions: the original
placeholder is preserved and the loop source is recorded, while the
surrounding text keeps expanding.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import mwparserfromhell
from mwparserfromhell.nodes import (
    Argument,
    Comment,
    ExternalLink,
    Heading,
    HTMLEntity,
    Tag,
    Template,
    Text,
    Wikilink,
)

MODE_VIEW = "view"
MODE_TRANSCLUDE = "transclude"


@dataclass
class Piece:
    text: str
    source_title: str
    source_version: str | None
    kind: str
    via: str


@dataclass
class LoopRecord:
    title: str
    placeholder: str
    via: str
    stack: list[str]


@dataclass
class RenderResult:
    title: str
    text: str
    pieces: list[Piece]
    loops: list[LoopRecord]
    templates_used: dict[str, str]


@dataclass
class _Frame:
    source_title: str
    source_version: str | None
    params: dict = field(default_factory=dict)


class _Context:
    def __init__(self, stack):
        self.stack = list(stack)
        self.pieces = []
        self.loops = []
        self.templates_used = {}


def _merge(pieces):
    merged = []
    for piece in pieces:
        if (
            merged
            and merged[-1].source_title == piece.source_title
            and merged[-1].source_version == piece.source_version
            and merged[-1].kind == piece.kind
            and merged[-1].via == piece.via
        ):
            merged[-1].text += piece.text
        else:
            merged.append(Piece(**vars(piece)))
    return merged


class Expander:
    def __init__(self, store, pins=None):
        self.store = store
        self.pins = {store.resolve(k): v for k, v in (pins or {}).items()}

    def render_page(self, title):
        frame = _Frame(title, None)
        ctx = _Context([title])
        via = f"页面《{title}》正文"
        text = self._expand(self.store.get_page(title), frame, MODE_VIEW, via, ctx)
        return RenderResult(title, text, _merge(ctx.pieces), ctx.loops, ctx.templates_used)

    def render_template_page(self, title, version=None):
        tpl = self.store.get_template(self.store.resolve(title), version)
        frame = _Frame(tpl.title, tpl.version)
        ctx = _Context([tpl.title])
        via = f"模板《{tpl.title}》{tpl.version} 直读"
        text = self._expand(tpl.text, frame, MODE_VIEW, via, ctx)
        return RenderResult(tpl.title, text, _merge(ctx.pieces), ctx.loops, ctx.templates_used)

    def _expand(self, text, frame, mode, via, ctx):
        code = mwparserfromhell.parse(text)
        return "".join(self._node(node, frame, mode, via, ctx) for node in code.nodes)

    def _emit(self, ctx, text, frame, via, kind=None):
        if not text:
            return
        if kind is None:
            kind = "template" if frame.source_version else "page"
        ctx.pieces.append(Piece(text, frame.source_title, frame.source_version, kind, via))

    def _node(self, node, frame, mode, via, ctx):
        if isinstance(node, Text):
            self._emit(ctx, str(node), frame, via)
            return str(node)
        if isinstance(node, Template):
            return self._template(node, frame, mode, via, ctx)
        if isinstance(node, Argument):
            return self._argument(node, frame, mode, via, ctx)
        if isinstance(node, Comment):
            return ""
        if isinstance(node, Heading):
            inner = self._expand(str(node.title), frame, mode, via, ctx).strip()
            return inner + "\n" if inner else ""
        if isinstance(node, Wikilink):
            target = node.text if node.text is not None else node.title
            return self._expand(str(target), frame, mode, via, ctx)
        if isinstance(node, ExternalLink):
            target = node.title if node.title else node.url
            return self._expand(str(target), frame, mode, via, ctx)
        if isinstance(node, HTMLEntity):
            text = node.normalize()
            self._emit(ctx, text, frame, via)
            return text
        if isinstance(node, Tag):
            return self._tag(node, frame, mode, via, ctx)
        text = str(node)
        self._emit(ctx, text, frame, via)
        return text

    def _template(self, node, frame, mode, via, ctx):
        title = self.store.resolve(str(node.name).strip())
        if title in ctx.stack:
            placeholder = str(node)
            loop_via = f"{via} → 《{title}》"
            ctx.loops.append(LoopRecord(title, placeholder, loop_via, list(ctx.stack)))
            self._emit(ctx, placeholder, frame, loop_via, kind="loop-placeholder")
            return placeholder
        if self.store.has_template(title):
            version = self.pins.get(title) or self.store.latest_version(title)
            tpl = self.store.get_template(title, version)
            ctx.templates_used[title] = version
            body, source_version = tpl.text, tpl.version
            call_via = f"{via} → 模板《{title}》{version}"
        elif self.store.has_page(title):
            body, source_version = self.store.get_page(title), None
            call_via = f"{via} → 页面《{title}》"
        else:
            placeholder = str(node)
            self._emit(ctx, placeholder, frame, f"{via} → 《{title}》", kind="missing-template")
            return placeholder
        params = {}
        for param in node.params:
            key = str(param.name).strip()
            value = str(param.value)
            params[key] = (value.strip() if param.showkey else value, frame)
        child = _Frame(title, source_version, params)
        ctx.stack.append(title)
        try:
            body = self._transcludable(body)
            return self._expand(body, child, MODE_TRANSCLUDE, call_via, ctx)
        finally:
            ctx.stack.pop()

    def _argument(self, node, frame, mode, via, ctx):
        name = str(node.name).strip()
        if name in frame.params:
            raw, writer = frame.params[name]
            param_via = f"{via} → 参数〈{name}〉（{writer.source_title} 传入）"
            return self._expand(raw, writer, mode, param_via, ctx)
        if node.default is not None:
            default_via = f"{via} → 参数〈{name}〉默认值"
            return self._expand(str(node.default), frame, mode, default_via, ctx)
        placeholder = str(node)
        self._emit(ctx, placeholder, frame, via, kind="missing-param")
        return placeholder

    def _tag(self, node, frame, mode, via, ctx):
        tag = str(node.tag).lower()
        contents = str(node.contents) if node.contents is not None else ""
        if tag == "onlyinclude":
            return self._expand(contents, frame, mode, via, ctx)
        if tag == "noinclude":
            if mode == MODE_VIEW:
                return self._expand(contents, frame, mode, via, ctx)
            return ""
        if tag == "includeonly":
            if mode == MODE_TRANSCLUDE:
                return self._expand(contents, frame, mode, via, ctx)
            return ""
        if node.contents is not None:
            return self._expand(contents, frame, mode, via, ctx)
        return str(node)

    def _transcludable(self, text):
        code = mwparserfromhell.parse(text)
        only = [
            node
            for node in code.nodes
            if isinstance(node, Tag) and str(node.tag).lower() == "onlyinclude"
        ]
        if only:
            return "".join(str(node.contents) for node in only)
        return text
