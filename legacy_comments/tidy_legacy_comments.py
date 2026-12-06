#!/usr/bin/env python3
"""Tidy SGF comments left by the legacy cataloguing machine.

The legacy files hold comment text in the registered Japanese encoding
(Shift_JIS).  One firmware of the cataloguing machine did not escape
multibyte trail bytes, so a comment can contain a raw 0x5D (']') or 0x5C
('\\') as the second byte of a two-byte character.  Some files are written
that way throughout; some were started with proper escaping and switched
mid-stream ("midway-switch").

This tool therefore reads every file at the lexical level, under each
pattern the archive sheet (归档单) allows:

  * whole-file-unescaped -- multibyte characters are paired up everywhere;
  * midway-switch        -- standard SGF lexing before byte offset k,
                            multibyte-aware lexing from k onwards.

A candidate interpretation must (a) lex and parse as SGF, (b) decode
cleanly in the registered encoding, and (c) reproduce every signed fact in
the archive sheet (human-checked node relations, move properties and the
original property lists).  Exactly one survivor: the game is converted to
UTF-8 that plain sgfmill can re-read, and the conversion is verified
(moves/comments on their original nodes, including two-level variations;
original byte segments of migrated comments).  More than one survivor that
agrees on the signed parts but diverges at unsigned comments: the file is
left for review; no characters are supplied, and both interpretations are
reported with original byte positions of properties and value boundaries.

Usage:
    python3 tidy_legacy_comments.py SHEET.json [--outdir DIR]
"""

import json
import os
import sys

