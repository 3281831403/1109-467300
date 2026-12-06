from __future__ import unicode_literals

import argparse
import json
import os
import sys

from collections import OrderedDict as od
from dataclasses import dataclass


ALLOWED = "allowed"
BLOCKED = "blocked"
PENDING = "pending"


class PrecheckInputError(ValueError):
    pass


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    raw: str
    start: int
    end: int
    line: int
    col: int

    @property
    def significant(self):
        return self.kind != "comment"


@dataclass(frozen=True)
class ObjectRef:
    schema: str = None
    name: str = ""
    kind: str = None
    column: str = None
    arguments: str = None

    def identity(self):
        base = self.name
        if self.schema:
            base = "{}.{}".format(self.schema, base)
        if self.arguments:
            base = "{}{}".format(base, self.arguments)
        if self.column:
            base = "{}.{}".format(base, self.column)
        return base

    def as_dict(self):
        d = od()
        d["schema"] = self.schema
        d["name"] = self.name
        d["kind"] = self.kind
        if self.column:
            d["column"] = self.column
        if self.arguments:
            d["arguments"] = self.arguments
        return d


@dataclass(frozen=True)
class StatementRef:
    index: int
    line: int
    col: int
    text: str
    file: str = None

    def as_dict(self):
        d = od()
        d["index"] = self.index
        d["line"] = self.line
        d["column"] = self.col
        d["text"] = self.text
        if self.file:
            d["file"] = self.file
        return d


@dataclass
class Action:
    operation: str
    object: ObjectRef
    statement: StatementRef
    cascade: bool = False
    reason: str = ""
    via: ObjectRef = None
    dependents: tuple = ()

    def as_dict(self):
        d = od()
        d["operation"] = self.operation
        d["object"] = self.object.as_dict()
        d["statement"] = self.statement.as_dict()
        if self.cascade:
            d["cascade"] = True
        if self.via:
            d["via"] = self.via.as_dict()
        if self.reason:
            d["reason"] = self.reason
        return d


@dataclass
class Finding:
    status: str
    code: str
    object: ObjectRef
    statement: StatementRef
    reason: str
    via: ObjectRef = None

    def as_dict(self):
        d = od()
        d["status"] = self.status
        d["code"] = self.code
        d["object"] = self.object.as_dict()
        d["statement"] = self.statement.as_dict()
        if self.via:
            d["via"] = self.via.as_dict()
        d["reason"] = self.reason
        return d


def _advance(text, i, line, col):
    if text[i] == "\n":
        return line + 1, 1
    return line, col + 1


def _is_word_char(c):
    return c.isalnum() or c in "_$"


def _dollar_tag_at(sql, i):
    n = len(sql)
    if sql[i] != "$":
        return None
    j = i + 1
    if j < n and sql[j] == "$":
        return "$$", j + 1
    if j >= n:
        return None
    if not (sql[j].isalpha() or sql[j] == "_"):
        return None
    while j < n and (_is_word_char(sql[j]) and sql[j] != "$"):
        j += 1
    if j < n and sql[j] == "$":
        tag = sql[i : j + 1]
        return tag, j + 1
    return None


