# Fidelity-preserving structural edits of flow sequences.
#
# Unlike a load/dump round trip, this module edits the *text* of an already
# parsed YAML stream.  Only character ranges covered by an explicitly
# authorized edit are touched; everything else -- comments, trailing
# whitespace, BOM, encoding, neighbouring documents -- is retained byte for
# byte.

from .error import YAMLError
from .loader import SafeLoader
from .nodes import MappingNode, SequenceNode
from .tokens import (
    AliasToken,
    AnchorToken,
    FlowEntryToken,
    FlowMappingEndToken,
    FlowMappingStartToken,
    FlowSequenceEndToken,
    FlowSequenceStartToken,
    ScalarToken,
    TagToken,
)

__all__ = [
    'FidelityEditError',
    'FidelityEditConflict',
    'Edit',
    'EditResult',
    'Location',
    'FlowMember',
    'FlowSequenceView',
    'edit_flow_sequences',
    'locate_flow_sequence',
]

# Tokens that may begin a node inside a flow collection.
_NODE_START_TOKENS = (
    FlowSequenceStartToken, FlowMappingStartToken, ScalarToken, AliasToken)


class FidelityEditError(YAMLError):
    """A fidelity edit could not be planned or applied."""


class FidelityEditConflict(FidelityEditError):
    """Two authorized edits address the same physical member.

    The conflict is reported before any output is produced, so an ambiguous
    document can never be archived as if the edit had succeeded.
    """

    def __init__(self, message, conflicts):
        super().__init__(message)
        self.conflicts = conflicts


class Location(object):
    """A member position, addressable by path and by physical position."""

    __slots__ = ('path', 'index', 'line', 'column', 'offset')

    def __init__(self, path, index, line=None, column=None, offset=None):
        self.path = None if path is None else tuple(path)
        self.index = index
        self.line = line
        self.column = column
        self.offset = offset

    @classmethod
    def from_mark(cls, path, index, mark):
        return cls(path, index, mark.line + 1, mark.column + 1, mark.index)

    def __repr__(self):
        return ('Location(path=%r, index=%r, line=%r, column=%r)'
                % (self.path, self.index, self.line, self.column))


class FlowMember(object):
    """A single member of a flow sequence, located in the original text."""

    __slots__ = ('index', 'start_mark', 'end_mark', '_text', '_node')

    def __init__(self, index, start_mark, end_mark, text, node):
        self.index = index
        self.start_mark = start_mark
        self.end_mark = end_mark
        self._text = text
        self._node = node

    @property
    def line(self):
        return self.start_mark.line + 1

    @property
    def column(self):
        return self.start_mark.column + 1

    @property
    def text(self):
        """The exact source text spanning this member (excluding its comma)."""
        return self._text

    @property
    def node(self):
        return self._node

    def value(self, Loader=SafeLoader):
        """Load just this member's text through the given loader."""
        from . import load
        return load(self._text, Loader=Loader)

    def __repr__(self):
        return ('FlowMember(index=%r, line=%r, column=%r, text=%r)'
                % (self.index, self.line, self.column, self.text))


class FlowSequenceView(object):
    """A located flow (``[ ... ]``) sequence."""

    __slots__ = ('path', 'node', 'bracket', 'members')

    def __init__(self, path, node, bracket, text):
        self.path = tuple(path)
        self.node = node
        self.bracket = bracket
        self.members = []
        for ordinal, (start_mark, end_mark) in enumerate(bracket.member_spans):
            self.members.append(FlowMember(
                ordinal, start_mark, end_mark,
                text[start_mark.index:end_mark.index],
                node.value[ordinal] if ordinal < len(node.value) else None))

    def __len__(self):
        return len(self.members)

    def __getitem__(self, ordinal):
        return self.members[ordinal]

    def __repr__(self):
        return 'FlowSequenceView(path=%r, members=%d)' % (
            self.path, len(self))