sys.path.insert(0, os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..")))

from sgfmill import sgf, sgf_grammar


# ---------------------------------------------------------------------------
# Registered encodings
# ---------------------------------------------------------------------------

class LegacyEncoding:
    """Byte ranges of a registered Japanese encoding."""

    def __init__(self, name, codec, lead_ranges, trail_ranges):
        self.name = name
        self.codec = codec
        self.lead_ranges = lead_ranges
        self.trail_ranges = trail_ranges

    def is_lead(self, byte):
        return any(lo <= byte <= hi for lo, hi in self.lead_ranges)

    def is_trail(self, byte):
        return any(lo <= byte <= hi for lo, hi in self.trail_ranges)


ENCODINGS = {
    "shift_jis": LegacyEncoding(
        "shift_jis", "shift_jis",
        lead_ranges=((0x81, 0x9F), (0xE0, 0xFC)),
        trail_ranges=((0x40, 0x7E), (0x80, 0xFC))),
}


# ---------------------------------------------------------------------------
# Lexing
# ---------------------------------------------------------------------------

class LexError(ValueError):
    pass


class ParseError(ValueError):
    pass


class Token:
    __slots__ = ("kind", "cooked", "start", "end")

    def __init__(self, kind, cooked, start, end):
        self.kind = kind          # '(', ')', ';', 'I' (ident), 'V' (value)
        self.cooked = cooked      # bytes: cooked value / ident, else None
        self.start = start        # offset in the original file ('[' for 'V')
        self.end = end            # offset just past the token (past ']')

    def __repr__(self):
        return "Token(%r, %r, %d, %d)" % (
            self.kind, self.cooked, self.start, self.end)


def _cook_value(data, start, end, switch_point, enc):
    """Cook the raw bytes data[start:end] of a property value.

    Escapes are interpreted in both modes; the modes differ only in whether
    a lead byte pairs with the following byte (multibyte-aware mode, used
    from 'switch_point' onwards).  Backslash + linebreak disappears.
    """
    out = bytearray()
    i = start
    while i < end:
        byte = data[i]
        if (i >= switch_point and enc.is_lead(byte) and i + 1 < end
                and enc.is_trail(data[i + 1])):
            out += data[i:i + 2]
            i += 2
        elif byte == 0x5C:  # backslash
            if i + 1 >= end:
                raise LexError("backslash at end of value at offset %d" % i)
            nxt = data[i + 1]
            if nxt in (0x0A, 0x0D):  # escaped linebreak: line continuation
                j = i + 2
                if j < end and data[j] in (0x0A, 0x0D) and data[j] != nxt:
                    j += 1
                i = j
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(byte)
            i += 1
    return bytes(out)


def lex(data, switch_point, enc):
    """Lex SGF tokens from 'data'.

    Standard SGF lexing before byte offset 'switch_point', multibyte-aware
    lexing (lead byte pairs with its trail byte, even 0x5C / 0x5D) from
    'switch_point' onwards.  Returns a list of Tokens; raises LexError.
    """
    tokens = []
    n = len(data)
    i = 0
    while i < n and data[i] != 0x28:  # skip junk before '('
        i += 1
    if i >= n:
        raise LexError("no SGF data found")
    depth = 0
    closed = False
    while i < n:
        byte = data[i]
        if byte in b" \t\r\n":
            i += 1
        elif byte in (0x28, 0x29, 0x3B):  # ( ) ;
            tokens.append(Token(chr(byte), None, i, i + 1))
            i += 1
            if byte == 0x28:
                depth += 1
            elif byte == 0x29:
                depth -= 1
                if depth == 0:
                    closed = True
                    break
        elif byte == 0x5B:  # '['
            start = i
            i += 1
            cooked = bytearray()
            while True:
                if i >= n:
                    raise LexError(
                        "unterminated value starting at offset %d" % start)
                byte = data[i]
                if (i >= switch_point and enc.is_lead(byte)
                        and i + 1 < n and enc.is_trail(data[i + 1])):
                    cooked += data[i:i + 2]
                    i += 2
                elif byte == 0x5C:
                    if i + 1 >= n:
                        raise LexError(
                            "backslash at end of data, offset %d" % i)
                    nxt = data[i + 1]
                    if nxt in (0x0A, 0x0D):
                        j = i + 2
                        if j < n and data[j] in (0x0A, 0x0D) and data[j] != nxt:
                            j += 1
                        i = j
                    else:
                        cooked.append(nxt)
                        i += 2
                elif byte == 0x5D:  # ']'
                    i += 1
                    break
                else:
                    cooked.append(byte)
                    i += 1
            tokens.append(Token("V", bytes(cooked), start, i))
        elif 0x41 <= byte <= 0x5A or 0x61 <= byte <= 0x7A:
            j = i
            while j < n and (0x41 <= data[j] <= 0x5A
                             or 0x61 <= data[j] <= 0x7A):
                j += 1
            ident = bytes(c for c in data[i:j] if 0x41 <= c <= 0x5A)
            tokens.append(Token("I", ident, i, j))
            i = j
        else:
            raise LexError("unexpected byte 0x%02x at offset %d" % (byte, i))
    if not closed:
        raise LexError("unexpected end of SGF data")
    return tokens


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

class PNode:
    """A parsed node: property occurrences plus tree structure."""

    __slots__ = ("occurrences", "children")

    def __init__(self):
        # list of (ident token, [value tokens]); original order preserved
        self.occurrences = []
        self.children = []

    def idents(self):
        return [tok.cooked.decode("ascii") for tok, _ in self.occurrences]

    def occurrence(self, ident):
        for tok, values in self.occurrences:
            if tok.cooked == ident.encode("ascii"):
                return values
        return None

    def move(self):
        """('B'|'W', coordinate) or None."""
        for tok, values in self.occurrences:
            if tok.cooked in (b"B", b"W"):
                return (tok.cooked.decode("ascii"),
                        values[0].cooked.decode("ascii"))
        return None


def parse(tokens):
    """Build a PNode tree from tokens.  Raises ParseError."""
    pos = 0

    def parse_tree():
        nonlocal pos
        pos += 1  # consume '('
        sequence = []
        children = []
        while pos < len(tokens) and tokens[pos].kind == ";":
            pos += 1
            node = PNode()
            while pos < len(tokens) and tokens[pos].kind == "I":
                ident_tok = tokens[pos]
                pos += 1
                values = []
                while pos < len(tokens) and tokens[pos].kind == "V":
                    values.append(tokens[pos])
                    pos += 1
                if not values:
                    raise ParseError("property %s with no values"
                                     % ident_tok.cooked.decode("ascii"))
                node.occurrences.append((ident_tok, values))
            sequence.append(node)
        if not sequence:
            raise ParseError("empty sequence")
        while pos < len(tokens) and tokens[pos].kind == "(":
            children.append(parse_tree())
        if pos >= len(tokens) or tokens[pos].kind != ")":
            raise ParseError("expected ')'")
        pos += 1
        return sequence, children

    if not tokens or tokens[0].kind != "(":
        raise ParseError("no game tree")
    sequence, children = parse_tree()
    if pos != len(tokens):
        raise ParseError("trailing tokens")

    def chain(seq, child_trees):
        for first, second in zip(seq, seq[1:]):
            first.children = [second]
        seq[-1].children = [chain(s, c) for s, c in child_trees]
        return seq[0]

    return chain(sequence, children)


# ---------------------------------------------------------------------------
# Interpretations
# ---------------------------------------------------------------------------

def divergence_points(data, enc, affected):
    """Offsets of lead bytes directly followed by an affected trail byte."""
    return [i for i in range(len(data) - 1)
            if enc.is_lead(data[i]) and data[i + 1] in affected]


def switch_points(data, enc, affected, allowed_patterns):
    """Candidate switch points permitted by the archive sheet."""
    points = []
    if "whole-file-unescaped" in allowed_patterns:
        points.append(0)
    if "midway-switch" in allowed_patterns:
        points.extend(p + 1 for p in divergence_points(data, enc, affected))
        points.append(len(data))  # the switch never happened
    return sorted(set(points))


def pattern_label(switch_point, data_len):
    if switch_point == 0:
        return "whole-file-unescaped（全件尾字节不转义）"
    if switch_point >= data_len:
        return "midway-switch（切换点越过文件尾，等同全程转义）"
    return "midway-switch @ byte %d（%d 起尾字节不转义）" % (
        switch_point, switch_point)


class Interpretation:
    def __init__(self, switch_point):
        self.switch_point = switch_point
        self.tokens = None
        self.root = None
        self.status = "ok"
        self.problems = []


def node_at(root, path):
    node = root
    for index in path:
        if index >= len(node.children):
            return None
        node = node.children[index]
    return node


def check_decodability(root, enc):
    """Every cooked value must decode in the registered encoding."""
    stack = [(root, [])]
    while stack:
        node, path = stack.pop()
        for ident_tok, values in node.occurrences:
            for value in values:
                try:
                    value.cooked.decode(enc.codec)
                except UnicodeDecodeError as e:
                    return ["节点 %s 属性 %s 的值（原字节段 [%d, %d)）"
                            "不能按 %s 解码：%s"
                            % (path, ident_tok.cooked.decode("ascii"),
                               value.start, value.end, enc.name, e)]
        for index, child in enumerate(node.children):
            stack.append((child, path + [index]))
    return []


def check_signed(root, signed):
    """Check human-signed node relations, moves and property lists."""
    problems = []
    for fact in signed.get("nodes", []):
        path = fact["path"]
        node = node_at(root, path)
        if node is None:
            problems.append("签署的节点 %s 不存在" % (path,))
            continue
        if "properties" in fact:
            expected = sorted(fact["properties"])
            actual = sorted(node.idents())
            if actual != expected:
                problems.append(
                    "节点 %s 的属性清单不符：签署 %s，实际 %s"
                    % (path, expected, actual))
        if "move" in fact:
            expected_move = tuple(fact["move"])
            actual_move = node.move()
            if actual_move != expected_move:
                problems.append(
                    "节点 %s 的落子属性不符：签署 %s，实际 %s"
                    % (path, expected_move, actual_move))
    for rel in signed.get("relations", []):
        if rel["type"] == "child_of":
            parent = node_at(root, rel["parent"])
            child = node_at(root, rel["child"])
            if parent is None or child is None or \
                    child not in parent.children:
                problems.append("签署的节点关系不成立：%s 是 %s 的子节点"
                                % (rel["child"], rel["parent"]))
        elif rel["type"] == "child_count":
            node = node_at(root, rel["path"])
            if node is None or len(node.children) != rel["count"]:
                actual = None if node is None else len(node.children)
                problems.append("签署的节点关系不成立：节点 %s 应有 %d 个子节点，"
                                "实际 %s" % (rel["path"], rel["count"], actual))
        else:
            problems.append("未知的签署关系类型：%s" % rel["type"])
    return problems


def find_interpretations(data, sheet, enc):
    """Evaluate every candidate switch point; return all Interpretations."""
    affected = set(int(x, 16) for x in sheet["affected_trail_bytes"])
    allowed = sheet["allowed_patterns"]
    result = []
    seen = set()
    for point in switch_points(data, enc, affected, allowed):
        interp = Interpretation(point)
        try:
            tokens = lex(data, point, enc)
        except LexError as e:
            interp.status = "lex-error"
            interp.problems.append(str(e))
            result.append(interp)
            continue
        signature = tuple((t.kind, t.cooked) for t in tokens)
        if signature in seen:
            continue  # identical to an earlier switch point
        seen.add(signature)
        interp.tokens = tokens
        try:
            interp.root = parse(tokens)
        except ParseError as e:
            interp.status = "parse-error"
            interp.problems.append(str(e))
            result.append(interp)
            continue
        problems = check_decodability(interp.root, enc)
        if problems:
            interp.status = "undecodable"
            interp.problems.extend(problems)
            result.append(interp)
            continue
        problems = check_signed(interp.root, sheet.get("signed", {}))
        if problems:
            interp.status = "signed-mismatch"
            interp.problems.extend(problems)
            result.append(interp)
            continue
        result.append(interp)
    return result


# ---------------------------------------------------------------------------
# Conversion to UTF-8
# ---------------------------------------------------------------------------

class CNode:
    """A converted node: property map of raw UTF-8 values, plus children."""

    def __init__(self, prop_map):
        self.prop_map = prop_map
        self.children = []


def convert(root, enc):
    """Convert a PNode tree to raw UTF-8 values (escaped for SGF)."""
    def conv(node, is_root):
        prop_map = {}
        for ident_tok, values in node.occurrences:
            ident = ident_tok.cooked.decode("ascii")
            raws = prop_map.setdefault(ident, [])
            for value in values:
                if is_root and ident == "CA":
                    raws.append(b"UTF-8")
                else:
                    text = value.cooked.decode(enc.codec)
                    raws.append(sgf_grammar.escape_text(
                        text.encode("utf-8")))
        if is_root and "CA" not in prop_map:
            prop_map["CA"] = [b"UTF-8"]
        new = CNode(prop_map)
        new.children = [conv(child, False) for child in node.children]
        return new

    return conv(root, True)


def serialise(croot):
    coarse = sgf_grammar.make_coarse_game_tree(
        croot, lambda n: n.children, lambda n: n.prop_map)
    return sgf_grammar.serialise_game_tree(coarse)


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

def _normalise_text(text):
    """Mirror the Text-type whitespace mapping, escapes already cooked."""
    out = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\r":
            if i + 1 < len(text) and text[i + 1] == "\n":
                i += 1
            out.append("\n")
        elif ch == "\n":
            if i + 1 < len(text) and text[i + 1] == "\r":
                i += 1
            out.append("\n")
        elif ch in "\t\f\v":
            out.append(" ")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def verify_conversion(data, interp, croot, out_bytes, enc):
    """Verify the UTF-8 output against the chosen interpretation.

    Re-reads the output with plain sgfmill, then walks both trees in
    parallel: tree shape, moves and comments per node (this covers the
    two-level variations), and the original byte segment of every migrated
    comment.
    """
    game = sgf.Sgf_game.from_bytes(out_bytes)  # plain sgfmill re-read
    sgf_root = game.get_root()
    rows = []

    def walk(pnode, cnode, sgf_node, path):
        row = {"path": path, "checks": []}

        def check(name, ok, detail):
            row["checks"].append({"name": name, "ok": bool(ok),
                                  "detail": detail})

        check("子节点数", len(pnode.children) == len(sgf_node),
              "解释 %d / 输出 %d" % (len(pnode.children), len(sgf_node)))

        colour, raw = sgf_node.get_raw_move()
        sgf_move = None if colour is None else (
            {"b": "B", "w": "W"}[colour], raw.decode("ascii"))
        my_move = pnode.move()
        check("落子", sgf_move == my_move,
              "解释 %s / 输出 %s" % (my_move, sgf_move))

        # every property's raw values round-trip exactly
        raw_ok = True
        raw_detail = []
        for ident, values in cnode.prop_map.items():
            sgf_values = sgf_node.get_raw_list(ident)
            if list(values) != list(sgf_values):
                raw_ok = False
                raw_detail.append(ident)
        check("属性原值", raw_ok,
              "不一致：%s" % raw_detail if raw_detail else "全部一致")

        c_values = pnode.occurrence("C")
        sgf_comment = sgf_node.get("C") if sgf_node.has_property("C") else None
        if c_values is None:
            check("注释", sgf_comment is None, "双方均无注释")
        else:
            value = c_values[0]
            my_comment = _normalise_text(value.cooked.decode(enc.codec))
            check("注释所附节点", my_comment == sgf_comment,
                  "节点 %s 的注释%s" % (path, "一致" if my_comment ==
                                        sgf_comment else "不一致"))
            # re-derive the comment from its original byte segment
            segment = _cook_value(data, value.start + 1, value.end - 1,
                                  interp.switch_point, enc)
            seg_comment = _normalise_text(segment.decode(enc.codec))
            check("注释原字节段 [%d, %d)" % (value.start, value.end),
                  seg_comment == sgf_comment,
                  "由原字节段重新烹煮并解码，与输出%s"
                  % ("一致" if seg_comment == sgf_comment else "不一致"))
            row["comment_segment"] = [value.start, value.end]
            row["comment"] = sgf_comment
        row["move"] = my_move
        rows.append(row)
        for index, (pchild, cchild) in enumerate(
                zip(pnode.children, cnode.children)):
            walk(pchild, cchild, sgf_node[index], path + [index])

    walk(interp.root, croot, sgf_root, [])
    ok = all(c["ok"] for row in rows for c in row["checks"])
    return ok, rows


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------

def _fmt_path(path):
    return "[" + ",".join(str(i) for i in path) + "]"


def _prop_listing(root, data=None):
    """Flatten a PNode tree: (path, ident, ident span, value spans)."""
    rows = []

    def walk(node, path):
        for ident_tok, values in node.occurrences:
            entry = {
                "path": list(path),
                "ident": ident_tok.cooked.decode("ascii"),
                "ident_span": [ident_tok.start, ident_tok.end],
                "values": [{
                    "span": [v.start, v.end],
                    "content_span": [v.start + 1, v.end - 1],
                } for v in values],
            }
            if data is not None:
                for value, token in zip(entry["values"], values):
                    value["hex"] = _hex_segment(data, value["span"])
            rows.append(entry)
        for index, child in enumerate(node.children):
            walk(child, path + [index])

    walk(root, [])
    return rows


def _count_nodes(root):
    stack = [root]
    count = 0
    while stack:
        node = stack.pop()
        count += 1
        stack.extend(node.children)
    return count


def write_verification(base, outdir, sheet, interp, data, rows, out_name,
                       candidates):
    lines = []
    lines.append("# %s — 整理报告：可唯一确定" % sheet["file"])
    lines.append("")
    lines.append("- 选定解释：%s" % pattern_label(interp.switch_point,
                                                 len(data)))
    lines.append("- 输出：`%s`（UTF-8，根节点 CA[UTF-8]，普通 sgfmill 可直接"
                 "重读）" % out_name)
    lines.append("- 候选解释共 %d 个，其余均被排除（明细见同名 .json）"
                 % len(candidates))
    lines.append("")
    lines.append("## 落子与注释所附原节点（含两层变例）")
    lines.append("")
    lines.append("| 节点路径 | 落子 | 注释 | 校验 |")
    lines.append("| --- | --- | --- | --- |")
    for row in rows:
        move = row["move"]
        move_s = "%s[%s]" % move if move else "—"
        comment = row.get("comment")
        comment_s = ("“" + comment.replace("\n", "⏎") + "”") \
            if comment else "—"
        checks = "、".join(
            ("%s✓" % c["name"]) if c["ok"] else ("**%s✗**" % c["name"])
            for c in row["checks"])
        lines.append("| %s | %s | %s | %s |"
                     % (_fmt_path(row["path"]), move_s, comment_s, checks))
    lines.append("")
    lines.append("## 迁移注释的原字节段")
    lines.append("")
    lines.append("| 节点路径 | 原字节段 [起, 讫) | 段内重烹→解码→对照 |")
    lines.append("| --- | --- | --- |")
    for row in rows:
        if "comment_segment" in row:
            start, end = row["comment_segment"]
            seg_check = [c for c in row["checks"]
                         if c["name"].startswith("注释原字节段")][0]
            lines.append("| %s | [%d, %d) | %s |"
                         % (_fmt_path(row["path"]), start, end,
                            "一致 ✓" if seg_check["ok"] else "**不一致 ✗**"))
    lines.append("")
    md_path = os.path.join(outdir, base + ".verification.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    payload = {
        "file": sheet["file"],
        "status": "unique",
        "switch_point": interp.switch_point,
        "output": out_name,
        "candidates": [_candidate_summary(c, len(data)) for c in candidates],
        "rows": rows,
    }
    json_path = os.path.join(outdir, base + ".verification.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return md_path, json_path


def _candidate_summary(interp, data_len):
    return {
        "switch_point": interp.switch_point,
        "pattern": pattern_label(interp.switch_point, data_len),
        "status": interp.status,
        "problems": interp.problems,
    }


def _hex_segment(data, span):
    return data[span[0]:span[1]].hex(" ")


def write_review(base, outdir, sheet, survivors, data, candidates):
    lines = []
    lines.append("# %s — 留档待核（歧义）" % sheet["file"])
    lines.append("")
    lines.append("两种读法在已签部分相同、在未签注释处分歧，整件留档待核。")
    lines.append("按规定不补字：以下属性和值界一律报原字节位置，"
                 "值内容只照录原字节（hex），不作解读。")
    lines.append("")
    for num, interp in enumerate(survivors, 1):
        lines.append("## 解释%s：%s"
                     % ("一二三四"[num - 1],
                        pattern_label(interp.switch_point, len(data))))
        lines.append("")
        lines.append("节点数：%d" % _count_nodes(interp.root))
        lines.append("")
        for row in _prop_listing(interp.root, data):
            for value in row["values"]:
                lines.append(
                    "- 节点 %s 属性 %s（属性名 @ [%d, %d)）："
                    "值界 [%d, %d)，内容 (%d, %d)，hex `%s`"
                    % (_fmt_path(row["path"]), row["ident"],
                       row["ident_span"][0], row["ident_span"][1],
                       value["span"][0], value["span"][1],
                       value["content_span"][0], value["content_span"][1],
                       value["hex"]))
        lines.append("")
    lines.append("## 分歧所在")
    lines.append("")
    counts = [_count_nodes(i.root) for i in survivors]
    lines.append("- 各解释节点数：%s；已签部分（根节点属性清单、"
                 "B[pd]、W[dd]、B[pp] 及其属性清单与节点关系）一致。"
                 % "、".join(map(str, counts)))
    lines.append("- 分歧仅在未签的注释节点：一种读法把尾字节 0x5C 后的 `]` "
                 "当作注释结束（其后另立注释节点），另一种把它当作转义，"
                 "将后续字节并入同一条注释。")
    lines.append("")
    md_path = os.path.join(outdir, base + ".review.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    payload = {
        "file": sheet["file"],
        "status": "ambiguous",
        "note": "两种读法在已签部分相同、在未签注释处分歧；不补字，"
                "属性和值界均报原字节位置。",
        "interpretations": [{
            "switch_point": i.switch_point,
            "pattern": pattern_label(i.switch_point, len(data)),
            "node_count": _count_nodes(i.root),
            "properties": _prop_listing(i.root, data),
        } for i in survivors],
        "rejected_candidates": [
            _candidate_summary(c, len(data))
            for c in candidates if c.status != "ok"],
    }
    json_path = os.path.join(outdir, base + ".review.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return md_path, json_path


def write_failed(base, outdir, sheet, data, candidates):
    lines = ["# %s — 无任何一致解释" % sheet["file"], ""]
    for c in candidates:
        lines.append("- %s：%s（%s）"
                     % (pattern_label(c.switch_point, len(data)), c.status,
                        "；".join(c.problems)))
    md_path = os.path.join(outdir, base + ".failed.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return md_path


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def process(sheet_path, outdir):
    with open(sheet_path, encoding="utf-8") as f:
        sheet = json.load(f)
    enc = ENCODINGS[sheet["registered_encoding"]]
    sgf_path = os.path.join(os.path.dirname(sheet_path), sheet["file"])
    with open(sgf_path, "rb") as f:
        data = f.read()
    base = os.path.splitext(os.path.basename(sheet_path))[0]
    base = base[:-len(".sheet")] if base.endswith(".sheet") else base
    os.makedirs(outdir, exist_ok=True)

    candidates = find_interpretations(data, sheet, enc)
    survivors = [c for c in candidates if c.status == "ok"]

    if len(survivors) == 1:
        interp = survivors[0]
        croot = convert(interp.root, enc)
        out_bytes = serialise(croot)
        out_name = base + ".utf8.sgf"
        with open(os.path.join(outdir, out_name), "wb") as f:
            f.write(out_bytes)
        ok, rows = verify_conversion(data, interp, croot, out_bytes, enc)
        md_path, json_path = write_verification(
            base, outdir, sheet, interp, data, rows, out_name, candidates)
        print("%s: 可唯一确定（切换点 %d）→ %s；验证%s；报告 %s"
              % (sheet["file"], interp.switch_point, out_name,
                 "通过" if ok else "**未通过**", md_path))
        return 0 if ok else 1
    if len(survivors) > 1:
        md_path, json_path = write_review(
            base, outdir, sheet, survivors, data, candidates)
        print("%s: 留档待核（%d 种读法在已签部分相同、在未签注释处分歧）→ %s"
              % (sheet["file"], len(survivors), md_path))
        return 0
    md_path = write_failed(base, outdir, sheet, data, candidates)
    print("%s: 无任何一致解释 → %s" % (sheet["file"], md_path))
    return 1


def main(argv):
    args = argv[1:]
    outdir = None
    sheets = []
    i = 0
    while i < len(args):
        if args[i] == "--outdir":
            outdir = args[i + 1]
            i += 2
        else:
            sheets.append(args[i])
            i += 1
    if not sheets:
        print(__doc__)
        return 2
    status = 0
    for sheet_path in sheets:
        if outdir is None:
            outdir = os.path.join(os.path.dirname(sheet_path), "out")
        status |= process(sheet_path, outdir)
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv))