def tokenize(sql):
    """Tokenize PostgreSQL text without executing or connecting anywhere.

    Comments, quoted identifiers, ordinary strings and dollar-quoted bodies
    are kept as distinct tokens so that their contents can never be mistaken
    for SQL syntax.
    """
    tokens = []
    i = 0
    n = len(sql)
    line = 1
    col = 1

    while i < n:
        c = sql[i]

        if c in " \t\r\n\f\v":
            line, col = _advance(sql, i, line, col)
            i += 1
            continue

        if c == "-" and i + 1 < n and sql[i + 1] == "-":
            start, sline, scol = i, line, col
            i += 2
            line, col = _advance(sql, i - 2, line, col)
            line, col = _advance(sql, i - 1, line, col)
            while i < n and sql[i] != "\n":
                line, col = _advance(sql, i, line, col)
                i += 1
            tokens.append(
                Token("comment", sql[start:i], sql[start:i], start, i, sline, scol)
            )
            continue

        if c == "/" and i + 1 < n and sql[i + 1] == "*":
            start, sline, scol = i, line, col
            depth = 0
            while i < n:
                if sql[i] == "/" and i + 1 < n and sql[i + 1] == "*":
                    depth += 1
                    line, col = _advance(sql, i, line, col)
                    line, col = _advance(sql, i + 1, line, col)
                    i += 2
                    continue
                if sql[i] == "*" and i + 1 < n and sql[i + 1] == "/":
                    depth -= 1
                    line, col = _advance(sql, i, line, col)
                    line, col = _advance(sql, i + 1, line, col)
                    i += 2
                    if depth == 0:
                        break
                    continue
                line, col = _advance(sql, i, line, col)
                i += 1
            tokens.append(
                Token("comment", sql[start:i], sql[start:i], start, i, sline, scol)
            )
            continue

        if c == "'":
            start, sline, scol = i, line, col
            escapes = False
            if tokens:
                prev = tokens[-1]
                if (
                    prev.kind == "word"
                    and prev.value.lower() == "e"
                    and prev.end == i
                ):
                    escapes = True
            i += 1
            line, col = _advance(sql, start, line, col)
            while i < n:
                if sql[i] == "\\" and escapes:
                    line, col = _advance(sql, i, line, col)
                    i += 1
                    if i < n:
                        line, col = _advance(sql, i, line, col)
                        i += 1
                    continue
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        line, col = _advance(sql, i, line, col)
                        line, col = _advance(sql, i + 1, line, col)
                        i += 2
                        continue
                    line, col = _advance(sql, i, line, col)
                    i += 1
                    break
                line, col = _advance(sql, i, line, col)
                i += 1
            tokens.append(
                Token("string", sql[start:i], sql[start:i], start, i, sline, scol)
            )
            continue

        if c == '"':
            start, sline, scol = i, line, col
            i += 1
            line, col = _advance(sql, start, line, col)
            while i < n:
                if sql[i] == '"':
                    if i + 1 < n and sql[i + 1] == '"':
                        line, col = _advance(sql, i, line, col)
                        line, col = _advance(sql, i + 1, line, col)
                        i += 2
                        continue
                    line, col = _advance(sql, i, line, col)
                    i += 1
                    break
                line, col = _advance(sql, i, line, col)
                i += 1
            tokens.append(
                Token("qident", sql[start:i], sql[start:i], start, i, sline, scol)
            )
            continue

        if c == "$":
            tag = _dollar_tag_at(sql, i)
            if tag:
                opener, body_start = tag
                start, sline, scol = i, line, col
                close_at = sql.find(opener, body_start)
                if close_at == -1:
                    body_end = n
                else:
                    body_end = close_at + len(opener)
                while i < body_end:
                    line, col = _advance(sql, i, line, col)
                    i += 1
                tokens.append(
                    Token(
                        "dollar",
                        sql[body_start:close_at if close_at != -1 else n],
                        sql[start:i],
                        start,
                        i,
                        sline,
                        scol,
                    )
                )
                continue

        if c == ";":
            tokens.append(Token("punct", c, c, i, i + 1, line, col))
            line, col = _advance(sql, i, line, col)
            i += 1
            continue

        if _is_word_char(c):
            start, sline, scol = i, line, col
            while i < n and _is_word_char(sql[i]):
                line, col = _advance(sql, i, line, col)
                i += 1
            tokens.append(Token("word", sql[start:i], sql[start:i], start, i, sline, scol))
            continue

        tokens.append(Token("punct", c, c, i, i + 1, line, col))
        line, col = _advance(sql, i, line, col)
        i += 1

    return tokens


def _split_tokens(tokens, separator=","):
    """Split significant tokens on a top-level separator."""
    groups = []
    current = []
    depth = 0
    for tok in tokens:
        if not tok.significant:
            continue
        if tok.kind == "punct":
            if tok.value in "([":
                depth += 1
            elif tok.value in ")]":
                depth = max(0, depth - 1)
            elif tok.value == separator and depth == 0:
                groups.append(current)
                current = []
                continue
        current.append(tok)
    groups.append(current)
    return groups


def split_statements(sql, file=None):
    tokens = tokenize(sql)
    statements = []
    current = []
    index = 0

    def flush():
        nonlocal index, current
        significant = [t for t in current if t.significant]
        if not significant:
            current = []
            return
        start = significant[0].start
        end = significant[-1].end
        index += 1
        stmt = StatementRef(
            index=index,
            line=significant[0].line,
            col=significant[0].col,
            text=sql[start:end],
            file=file,
        )
        statements.append((stmt, significant, sql[start:end]))
        current = []

    for tok in tokens:
        current.append(tok)
        if tok.kind == "punct" and tok.value == ";":
            flush()

    flush()
    return statements


def _word(tokens, pos):
    if pos < len(tokens) and tokens[pos].kind == "word":
        return tokens[pos].value.lower()
    return None


def _at(tokens, pos):
    if pos < len(tokens):
        return tokens[pos]
    return None


def _is_punct(tokens, pos, value):
    tok = _at(tokens, pos)
    return bool(tok and tok.kind == "punct" and tok.value == value)


def _identifier(tokens, pos):
    """Read one identifier, returning (value, next_pos)."""
    tok = _at(tokens, pos)
    if not tok:
        return None, pos
    if tok.kind == "qident":
        value = tok.raw[1:-1].replace('""', '"') if tok.raw.startswith('"') else tok.raw
        return value, pos + 1
    if tok.kind == "word":
        return tok.value, pos + 1
    return None, pos


def _qualified_name(tokens, pos):
    first, pos = _identifier(tokens, pos)
    if first is None:
        return None, None, pos
    if _is_punct(tokens, pos, "."):
        second, pos = _identifier(tokens, pos + 1)
        if second is None:
            return None, None, pos
        return first, second, pos
    return None, first, pos


def _skip_if_exists(tokens, pos):
    if _word(tokens, pos) == "if" and _word(tokens, pos + 1) == "exists":
        return pos + 2
    return pos


def _read_arguments(tokens, pos):
    if not _is_punct(tokens, pos, "("):
        return None, pos
    depth = 0
    start = tokens[pos].end
    end = start
    while pos < len(tokens):
        tok = tokens[pos]
        if tok.kind == "punct" and tok.value == "(":
            depth += 1
        elif tok.kind == "punct" and tok.value == ")":
            depth -= 1
            if depth == 0:
                end = tok.start
                pos += 1
                break
        pos += 1
    return None, pos