class Edit(object):
    """One authorized structural edit.

    ``op`` is one of:

    * ``'move'``   -- move member ``index`` of ``path`` into ``target`` at
      position ``target_index`` (members at/after that position shift right).
      Standalone comment/blank lines may be claimed for the moved member by
      passing their 1-based source line numbers as ``note_lines``.
    * ``'remove'`` -- delete member ``index`` of ``path``.
    * ``'insert'`` -- insert raw single-line flow YAML ``value`` (e.g.
      ``'"z"'`` or ``'{a: 1}'``) into ``path`` at position
      ``target_index``; use the sequence length to append.
    """

    __slots__ = ('op', 'path', 'index', 'target', 'target_index',
                 'value', 'note_lines', 'op_id')

    def __init__(self, op, path, index=None, *, target=None,
                 target_index=None, value=None, note_lines=(), op_id=None):
        self.op = op
        self.path = tuple(path)
        self.index = index
        self.target = None if target is None else tuple(target)
        self.target_index = target_index
        self.value = value
        self.note_lines = tuple(note_lines)
        self.op_id = op_id

    def addressed_location(self):
        """The physical member this edit primarily acts upon."""
        if self.op == 'insert':
            return None
        return (self.path, self.index)

    def __repr__(self):
        return 'Edit(%r, %r, %r, op_id=%r)' % (
            self.op, self.path, self.index, self.op_id)


class EditResult(object):
    """The edited document together with an auditable change report."""

    __slots__ = ('text', 'encoding', 'has_bom', 'locations', 'changes')

    def __init__(self, text, encoding, has_bom, locations, changes):
        self.text = text
        self.encoding = encoding
        self.has_bom = has_bom
        self.locations = locations
        self.changes = changes

    def encode(self):
        """Return the edited volume as bytes, in the original encoding/BOM."""
        return self.text.encode(self.encoding)

    def changed_char_spans(self):
        """Character ranges replaced in the original text."""
        return [(start, end) for start, end, _info in self.changes]


# ---------------------------------------------------------------------------
# Encoding: the volume keeps its original encoding and BOM.  Decoding with the
# raw codec (rather than utf-8-sig/utf-16) keeps the BOM as an ordinary
# leading character, so scanner mark indexes line up with decoded indexes.
# ---------------------------------------------------------------------------

def _decode(source):
    if isinstance(source, str):
        return source, 'utf-8', source.startswith('﻿')
    if not isinstance(source, (bytes, bytearray)):
        raise FidelityEditError(
            "source must be str or bytes, got %s" % type(source).__name__)
    raw = bytes(source)
    if raw.startswith(b'\xff\xfe'):
        return raw.decode('utf-16-le'), 'utf-16-le', True
    if raw.startswith(b'\xfe\xff'):
        return raw.decode('utf-16-be'), 'utf-16-be', True
    if raw.startswith(b'\xef\xbb\xbf'):
        return raw.decode('utf-8'), 'utf-8', True
    return raw.decode('utf-8'), 'utf-8', False


# ---------------------------------------------------------------------------
# Token-level model of the flow sequences in the stream.
# ---------------------------------------------------------------------------

class _Bracket(object):
    __slots__ = ('kind', 'start_token', 'end_token', 'value_starts',
                 'entries', 'member_spans', 'pending_start')

    def __init__(self, kind, start_token):
        self.kind = kind
        self.start_token = start_token
        self.end_token = None
        self.value_starts = []
        self.entries = []
        self.member_spans = []
        self.pending_start = None


def _scan_tokens(text):
    loader = SafeLoader(text)
    try:
        tokens = []
        while loader.check_token():
            tokens.append(loader.get_token())
        return tokens
    finally:
        loader.dispose()


def _load_nodes(text):
    loader = SafeLoader(text)
    try:
        nodes = []
        while loader.check_node():
            nodes.append(loader.get_node())
        return nodes
    finally:
        loader.dispose()


def _index_flow_sequences(tokens):
    stack = []
    sequences = []
    for token in tokens:
        if isinstance(token, (FlowSequenceStartToken, FlowMappingStartToken)):
            bracket = _Bracket(
                '[' if isinstance(token, FlowSequenceStartToken) else '{',
                token)
            if stack:
                # A leading anchor/tag belongs to the parent's member (this
                # nested collection); it must not leak into the child's own
                # members, which always begin at their own tokens.
                parent = stack[-1]
                parent.value_starts.append(
                    parent.pending_start or token.start_mark)
                parent.pending_start = None
            stack.append(bracket)
            if bracket.kind == '[':
                sequences.append(bracket)
        elif isinstance(token, (FlowSequenceEndToken, FlowMappingEndToken)):
            bracket = stack.pop()
            bracket.end_token = token
        elif isinstance(token, FlowEntryToken):
            if stack:
                stack[-1].entries.append(token)
        elif isinstance(token, (AnchorToken, TagToken)):
            if stack and stack[-1].pending_start is None:
                stack[-1].pending_start = token.start_mark
        elif isinstance(token, _NODE_START_TOKENS):
            if stack:
                parent = stack[-1]
                parent.value_starts.append(
                    parent.pending_start or token.start_mark)
                parent.pending_start = None
    for bracket in sequences:
        count = len(bracket.value_starts)
        entries = bracket.entries
        if count and not (count - 1 <= len(entries) <= count):
            raise FidelityEditError(
                "unexpected flow entry layout at line %d"
                % (bracket.start_token.start_mark.line + 1))
        spans = []
        for ordinal in range(count):
            start = bracket.value_starts[ordinal]
            end = (entries[ordinal].start_mark
                   if ordinal < len(entries)
                   else bracket.end_token.start_mark)
            spans.append((start, end))
        bracket.member_spans = spans
    return sequences


def _node_key(node):
    loader = SafeLoader('')
    try:
        return loader.construct_object(node, deep=True)
    finally:
        loader.dispose()


def _resolve_path(roots, path):
    if not path or not isinstance(path[0], int):
        raise FidelityEditError(
            "path %r must start with a document index (int)" % (path,))
    doc_index = path[0]
    if not 0 <= doc_index < len(roots):
        raise FidelityEditError("document %d not found" % doc_index)
    node = roots[doc_index]
    for step in path[1:]:
        if isinstance(node, MappingNode):
            matched = None
            for key_node, value_node in node.value:
                if _node_key(key_node) == step:
                    matched = value_node
                    break
            if matched is None:
                raise FidelityEditError(
                    "key %r not found along path %r" % (step, path))
            node = matched
        elif isinstance(node, SequenceNode):
            if not isinstance(step, int) or not 0 <= step < len(node.value):
                raise FidelityEditError(
                    "sequence index %r invalid along path %r" % (step, path))
            node = node.value[step]
        else:
            raise FidelityEditError(
                "cannot descend into %r at path %r" % (step, path))
    return node


def _build_model(text):
    try:
        tokens = _scan_tokens(text)
        roots = _load_nodes(text)
    except YAMLError as exc:
        raise FidelityEditError(
            "source volume is not valid YAML: %s" % exc) from exc
    brackets = _index_flow_sequences(tokens)
    return roots, brackets


def _locate(text, path, roots, brackets):
    node = _resolve_path(roots, path)
    if not isinstance(node, SequenceNode) or not node.flow_style:
        raise FidelityEditError(
            "path %r does not address a flow sequence" % (path,))
    # The node's start mark may point at a leading anchor/tag rather than the
    # opening '[', so match the earliest sequence bracket inside the node's
    # span (nested brackets always start later).
    lo, hi = node.start_mark.index, node.end_mark.index
    candidates = [bracket for bracket in brackets
                  if lo <= bracket.start_token.start_mark.index < hi]
    if not candidates:
        raise FidelityEditError(
            "could not locate tokens for flow sequence at %r" % (path,))
    bracket = min(candidates,
                  key=lambda item: item.start_token.start_mark.index)
    return FlowSequenceView(path, node, bracket, text)


def locate_flow_sequence(source, path):
    """Locate the flow sequence at ``path`` without modifying the volume.

    ``path`` starts with the 0-based document index, followed by mapping keys
    and block-sequence indexes, e.g. ``(0, 'archive', 'source')``.
    """
    text, _encoding, _bom = _decode(source)
    roots, brackets = _build_model(text)
    return _locate(text, path, roots, brackets)


# ---------------------------------------------------------------------------
# Line helpers.
# ---------------------------------------------------------------------------

def _line_start(text, pos):
    return text.rfind('\n', 0, pos) + 1


def _line_end_inclusive(text, pos):
    """End of the physical line containing ``pos``, including its newline."""
    nl = text.find('\n', pos)
    return len(text) if nl == -1 else nl + 1


def _line_body_end(text, pos):
    """End of the physical line containing ``pos``, excluding the newline."""
    nl = text.find('\n', pos)
    return len(text) if nl == -1 else nl