def _drop_kind(tokens, pos):
    """Return (kind, next_pos) after the DROP keyword."""
    two = "%s %s" % (_word(tokens, pos) or "", _word(tokens, pos + 1) or "")
    kinds = {
        "materialized view": "materialized view",
        "foreign table": "foreign table",
        "foreign data wrapper": "foreign data wrapper",
        "text search configuration": "text search configuration",
        "text search dictionary": "text search dictionary",
        "text search parser": "text search parser",
        "text search template": "text search template",
        "operator class": "operator class",
        "operator family": "operator family",
        "access method": "access method",
        "user mapping": "user mapping",
        "owned": "owned",
        "large object": "large object",
        "event trigger": "event trigger",
    }
    if two in kinds:
        return kinds[two], pos + 2
    one = _word(tokens, pos)
    one_kinds = {
        "table": "table",
        "view": "view",
        "sequence": "sequence",
        "index": "index",
        "type": "type",
        "domain": "domain",
        "schema": "schema",
        "extension": "extension",
        "collation": "collation",
        "function": "function",
        "procedure": "procedure",
        "aggregate": "aggregate",
        "operator": "operator",
        "trigger": "trigger",
        "policy": "policy",
        "rule": "rule",
        "role": "role",
        "user": "role",
        "group": "role",
        "database": "database",
        "tablespace": "tablespace",
        "server": "server",
        "publication": "publication",
        "subscription": "subscription",
        "statistics": "statistics",
        "cast": "cast",
        "transform": "transform",
        "encoding": "encoding",
    }
    if one in one_kinds:
        return one_kinds[one], pos + 1
    return None, pos


def _cascade_flag(tokens):
    significant = [
        tok for tok in tokens if tok.significant and tok.value != ";"
    ]
    if len(significant) < 2:
        # A lone word is a name, not a trailing CASCADE option.
        return False
    last = significant[-1]
    return last.kind == "word" and last.value.lower() == "cascade"


def _strip_options(tokens):
    """Remove trailing CASCADE/RESTRICT options, preserving real names.

    A lone keyword is an object name, not a trailing option.
    """
    out = list(tokens)
    while out and out[-1].kind == "punct" and out[-1].value == ";":
        out.pop()
    while (
        len(out) >= 2
        and out[-1].kind == "word"
        and out[-1].value.lower() in ("cascade", "restrict")
    ):
        out.pop()
    return out


def _normalise_arguments(value):
    text = " ".join(value.replace("(", " ( ").replace(")", " ) ").split())
    text = text.replace("( ", "(").replace(" )", ")").replace(" ,", ",")
    return text


def _object_for_statement(schema, name, kind, arguments=None):
    kind = kind or None
    return ObjectRef(schema=schema, name=name, kind=kind, arguments=arguments)


def _analyze_drop(stmt, tokens):
    kind, pos = _drop_kind(tokens, 1)
    if kind is None:
        return []
    actions = []
    cascade = _cascade_flag(tokens)

    if kind == "owned":
        # DROP OWNED BY affects every object owned by the role.  The concrete
        # set cannot be determined from the DDL text alone.
        role, _ = _identifier(tokens, pos + 1)
        obj = ObjectRef(schema=None, name=role or "*", kind="owned")
        actions.append(
            Action(
                operation="opaque",
                object=obj,
                statement=stmt,
                cascade=cascade,
                reason="DROP OWNED BY affects an owner-dependent, non-static object set",
            )
        )
        return actions

    if kind == "index":
        if _word(tokens, pos) == "concurrently":
            pos += 1

    pos = _skip_if_exists(tokens, pos)

    if kind == "schema":
        first, second, pos2 = _qualified_name(tokens, pos)
        name = second if second is not None else first
        if name is None:
            return actions
        actions.append(
            Action(
                operation="drop",
                object=ObjectRef(schema=None, name=name, kind="schema"),
                statement=stmt,
                cascade=cascade,
            )
        )
        return actions

    if kind in ("function", "procedure", "aggregate"):
        name_groups = _split_tokens(tokens[pos:])
    else:
        name_groups = _split_tokens(tokens[pos:])

    for group in name_groups:
        group = _strip_options(group)
        if not group:
            continue
        # A single word equal to an option keyword is a name here, not an option.
        schema, name, after = _qualified_name(group, 0)
        if name is None:
            continue
        if after < len(group) and _is_punct(group, after, "."):
            second, after = _identifier(group, after + 1)
            if second is None:
                continue
            schema, name = name, second
        arguments = None
        if kind in ("function", "procedure", "aggregate"):
            acc = []
            depth = 0
            closed = False
            while after < len(group):
                tok = group[after]
                if tok.kind == "punct" and tok.value == "(":
                    depth += 1
                    acc.append(tok.raw)
                elif tok.kind == "punct" and tok.value == ")":
                    depth -= 1
                    acc.append(tok.raw)
                    if depth == 0:
                        closed = True
                        break
                elif depth > 0:
                    acc.append(tok.raw)
                after += 1
            if acc and closed:
                arguments = _normalise_arguments("".join(acc))
        actions.append(
            Action(
                operation="drop",
                object=_object_for_statement(schema, name, kind, arguments),
                statement=stmt,
                cascade=cascade,
            )
        )
    return actions