def _line_start_by_number(text, line_idx):
    pos = 0
    for _ in range(line_idx):
        nl = text.find('\n', pos)
        if nl == -1:
            raise FidelityEditError("line %d not found" % (line_idx + 1))
        pos = nl + 1
    return pos


def _is_standalone_line(text, line_start, line_end):
    body = text[line_start:line_end].strip()
    return body == '' or body.startswith('#')


def _reindent_block(block, anchor_column, first_line_continues):
    """Reindent a carried block to ``anchor_column``.

    ``first_line_continues`` means the block's first line continues an
    existing physical line (a single-line member inserted mid-line), so it is
    not given a leading indentation.  Every other line -- including carried
    note lines that start a fresh physical line -- is anchored normally.
    """
    lines = block.splitlines(keepends=True)
    base = len(lines[0]) - len(lines[0].lstrip(' '))
    delta = anchor_column - base
    rebuilt = []
    for ordinal, line in enumerate(lines):
        if line.strip() == '':
            rebuilt.append(line)
            continue
        indent = len(line) - len(line.lstrip(' '))
        if ordinal == 0 and first_line_continues:
            rebuilt.append(line.lstrip(' '))
        else:
            rebuilt.append(
                ' ' * max(0, indent + delta) + line.lstrip(' '))
    return ''.join(rebuilt)


# ---------------------------------------------------------------------------
# Planning: edits become concrete (delete spans, insert events) on one shared
# snapshot of the original text, then conflict-checked before anything is
# emitted.
# ---------------------------------------------------------------------------

class _Plan(object):
    def __init__(self):
        self.deletes = []       # (start, end, edit)
        self.inserts = []       # (pos, text, edit)
        self.records = {}       # op_id -> report record
        self.claims = []        # (path, ordinal, edit)


def _claim(plan, view, ordinal, edit):
    plan.claims.append(
        (view.path, ordinal, view.members[ordinal].start_mark, edit))


def _entry_after(view, ordinal):
    entries = view.bracket.entries
    return entries[ordinal] if ordinal < len(entries) else None


def _entry_before(view, ordinal):
    entries = view.bracket.entries
    if ordinal >= 1 and ordinal - 1 < len(entries):
        return entries[ordinal - 1]
    return None


def _claimed_note_start(text, member, note_lines):
    """Validate standalone note lines and return their earliest start."""
    if not note_lines:
        return None
    member_line_start = _line_start(text, member.start_mark.index)
    starts = sorted(_line_start_by_number(text, n - 1) for n in note_lines)
    if starts[-1] >= member_line_start:
        raise FidelityEditError(
            "note lines %s must sit above the member at line %d"
            % (list(note_lines), member.line))
    for line_start in starts:
        line_end = _line_body_end(text, line_start)
        if not _is_standalone_line(text, line_start, line_end):
            raise FidelityEditError(
                "line %d is not a standalone comment/blank line"
                % (text.count('\n', 0, line_start) + 1))
    # The whole run from the first claimed line up to the member must consist
    # of standalone lines, so a note can never be torn off a neighbour.
    for raw_line in text[starts[0]:member_line_start].split('\n')[:-1]:
        if raw_line.strip() and not raw_line.lstrip().startswith('#'):
            raise FidelityEditError(
                "note lines %s are not contiguous with the member at line %d"
                % (list(note_lines), member.line))
    return starts[0]


def _insert_position(view, target_index):
    if not 0 <= target_index <= len(view):
        raise FidelityEditError(
            "target_index %d out of range for sequence of length %d"
            % (target_index, len(view)))
    if target_index < len(view):
        return view.members[target_index].start_mark.index
    return view.bracket.end_token.start_mark.index


def _at_line_start(text, pos):
    if pos == 0 or text[pos - 1] == '\n':
        return True
    return text[_line_start(text, pos):pos].strip() == ''


def _comma_tail_end(text, entry):
    """Locate the end of the region governed by a member's own comma.

    Returns ``(end, ends_line, has_comment)``.  By convention a comment that
    follows a flow member's comma on the same physical line still belongs to
    that member, so it is carried/deleted with it; the same applies when the
    comma ends its line.  Content other than whitespace/comment (the next
    member starting on the same line) stops the span at the comma.
    """
    comma_end = entry.end_mark.index
    body_end = _line_body_end(text, comma_end)
    tail = text[comma_end:body_end]
    stripped = tail.lstrip()
    if stripped == '' or stripped.startswith('#'):
        return (_line_end_inclusive(text, comma_end),
                True, stripped.startswith('#'))
    return comma_end, False, False