def _analyze_truncate(stmt, tokens):
    pos = 1
    while pos < len(tokens):
        w = _word(tokens, pos)
        if w in ("table", "only"):
            pos += 1
            continue
        break
    cascade = _cascade_flag(tokens)
    groups = _split_tokens(tokens[pos:])
    actions = []
    for group in groups:
        group = _strip_options(group)
        group = [
            t
            for t in group
            if not (t.kind == "word" and t.value.lower() in ("restart", "continue", "identity"))
        ]
        if not group:
            continue
        schema, name, _ = _qualified_name(group, 0)
        if name is None:
            continue
        actions.append(
            Action(
                operation="truncate",
                object=ObjectRef(schema=schema, name=name, kind="table"),
                statement=stmt,
                cascade=cascade,
            )
        )
    return actions


def _clause_words(tokens):
    return [t.value.lower() for t in tokens if t.kind == "word"]


def _analyze_alter_table(stmt, tokens):
    actions = []
    pos = 2
    while pos < len(tokens):
        w = _word(tokens, pos)
        if w == "if" and _word(tokens, pos + 1) == "exists":
            pos += 2
            continue
        if w == "only":
            pos += 1
            continue
        break

    schema, table, pos = _qualified_name(tokens, pos)
    if table is None:
        return actions

    groups = _split_tokens(tokens[pos:])
    for group in groups:
        words = _clause_words(group)
        if not words:
            continue

        # DROP COLUMN <name> CASCADE: the option only exists after a name.
        cascade = len(words) > 2 and _cascade_flag(group)

        if words[0] in ("drop", "alter", "set", "add", "rename", "enable", "disable", "validate", "attach", "detach"):
            if words[0] == "drop":
                if len(words) >= 2 and words[1] == "constraint":
                    continue
                if len(words) >= 2 and words[1] == "expression":
                    continue
                # DROP [COLUMN] [IF EXISTS] column [CASCADE|RESTRICT]
                gp = 1
                if _word(group, gp) == "column":
                    gp += 1
                gp = _skip_if_exists(group, gp)
                column, _ = _identifier(group, gp)
                if column is None:
                    continue
                actions.append(
                    Action(
                        operation="drop_column",
                        object=ObjectRef(
                            schema=schema, name=table, kind="table", column=column
                        ),
                        statement=stmt,
                        cascade=cascade,
                    )
                )
                continue

            if words[0] == "alter":
                gp = 1
                if _word(group, gp) == "column":
                    gp += 1
                column, gp = _identifier(group, gp)
                if column is None:
                    continue
                rest = _clause_words(group[gp:])
                type_change = False
                for idx, rw in enumerate(rest):
                    if rw == "type":
                        type_change = True
                        break
                    if rw == "set" and idx + 1 < len(rest) and rest[idx + 1] == "data":
                        type_change = True
                        break
                if type_change and not (
                    rest and rest[0] in ("default", "statistics", "storage", "compression")
                ):
                    actions.append(
                        Action(
                            operation="modify_column",
                            object=ObjectRef(
                                schema=schema, name=table, kind="table", column=column
                            ),
                            statement=stmt,
                            reason="column data type change can rewrite or truncate values",
                        )
                    )
                continue

            if words[0] == "set" and len(words) >= 2 and words[1] == "schema":
                continue
            continue

    return actions


def _analyze_delete(stmt, tokens):
    words = _clause_words(tokens)
    if not words or words[0] != "delete":
        return []
    pos = 1
    if _word(tokens, pos) == "from":
        pos += 1
    schema, name, _ = _qualified_name(tokens, pos)
    if name is None:
        return []
    return [
        Action(
            operation="delete",
            object=ObjectRef(schema=schema, name=name, kind="table"),
            statement=stmt,
        )
    ]


def _analyze_statement(stmt, tokens):
    words = _clause_words(tokens)
    if not words:
        return []

    first = words[0]

    if first == "comment":
        return []

    if first == "do":
        return [
            Action(
                operation="opaque",
                object=ObjectRef(schema=None, name="do", kind="block"),
                statement=stmt,
                reason="DO block execution body cannot be statically analysed",
            )
        ]

    if first == "call":
        return [
            Action(
                operation="opaque",
                object=ObjectRef(schema=None, name="call", kind="procedure"),
                statement=stmt,
                reason="CALL execution body cannot be statically analysed",
            )
        ]

    if first in ("create", "alter"):
        # CREATE [OR REPLACE] FUNCTION/PROCEDURE carries an opaque body.
        create_pos = 1
        if first == "create" and _word(tokens, create_pos) == "or":
            create_pos += 2
        if _word(tokens, create_pos) in ("function", "procedure"):
            pos = create_pos + 1
            schema, name, pos = _qualified_name(tokens, pos)
            _args, pos = _read_arguments(tokens, pos)
            return [
                Action(
                    operation="opaque",
                    object=ObjectRef(
                        schema=schema, name=name or "*", kind=_word(tokens, create_pos)
                    ),
                    statement=stmt,
                    reason="function/procedure execution body cannot be statically analysed",
                )
            ]

    if first == "drop":
        return _analyze_drop(stmt, tokens)

    if first == "truncate":
        return _analyze_truncate(stmt, tokens)

    if first == "delete":
        return _analyze_delete(stmt, tokens)

    if first == "alter":
        alter_pos = 1
        obj_kind = _word(tokens, alter_pos)
        if obj_kind in ("table", "view", "materialized", "sequence", "index", "type"):
            if obj_kind == "materialized" and _word(tokens, alter_pos + 1) == "view":
                obj_kind = "materialized view"
            if obj_kind == "table":
                return _analyze_alter_table(stmt, tokens)
            if obj_kind == "type":
                # ALTER TYPE ... DROP ATTRIBUTE removes an attribute and its values.
                return _analyze_alter_type(stmt, tokens)
            return []

    return []