def _last_member_comment(text, member, bracket_end_index):
    """Trailing line comment of a comma-less last member, if any.

    Returns the fragment starting at the member end through the comment
    (bounded by the closing bracket), or ``None``.
    """
    limit = min(_line_body_end(text, member.end_mark.index),
                bracket_end_index)
    tail = text[member.end_mark.index:limit]
    stripped = tail.lstrip()
    if stripped.startswith('#'):
        return tail
    return None


def _plan_move(plan, text, edit, source, target):
    if source.path == target.path:
        raise FidelityEditError(
            "moving within one flow sequence is not supported; split into "
            "remove and insert (op_id=%r)" % edit.op_id)
    member = source.members[edit.index]
    _claim(plan, source, edit.index, edit)
    note_start = _claimed_note_start(text, member, edit.note_lines)
    capture_start = min(
        [member.start_mark.index] +
        ([note_start] if note_start is not None else []))

    entry = _entry_after(source, edit.index)
    own_comment = None
    if entry is None:
        # Last member, no trailing comma: capture member text only; the
        # separating comma is synthesized at the destination.
        capture_end = member.end_mark.index
        raw_tail = _last_member_comment(
            text, member, source.bracket.end_token.start_mark.index)
        if raw_tail is not None:
            own_comment = raw_tail.strip()
    else:
        capture_end, _ends_line, has_comment = _comma_tail_end(text, entry)
        if has_comment:
            hash_pos = text.find('#', entry.end_mark.index, capture_end)
            own_comment = text[hash_pos:_line_body_end(text, hash_pos)]
    block = text[capture_start:capture_end]

    pos = _insert_position(target, edit.target_index)
    if target.members:
        anchor_column = target.members[0].start_mark.column
    else:
        anchor_column = target.bracket.end_token.start_mark.column
    line_start = _at_line_start(text, pos)
    multiline = '\n' in block
    prefix = ''

    # A mid-line, multi-line insertion takes over the horizontal whitespace
    # separating the predecessor from the next member (part of the authorized
    # insertion zone) and starts a fresh line, so no trailing whitespace is
    # left behind and every carried line -- including note lines -- gets the
    # target indentation.
    if multiline and not line_start:
        ws_start = pos
        while ws_start > 0 and text[ws_start - 1] in ' \t':
            ws_start -= 1
        if ws_start < pos:
            plan.deletes.append((ws_start, pos, edit))
            pos = ws_start
        line_start = True
        prefix = '\n'

    # The block's first line continues an existing physical line only when it
    # is a single-line member placed mid-line; otherwise it sits at the start
    # of a (possibly newly introduced) physical line.
    first_line_continues = (not line_start) and (not multiline)
    indented = _reindent_block(block, anchor_column, first_line_continues)
    body = prefix + indented

    at_end = edit.target_index == len(target)
    target_trailing_comma = (
        len(target) > 0 and len(target.bracket.entries) == len(target))
    suffix = (' ' + own_comment) if own_comment else ''

    if len(target) == 0:
        # Sole member of an empty sequence: no separator is required.
        insertion = body.rstrip('\n') + suffix
    elif entry is not None:
        # The carried block already contains the member's own comma.
        if block.endswith('\n'):
            # Re-indent the untouched member that begins the next line.
            insertion = body + ' ' * anchor_column
        else:
            insertion = body + ' '
    elif not at_end:
        # Members follow at the destination: supply a trailing comma.
        insertion = body + ', ' + suffix
    elif target_trailing_comma:
        # The predecessor already ended with a comma.
        insertion = body + suffix
    else:
        # Appending and the predecessor has no comma: lead with the
        # separator so the new member joins the existing list.
        insertion = (',' + body + suffix) if multiline \
            else (', ' + body + suffix)

    plan.inserts.append((pos, insertion, edit))

    if entry is None:
        # Remove the separator that introduced this (last) member as well.
        prev = _entry_before(source, edit.index)
        delete_start = (prev.start_mark.index if prev is not None
                        else source.bracket.start_token.end_mark.index)
        delete_end = source.bracket.end_token.start_mark.index
    else:
        delete_start, delete_end = capture_start, capture_end
    plan.deletes.append((delete_start, delete_end, edit))

    plan.records[edit.op_id] = {
        'op': 'move',
        'source': Location.from_mark(source.path, edit.index,
                                     member.start_mark),
        'target_path': target.path,
        'target_index': edit.target_index,
        'insert_pos': pos,
    }


def _plan_remove(plan, text, edit, view):
    member = view.members[edit.index]
    _claim(plan, view, edit.index, edit)
    note_start = _claimed_note_start(text, member, edit.note_lines)
    entry = _entry_after(view, edit.index)
    if entry is None:
        prev = _entry_before(view, edit.index)
        fallback = (prev.start_mark.index if prev is not None
                    else view.bracket.start_token.end_mark.index)
        start = min([member.start_mark.index] +
                    ([note_start] if note_start is not None else [fallback]))
        end = view.bracket.end_token.start_mark.index
    else:
        # The comma's same-line comment belongs to this member by
        # convention, so the span runs through the physical line whenever
        # only whitespace/comment follows the comma.
        end, _ends_line, _has_comment = _comma_tail_end(text, entry)
        start = min([member.start_mark.index] +
                    ([note_start] if note_start is not None else []))
    plan.deletes.append((start, end, edit))
    plan.records[edit.op_id] = {
        'op': 'remove',
        'source': Location.from_mark(view.path, edit.index,
                                     member.start_mark),
    }


def _plan_insert(plan, text, edit, view):
    if edit.value is None or not isinstance(edit.value, str):
        raise FidelityEditError(
            "insert edit %r requires a string 'value'" % edit.op_id)
    if '\n' in edit.value:
        raise FidelityEditError(
            "inserted value must be single-line flow YAML (op_id=%r)"
            % edit.op_id)
    from . import compose
    try:
        node = compose(edit.value)
    except YAMLError as exc:
        raise FidelityEditError(
            "inserted value %r is not valid YAML (%s)"
            % (edit.value, exc)) from exc
    if node is None:
        raise FidelityEditError(
            "inserted value %r is not valid YAML" % edit.value)

    pos = _insert_position(view, edit.target_index)
    if len(view) == 0:
        insertion = edit.value
    elif edit.target_index < len(view):
        insertion = edit.value + ', '
    else:
        trailing_comma = (len(view.bracket.entries) == len(view))
        insertion = (' ' + edit.value) if trailing_comma \
            else (', ' + edit.value)
    plan.inserts.append((pos, insertion, edit))
    plan.records[edit.op_id] = {
        'op': 'insert',
        'target_path': view.path,
        'target_index': edit.target_index,
        'insert_pos': pos,
    }


def _check_conflicts(plan, text):
    seen = {}
    conflicts = []
    for path, ordinal, mark, edit in plan.claims:
        key = (path, ordinal)
        if key in seen:
            conflicts.append({
                'location': Location.from_mark(path, ordinal, mark),
                'edit_ids': [seen[key].op_id, edit.op_id],
            })
        else:
            seen[key] = edit
    insert_seen = {}
    for _pos, _inserted, edit in plan.inserts:
        record = plan.records[edit.op_id]
        if record['op'] != 'insert':
            continue
        key = (record['target_path'], record['target_index'])
        if key in insert_seen:
            line, column = _output_location(text, record['insert_pos'])
            conflicts.append({
                'location': Location(key[0], key[1], line, column),
                'edit_ids': [insert_seen[key], edit.op_id],
            })
        else:
            insert_seen[key] = edit.op_id
    if conflicts:
        ids = sorted({cid for c in conflicts for cid in c['edit_ids']})
        raise FidelityEditConflict(
            "conflicting authorized edits %s address the same physical "
            "member; no output produced" % ', '.join(map(str, ids)),
            conflicts)