def _analyze_alter_type(stmt, tokens):
    pos = 1
    if _word(tokens, pos) == "type":
        pos += 1
    schema, name, pos = _qualified_name(tokens, pos)
    if name is None:
        return []
    actions = []
    for group in _split_tokens(tokens[pos:]):
        words = _clause_words(group)
        if len(words) >= 2 and words[0] == "drop" and words[1] in ("attribute", "att"):
            gp = 2
            attr, _ = _identifier(group, gp)
            if attr:
                actions.append(
                    Action(
                        operation="drop_column",
                        object=ObjectRef(
                            schema=schema, name=name, kind="type", column=attr
                        ),
                        statement=stmt,
                        cascade=_cascade_flag(group),
                    )
                )
    return actions


def analyze_sql(sql, file=None):
    """Return actions actually expressed by the SQL.

    Only syntax is inspected.  Comments, strings, dollar-quoted bodies and
    quoted identifiers are opaque to the analyser; an execution body is
    reported as an explicit opaque action instead of being guessed at.
    """
    actions = []
    for stmt, tokens, _text in split_statements(sql, file=file):
        actions.extend(_analyze_statement(stmt, tokens))
    return actions


def statement_is_destructive(sql):
    """True when the SQL really drops/clears data, ignoring mere wording."""
    for action in analyze_sql(sql):
        if action.operation in ("drop", "drop_column", "truncate", "delete"):
            return True
    return False


def statement_has_opaque_body(sql):
    """True when the SQL carries an execution body that cannot be analysed."""
    return any(action.operation == "opaque" for action in analyze_sql(sql))


DESTRUCTIVE_OPERATIONS = ("drop", "drop_column", "truncate", "delete")


def _normalise_name(value):
    if value is None:
        return None
    return str(value).strip()


class ApprovalTable(object):
    """Explicit allow-list of objects whose destruction/clearing is approved."""

    def __init__(self, entries=None):
        self.entries = []
        for entry in entries or []:
            if isinstance(entry, str):
                entry = {"object": entry}
            self.entries.append(entry)

    @classmethod
    def from_document(cls, document):
        if document is None:
            return cls([])
        if isinstance(document, list):
            return cls(document)
        if isinstance(document, dict):
            for key in ("approved", "allow", "allowed", "objects", "entries"):
                if key in document:
                    return cls(document[key])
            return cls([document])
        raise PrecheckInputError("approval document must be a list or object")

    def _matches(self, entry, obj):
        if "object" in entry and entry["object"] is not None:
            return _normalise_name(entry["object"]) == obj.identity()
        if "name" in entry and entry.get("name") is not None:
            if _normalise_name(entry["name"]) != obj.name:
                return False
        else:
            return False
        if entry.get("schema") is not None:
            if _normalise_name(entry["schema"]) != (obj.schema or ""):
                return False
        elif obj.schema:
            return False
        if entry.get("column") is not None:
            if _normalise_name(entry["column"]) != (obj.column or ""):
                return False
        elif obj.column:
            return False
        if entry.get("kind") is not None:
            if _normalise_name(entry["kind"]).lower() != (obj.kind or "").lower():
                return False
        if entry.get("arguments") is not None:
            if _normalise_name(entry["arguments"]) != (obj.arguments or ""):
                return False
        elif obj.arguments:
            return False
        return True

    def approves(self, obj):
        return any(self._matches(e, obj) for e in self.entries)