def _apply(text, plan):
    # Collapse every planned event onto replacement spans keyed by their
    # original-text range.  Co-located events (an absorbed whitespace delete
    # plus the insertion that follows it) merge into one replacement.
    replacements = {}
    order = []

    def record(start, end, replacement, op_id):
        key = (start, end)
        if key not in replacements:
            replacements[key] = []
            order.append(key)
        replacements[key].append((op_id, replacement))

    for start, end, edit in plan.deletes:
        record(start, end, '', edit.op_id)
    for pos, inserted, edit in plan.inserts:
        record(pos, pos, inserted, edit.op_id)
    order.sort()

    out = []
    cursor = 0
    changes = []
    for start, end in order:
        if start < cursor:
            raise FidelityEditError(
                "an edit overlaps an already authorized region")
        out.append(text[cursor:start])
        replacement = ''.join(part for _op, part in replacements[(start, end)])
        output_start = sum(len(part) for part in out)
        out.append(replacement)
        if start != end or replacement:
            changes.append((start, end, {
                'op_ids': [op for op, _part in replacements[(start, end)]],
                'original_span': (start, end),
                'output_span': (output_start, output_start + len(replacement)),
            }))
        cursor = end
    out.append(text[cursor:])
    return ''.join(out), changes


def _output_location(new_text, offset):
    line = new_text.count('\n', 0, offset) + 1
    column = offset - new_text.rfind('\n', 0, offset)
    return line, column


def edit_flow_sequences(source, edits):
    """Apply a batch of authorized edits to one original YAML volume.

    ``source`` is the original document as ``str`` or ``bytes`` (UTF-16LE/BE
    with BOM and UTF-8 with/without BOM are recognized and preserved).
    ``edits`` is a list of :class:`Edit` objects interpreted against the same
    snapshot.  Returns an :class:`EditResult`; on a conflict it raises
    :class:`FidelityEditConflict` without producing a result.
    """
    if not edits:
        raise FidelityEditError("no edits supplied")

    text, encoding, has_bom = _decode(source)
    roots, brackets = _build_model(text)

    plan = _Plan()
    for ordinal, edit in enumerate(edits):
        if edit.op_id is None:
            edit.op_id = 'edit-%d' % (ordinal + 1)
        if edit.op == 'move':
            if edit.index is None or edit.target is None \
                    or edit.target_index is None:
                raise FidelityEditError(
                    "move edit %r needs index, target and target_index"
                    % edit.op_id)
            source_view = _locate(text, edit.path, roots, brackets)
            target_view = _locate(text, edit.target, roots, brackets)
            if not 0 <= edit.index < len(source_view):
                raise FidelityEditError(
                    "move source index %d out of range (op_id=%r)"
                    % (edit.index, edit.op_id))
            if not 0 <= edit.target_index <= len(target_view):
                raise FidelityEditError(
                    "move target_index %d out of range (op_id=%r)"
                    % (edit.target_index, edit.op_id))
            _plan_move(plan, text, edit, source_view, target_view)
        elif edit.op == 'remove':
            if edit.index is None:
                raise FidelityEditError(
                    "remove edit %r needs an index" % edit.op_id)
            view = _locate(text, edit.path, roots, brackets)
            if not 0 <= edit.index < len(view):
                raise FidelityEditError(
                    "remove index %d out of range (op_id=%r)"
                    % (edit.index, edit.op_id))
            _plan_remove(plan, text, edit, view)
        elif edit.op == 'insert':
            if edit.target_index is None:
                raise FidelityEditError(
                    "insert edit %r needs target_index" % edit.op_id)
            view = _locate(text, edit.path, roots, brackets)
            _plan_insert(plan, text, edit, view)
        else:
            raise FidelityEditError(
                "unknown edit op %r (op_id=%r)" % (edit.op, edit.op_id))

    _check_conflicts(plan, text)
    new_text, changes = _apply(text, plan)

    # Re-parse the edited text so every reported destination points at the
    # real mark of the resulting member, not at the start of an inserted
    # block (which may begin with carried note lines).
    new_roots, _new_brackets = _build_model(new_text)
    locations = {}
    for op_id, record in plan.records.items():
        if record['op'] == 'remove':
            locations[op_id] = {
                'op': 'remove', 'source': record['source']}
            continue
        target_path = record['target_path']
        target_index = record['target_index']
        target_node = _resolve_path(new_roots, target_path)
        if not isinstance(target_node, SequenceNode) \
                or target_index >= len(target_node.value):
            raise FidelityEditError(
                "edited member for %r could not be re-located" % op_id)
        member_mark = target_node.value[target_index].start_mark
        locations[op_id] = {
            'op': record['op'],
            'destination': Location.from_mark(
                target_path, target_index, member_mark),
        }
        if record['op'] == 'move':
            locations[op_id]['source'] = record['source']

    return EditResult(new_text, encoding, has_bom, locations, changes)