class CatalogSummary(object):
    """Target catalog summary with schema-qualified identities.

    A same-named object in another schema is a different object; identity is
    always the qualified name plus the object kind.
    """

    def __init__(self, objects=None):
        self.objects = []
        for entry in objects or []:
            if isinstance(entry, str):
                entry = {"object": entry}
            self.objects.append(entry)

    @classmethod
    def from_document(cls, document):
        if document is None:
            return cls([])
        if isinstance(document, list):
            return cls(document)
        if isinstance(document, dict):
            for key in ("objects", "catalog", "entries", "relations"):
                if key in document:
                    return cls(document[key])
            return cls([document])
        raise PrecheckInputError("catalog summary must be a list or object")

    def contains(self, obj):
        for entry in self.objects:
            if entry.get("object") is not None:
                if _normalise_name(entry["object"]) == obj.identity():
                    return True
                continue
            if entry.get("name") is None:
                continue
            if _normalise_name(entry["name"]) != obj.name:
                continue
            if entry.get("schema") is not None:
                if _normalise_name(entry["schema"]) != (obj.schema or ""):
                    continue
            elif obj.schema:
                continue
            if entry.get("kind") is not None:
                if _normalise_name(entry["kind"]).lower() != (obj.kind or "").lower():
                    continue
            if entry.get("column") is not None:
                if _normalise_name(entry["column"]) != (obj.column or ""):
                    continue
            elif obj.column:
                continue
            return True
        return False

    def dependents_of(self, obj):
        entry = self._entry(obj)
        if entry is None:
            return []
        return list(entry.get("dependents") or entry.get("dependents_all") or [])

    def _entry(self, obj):
        for entry in self.objects:
            if entry.get("object") is not None:
                if _normalise_name(entry["object"]) == obj.identity():
                    return entry
                continue
            if _normalise_name(entry.get("name")) != obj.name:
                continue
            if entry.get("schema") is not None and _normalise_name(entry["schema"]) != (obj.schema or ""):
                continue
            if entry.get("column") is not None and _normalise_name(entry["column"]) != (obj.column or ""):
                continue
            if entry.get("kind") is not None and _normalise_name(entry["kind"]).lower() != (obj.kind or "").lower():
                continue
            return entry
        return None


def _resolve_object(obj, catalog):
    """Resolve an unqualified reference against the trusted catalog.

    Returns (resolved_object, ambiguous).  A bare name that matches objects in
    more than one schema is ambiguous: the real target is not statically known.
    """
    if obj.schema is not None:
        return obj, False
    matches = []
    for entry in catalog.objects:
        ref = _object_from_entry(entry)
        if ref is None or not ref.schema:
            continue
        if ref.name != obj.name:
            continue
        if obj.kind and ref.kind and ref.kind.lower() != obj.kind.lower():
            continue
        if obj.column and ref.column != obj.column:
            continue
        if ref not in matches:
            matches.append(ref)
    schemas = {m.schema for m in matches}
    if len(schemas) > 1:
        return obj, True
    if len(schemas) == 1:
        resolved = ObjectRef(
            schema=matches[0].schema,
            name=obj.name,
            kind=obj.kind or matches[0].kind,
            column=obj.column,
            arguments=obj.arguments,
        )
        return resolved, False
    return obj, False


class DependencyTable(object):
    """Source-side dependency edges among the real objects.

    Edges are matched on fully qualified identities only.
    """

    def __init__(self, edges=None):
        self.edges = []
        for entry in edges or []:
            if isinstance(entry, (list, tuple)) and len(entry) == 2:
                entry = {"dependent": entry[0], "depends_on": entry[1]}
            self.edges.append(entry)

    @classmethod
    def from_document(cls, document):
        if document is None:
            return cls([])
        if isinstance(document, list):
            return cls(document)
        if isinstance(document, dict):
            for key in ("edges", "dependencies", "dependents", "references"):
                if key in document:
                    return cls(document[key])
            return cls([document])
        raise PrecheckInputError("dependency table must be a list or object")

    def references_to(self, obj):
        found = []
        for edge in self.edges:
            target = edge.get("depends_on", edge.get("referenced", edge.get("parent")))
            if isinstance(target, dict):
                target_obj = _object_from_entry(target)
            elif target is not None:
                target_obj = _parse_identity(target)
            else:
                continue
            if target_obj is not None and target_obj.identity() == obj.identity():
                dep = edge.get("dependent", edge.get("referencing", edge.get("child")))
                if isinstance(dep, dict):
                    found.append(_object_from_entry(dep))
                elif dep is not None:
                    found.append(_parse_identity(dep))
        return [f for f in found if f is not None]


def _parse_identity(value):
    text = _normalise_name(value)
    if not text:
        return None
    parts = text.split(".")
    arguments = None
    if "(" in text and text.endswith(")"):
        head, _, tail = text.partition("(")
        parts = head.split(".")
        arguments = tail[:-1]
    if len(parts) >= 2:
        return ObjectRef(schema=parts[0], name=parts[1], kind=None, arguments=arguments)
    return ObjectRef(schema=None, name=parts[0], kind=None, arguments=arguments)


def _object_from_entry(entry):
    if isinstance(entry, str):
        return _parse_identity(entry)
    if not isinstance(entry, dict):
        return None
    if entry.get("object") is not None:
        parsed = _parse_identity(entry["object"])
        if parsed is not None and entry.get("column"):
            parsed = ObjectRef(
                schema=parsed.schema,
                name=parsed.name,
                kind=entry.get("kind"),
                column=entry["column"],
                arguments=parsed.arguments,
            )
        return parsed
    if entry.get("name") is not None:
        return ObjectRef(
            schema=entry.get("schema"),
            name=entry["name"],
            kind=entry.get("kind"),
            column=entry.get("column"),
            arguments=entry.get("arguments"),
        )
    return None


class PrecheckResult(object):
    def __init__(
        self, statements, findings, actions, artifact_text=None, parsed_count=None
    ):
        self.statements = statements
        self.findings = findings
        self.actions = actions
        self.artifact_text = artifact_text
        self.parsed_count = parsed_count

    @property
    def blocked(self):
        return [f for f in self.findings if f.status == BLOCKED]

    @property
    def pending(self):
        return [f for f in self.findings if f.status == PENDING]

    @property
    def status(self):
        if self.blocked:
            return BLOCKED
        if self.pending:
            return PENDING
        return ALLOWED

    @property
    def publishable(self):
        return self.status == ALLOWED

    @property
    def sql(self):
        if self.artifact_text is not None:
            return self.artifact_text
        if self.statements.safe:
            self.statements.safe = False
            try:
                return self.statements.sql
            finally:
                self.statements.safe = True
        return self.statements.sql

    def as_dict(self):
        d = od()
        d["status"] = self.status
        d["publishable"] = self.publishable
        d["statement_count"] = (
            self.parsed_count
            if self.parsed_count is not None
            else len(self.statements)
        )
        d["findings"] = [f.as_dict() for f in self.findings]
        d["actions"] = [a.as_dict() for a in self.actions]
        return d



def _ref(ref, source=None):
    return StatementRef(
        index=ref.index,
        line=ref.line,
        col=ref.col,
        text=ref.text,
        file=source if source is not None else ref.file,
    )


def _direct_edges(obj, catalog, dependencies):
    out = []
    for dep in dependencies.references_to(obj):
        out.append(dep)
    for dep in catalog.dependents_of(obj):
        if isinstance(dep, str):
            out.append(_parse_identity(dep))
        elif isinstance(dep, dict):
            out.append(_object_from_entry(dep))
    if obj.kind == "schema":
        # Dropping a schema with CASCADE reaches every catalogued object in it.
        for entry in catalog.objects:
            ref = _object_from_entry(entry)
            if ref is not None and ref.schema == obj.name:
                out.append(ref)
    return [o for o in out if o is not None]


def _cascade_targets(target, catalog, dependencies, direct=()):
    """Everything a CASCADE on ``target`` actually reaches.

    Direct edges from the source dependency table are combined with the
    catalog's dependent lists, then followed transitively.  Cycles terminate.
    """
    targets = []
    seen = {target.identity()}
    queue = list(direct) + _direct_edges(target, catalog, dependencies)
    while queue:
        obj = queue.pop(0)
        key = obj.identity()
        if key in seen:
            continue
        seen.add(key)
        targets.append(obj)
        queue.extend(_direct_edges(obj, catalog, dependencies))
    return targets


def _approvals_present(approvals):
    # None means the caller supplied no approval information at all.  An
    # explicit empty list means "nothing is approved" and blocks.
    return approvals is not None


def precheck(statements, catalog=None, dependencies=None, approvals=None):
    """Evaluate generated statements against catalog/dependency/approval data.

    Only what a statement actually does is evaluated.  Text found in comments,
    strings, dollar-quoted bodies and quoted identifiers never counts as a
    destructive action.  A statement whose execution body cannot be analysed
    statically is reported with the explicit ``pending`` status, and missing
    approval information is missing information rather than a silent pass.
    """
    from .statements import Statements

    source = getattr(statements, "source", None)
    if not isinstance(statements, Statements):
        statements = Statements(list(statements))
        statements.source = source

    catalog = (
        catalog
        if isinstance(catalog, CatalogSummary)
        else CatalogSummary.from_document(catalog)
    )
    dependencies = (
        dependencies
        if isinstance(dependencies, DependencyTable)
        else DependencyTable.from_document(dependencies)
    )
    approval_input = approvals
    approvals = (
        approvals
        if isinstance(approvals, ApprovalTable)
        else ApprovalTable.from_document(approvals)
    )

    findings = []
    actions = []
    dedupe = set()

    def record(finding):
        key = (
            finding.status,
            finding.code,
            finding.object.identity(),
            finding.statement.index,
        )
        if key in dedupe:
            return
        dedupe.add(key)
        findings.append(finding)

    analysis_sql = "\n\n".join(str(item) for item in list(statements))
    statement_actions = analyze_sql(analysis_sql, file=source)
    actions.extend(statement_actions)

    for action in statement_actions:
        action.statement = _ref(action.statement, source)

        if action.operation == "opaque":
            record(
                Finding(
                    status=PENDING,
                    code="opaque_body",
                    object=action.object,
                    statement=action.statement,
                    reason=action.reason,
                )
            )
            continue

        if action.operation == "modify_column":
            record(
                Finding(
                    status=PENDING,
                    code="data_change_possible",
                    object=action.object,
                    statement=action.statement,
                    reason=(
                        "type change on {} cannot be judged statically; it may "
                        "rewrite or truncate stored values"
                    ).format(action.object.identity()),
                )
            )
            continue

        if action.operation not in DESTRUCTIVE_OPERATIONS:
            continue

        target, ambiguous = _resolve_object(action.object, catalog)
        action.object = target
        if ambiguous:
            record(
                Finding(
                    status=PENDING,
                    code="ambiguous_object",
                    object=target,
                    statement=action.statement,
                    reason=(
                        "bare name {} matches objects in multiple schemas in the "
                        "target catalog; the actual target cannot be determined "
                        "from the statement text"
                    ).format(target.name),
                )
            )
            continue

        if not _approvals_present(approval_input):
            record(
                Finding(
                    status=PENDING,
                    code="approvals_missing",
                    object=target,
                    statement=action.statement,
                    reason=(
                        "no approval table was supplied, so {} cannot be "
                        "judged as approved or blocked"
                    ).format(target.identity()),
                )
            )
            continue

        if not approvals.approves(target):
            record(
                Finding(
                    status=BLOCKED,
                    code="unapproved_object",
                    object=target,
                    statement=action.statement,
                    reason=(
                        "statement {} {} but the approval table has no exact "
                        "entry for {}"
                    ).format(
                        "drops"
                        if action.operation in ("drop", "drop_column")
                        else action.operation,
                        target.identity(),
                        target.identity(),
                    ),
                )
            )
            continue

        if action.cascade:
            for via in _cascade_targets(target, catalog, dependencies):
                if approvals.approves(via):
                    continue
                record(
                    Finding(
                        status=BLOCKED,
                        code="unapproved_cascade",
                        object=via,
                        statement=action.statement,
                        reason=(
                            "CASCADE on {} also destroys or clears {}, which "
                            "is not covered by an exact approval entry"
                        ).format(target.identity(), via.identity()),
                        via=target,
                    )
                )

    parsed_count = len(split_statements(analysis_sql))
    return PrecheckResult(
        statements, findings, actions, parsed_count=parsed_count
    )


def load_json(source):
    if source is None:
        return None
    if isinstance(source, (dict, list)):
        return source
    if hasattr(source, "read"):
        return json.load(source)
    if os.path.isfile(str(source)):
        with open(str(source), encoding="utf-8") as f:
            return json.load(f)
    return json.loads(str(source))


def _plan_inputs(plan):
    if not isinstance(plan, dict):
        raise PrecheckInputError("plan must be a JSON object")
    ddl_file = plan.get("ddl_file")
    if ddl_file is not None:
        with open(ddl_file, encoding="utf-8") as f:
            ddl = f.read()
    else:
        ddl = plan.get("ddl", plan.get("sql", plan.get("statements")))
    if ddl is None:
        raise PrecheckInputError("plan needs generated ddl or ddl_file")
    if isinstance(ddl, list):
        ddl = "\n\n".join(str(s) for s in ddl)
    catalog = plan.get("catalog", plan.get("catalog_summary", plan.get("target_catalog")))
    dependencies = plan.get(
        "dependencies", plan.get("dependency_table", plan.get("source_dependencies"))
    )
    approvals = plan.get(
        "approvals", plan.get("approved", plan.get("approval_table"))
    )
    return ddl, catalog, dependencies, approvals


def precheck_plan(plan):
    """Precheck a plan document carrying generated DDL and trusted context."""
    ddl, catalog, dependencies, approvals = _plan_inputs(plan)
    from .statements import Statements

    if isinstance(ddl, list):
        ddl = "\n\n".join(str(item) for item in ddl)
    statements = Statements([ddl])
    default_source = (
        os.path.basename(plan["ddl_file"]) if plan.get("ddl_file") else "Statements.sql"
    )
    statements.source = plan.get("ddl_source", plan.get("source", default_source))
    result = precheck(
        statements,
        catalog=catalog,
        dependencies=dependencies,
        approvals=approvals,
    )
    result.artifact_text = ddl
    return result


def write_result(result, output_dir, ddl_name="Statements.sql", report_name="precheck.json"):
    """Write the actual Statements.sql for an allowed plan, or a blocked report."""
    os.makedirs(output_dir, exist_ok=True)
    ddl_path = os.path.join(output_dir, ddl_name)
    report_path = os.path.join(output_dir, report_name)

    if result.publishable:
        with open(ddl_path, "w", encoding="utf-8") as f:
            f.write(result.sql)
    elif os.path.exists(ddl_path):
        os.remove(ddl_path)

    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(result.as_dict(), f, indent=2, ensure_ascii=False)
        f.write("\n")

    return ddl_path if result.publishable else None, report_path


def _parse_cli(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "Check generated DDL against a target catalog, source dependencies "
            "and an explicit approval list without connecting to any database."
        )
    )
    parser.add_argument("plan", help="JSON plan containing ddl/catalog/dependencies/approvals")
    parser.add_argument("--output-dir", default=".", help="directory for output artifacts")
    parser.add_argument("--ddl-name", default="Statements.sql")
    parser.add_argument("--report-name", default="precheck.json")
    parser.add_argument("--json", action="store_true", help="print the JSON report")
    return parser.parse_args(argv)


def main(argv=None):
    args = _parse_cli(argv)
    plan = load_json(args.plan)
    result = precheck_plan(plan)
    ddl_path, report_path = write_result(
        result, args.output_dir, args.ddl_name, args.report_name
    )
    if args.json:
        print(json.dumps(result.as_dict(), indent=2, ensure_ascii=False))
    for finding in result.blocked:
        print(
            "blocked: {} ({}) at {}:{}:{}".format(
                finding.object.identity(),
                finding.code,
                finding.statement.file or "Statements.sql",
                finding.statement.line,
                finding.statement.col,
            ),
            file=sys.stderr,
        )
    for finding in result.pending:
        print(
            "pending: {} ({}) at {}:{}:{}".format(
                finding.object.identity(),
                finding.code,
                finding.statement.file or "Statements.sql",
                finding.statement.line,
                finding.statement.col,
            ),
            file=sys.stderr,
        )
    if result.status == BLOCKED:
        return 4
    if result.status == PENDING:
        return 3
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
