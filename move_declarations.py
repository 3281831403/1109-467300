"""把指定的 TOML 表声明移到文件末尾，且不改变解析出的数据。

用法：
    plan = plan_move(text, selected_lines)      # 按表头所在行号（从 1 开始）选择
    print(plan.preview(approved_lines))          # 预览必须一起移动的原文表头
    new_text = plan.apply(approved_lines, comment_assignments)

- 一个声明带走：表头行、直属赋值行（含跨行值）以及这些行的行尾注释。
- 单独成行的注释通过 comment_assignments {注释行号: 表头行号} 逐条指定随哪项走；
  未指定的注释和空行留在原文之间。
- 若批准的声明不足以保持数据语义，apply 抛出 MissingApprovalsError，原文不变。
"""

from __future__ import annotations

import argparse
import sys
import tomllib
from dataclasses import dataclass, field

import tomlkit


@dataclass
class Declaration:
    header_line: int
    header_text: str
    key_path: tuple
    is_aot: bool
    lines: list = field(default_factory=list)
    context: tuple = ()
    siblings: list = field(default_factory=list)


class MissingApprovalsError(Exception):
    def __init__(self, missing):
        self.missing = list(missing)
        detail = "、".join(f"第 {d.header_line} 行 {d.header_text}" for d in self.missing)
        super().__init__(f"缺少批准：{detail}；本次操作保持原文不变。")


def _strip_comment(line):
    in_basic = in_literal = False
    i = 0
    while i < len(line):
        ch = line[i]
        if in_basic:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_basic = False
        elif in_literal:
            if ch == "'":
                in_literal = False
        elif ch == "#":
            return line[:i]
        elif ch == '"':
            in_basic = True
        elif ch == "'":
            in_literal = True
        i += 1
    return line


def _unescape_basic(body):
    out = []
    i = 0
    escapes = {'"': '"', "\\": "\\", "b": "\b", "t": "\t", "n": "\n", "f": "\f", "r": "\r"}
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt in escapes:
                out.append(escapes[nxt])
                i += 2
            elif nxt == "u":
                out.append(chr(int(body[i + 2 : i + 6], 16)))
                i += 6
            elif nxt == "U":
                out.append(chr(int(body[i + 2 : i + 10], 16)))
                i += 10
            else:
                out.append(ch)
                i += 1
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _split_key(text):
    parts, buf = [], []
    in_basic = in_literal = False
    for ch in text:
        if in_basic:
            buf.append(ch)
            if ch == '"':
                in_basic = False
        elif in_literal:
            buf.append(ch)
            if ch == "'":
                in_literal = False
        elif ch == '"':
            in_basic = True
            buf.append(ch)
        elif ch == "'":
            in_literal = True
            buf.append(ch)
        elif ch == ".":
            parts.append("".join(buf).strip())
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf).strip())
    keys = []
    for part in parts:
        if len(part) >= 2 and part[0] == part[-1] and part[0] in "\"'":
            body = part[1:-1]
            keys.append(_unescape_basic(body) if part[0] == '"' else body)
        else:
            keys.append(part)
    return keys


def _parse_header_line(line):
    code = _strip_comment(line).strip()
    if code.startswith("[["):
        if not code.endswith("]]"):
            raise ValueError(f"无法解析表头行：{line!r}")
        return True, tuple(_split_key(code[2:-2].strip()))
    if code.startswith("[") and code.endswith("]"):
        return False, tuple(_split_key(code[1:-1].strip()))
    raise ValueError(f"无法解析表头行：{line!r}")


def _scan_statement(lines, start):
    depth = 0
    in_ml_basic = in_ml_literal = False
    in_basic = in_literal = False
    j = start
    while j < len(lines):
        line = lines[j]
        k = 0
        while k < len(line):
            ch = line[k]
            if in_ml_basic:
                if line.startswith('"""', k):
                    in_ml_basic = False
                    k += 3
                    continue
                k += 2 if ch == "\\" else 1
                continue
            if in_ml_literal:
                if line.startswith("'''", k):
                    in_ml_literal = False
                    k += 3
                    continue
                k += 1
                continue
            if in_basic:
                if ch == "\\":
                    k += 2
                    continue
                if ch == '"':
                    in_basic = False
                k += 1
                continue
            if in_literal:
                if ch == "'":
                    in_literal = False
                k += 1
                continue
            if ch == "#":
                break
            if line.startswith('"""', k):
                in_ml_basic = True
                k += 3
                continue
            if line.startswith("'''", k):
                in_ml_literal = True
                k += 3
                continue
            if ch == '"':
                in_basic = True
            elif ch == "'":
                in_literal = True
            elif ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
            k += 1
        if depth <= 0 and not in_ml_basic and not in_ml_literal:
            return j
        j += 1
    raise ValueError(f"第 {start + 1} 行的赋值没有结束")


def _segment(lines):
    decls = []
    current = None
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if stripped.startswith("["):
            is_aot, key_path = _parse_header_line(lines[i])
            current = Declaration(
                header_line=i + 1,
                header_text=stripped,
                key_path=key_path,
                is_aot=is_aot,
                lines=[i + 1],
            )
            decls.append(current)
            i += 1
            continue
        end = _scan_statement(lines, i)
        if current is not None:
            current.lines.extend(range(i + 1, end + 2))
        i = end + 1
    return decls


def _assign_contexts(decls):
    counters = {}
    current = {}
    for decl in decls:
        if decl.is_aot:
            path = decl.key_path
            for prefix in list(current):
                if len(prefix) > len(path) and prefix[: len(path)] == path:
                    del current[prefix]
                    counters.pop(prefix, None)
            counters[path] = counters.get(path, 0) + 1
            current[path] = counters[path] - 1
        context = []
        for depth in range(1, len(decl.key_path) + 1):
            prefix = decl.key_path[:depth]
            context.append((decl.key_path[depth - 1], current.get(prefix)))
        decl.context = tuple(context)
    groups = {}
    for decl in decls:
        if decl.is_aot:
            groups.setdefault((decl.key_path, decl.context[:-1]), []).append(decl)
    for decl in decls:
        if decl.is_aot:
            decl.siblings = groups[(decl.key_path, decl.context[:-1])]


def _compute_required(decls, selected_lines):
    by_context = {d.context: d for d in decls}
    by_line = {d.header_line: d for d in decls}

    def ancestors(decl):
        out = []
        for depth in range(1, len(decl.context)):
            prefix = decl.context[:depth]
            if prefix[-1][1] is not None and prefix in by_context:
                out.append(by_context[prefix])
        return out

    def exempt(decl):
        # 该数组元素在剩余文本的末尾仍然有效，无须搬动
        if decl.header_line in required:
            return False
        if not decl.is_aot or decl.siblings[-1] is not decl:
            return False
        return all(exempt(parent) for parent in ancestors(decl))

    required = set(selected_lines)
    changed = True
    while changed:
        changed = False
        for decl in decls:
            if decl.header_line not in required:
                continue
            for parent in ancestors(decl):
                if parent.header_line not in required and not exempt(parent):
                    required.add(parent.header_line)
                    changed = True
            if decl.is_aot:
                index = decl.siblings.index(decl)
                for sibling in decl.siblings[index + 1 :]:
                    if sibling.header_line not in required:
                        required.add(sibling.header_line)
                        changed = True
        for decl in decls:
            if decl.header_line in required:
                continue
            if any(parent.header_line in required for parent in ancestors(decl)):
                required.add(decl.header_line)
                changed = True
    return [by_line[line] for line in sorted(required)]


class MovePlan:
    def __init__(self, text, decls, selected_lines):
        self.text = text
        self.declarations = decls
        self.selected_lines = list(selected_lines)
        self.required = _compute_required(decls, self.selected_lines)

    def missing(self, approved_lines=()):
        approved = set(approved_lines) | set(self.selected_lines)
        return [d for d in self.required if d.header_line not in approved]

    def preview(self, approved_lines=()):
        approved = set(approved_lines) | set(self.selected_lines)
        rows = ["必须一起移动的声明（按原文先后顺序）："]
        for decl in self.required:
            mark = "已批准" if decl.header_line in approved else "待批准"
            tag = "（选中）" if decl.header_line in self.selected_lines else ""
            rows.append(f"  第 {decl.header_line} 行  {decl.header_text}  [{mark}]{tag}")
        missing = self.missing(approved_lines)
        if missing:
            detail = "、".join(f"第 {d.header_line} 行 {d.header_text}" for d in missing)
            rows.append(f"还缺 {len(missing)} 项批准：{detail}")
        else:
            rows.append("批准齐全，可以移动。")
        return "\n".join(rows)

    def apply(self, approved_lines=(), comment_assignments=None):
        comment_assignments = dict(comment_assignments or {})
        missing = self.missing(approved_lines)
        if missing:
            raise MissingApprovalsError(missing)
        lines = self.text.splitlines()
        by_line = {d.header_line: d for d in self.declarations}
        for comment_line, header_line in comment_assignments.items():
            if not (1 <= comment_line <= len(lines)):
                raise ValueError(f"注释行号超出范围：{comment_line}")
            if not lines[comment_line - 1].strip().startswith("#"):
                raise ValueError(f"第 {comment_line} 行不是单独成行的注释")
            if header_line not in by_line:
                raise ValueError(f"第 {header_line} 行不是表头行")
        moving = {d.header_line for d in self.required}
        moved_lines = set()
        segments = []
        for decl in self.required:
            segment = list(decl.lines)
            for comment_line, header_line in comment_assignments.items():
                if header_line == decl.header_line:
                    segment.append(comment_line)
            segment.sort()
            segments.append(segment)
            moved_lines.update(segment)
        remaining = [line for number, line in enumerate(lines, 1) if number not in moved_lines]
        body = "\n".join(remaining).rstrip("\n")
        moved_block = "\n\n".join("\n".join(lines[i - 1] for i in seg) for seg in segments)
        if body.strip():
            result = body + "\n\n" + moved_block + "\n"
        else:
            result = moved_block + "\n"
        _verify_unchanged(self.text, result)
        return result


def _verify_unchanged(before, after):
    tomlkit.parse(after)
    if tomllib.loads(before) != tomllib.loads(after):
        raise RuntimeError("移动后解析出的数据发生变化，操作已取消")


def plan_move(text, selected_lines):
    tomlkit.parse(text)
    lines = text.splitlines()
    decls = _segment(lines)
    _assign_contexts(decls)
    by_line = {d.header_line: d for d in decls}
    selected = []
    for line in selected_lines:
        if line not in by_line:
            raise ValueError(f"第 {line} 行不是表头行")
        if line not in selected:
            selected.append(line)
    return MovePlan(text, decls, selected)


def main(argv=None):
    parser = argparse.ArgumentParser(description="把指定的 TOML 表声明移到文件末尾")
    parser.add_argument("file", help="TOML 文件路径")
    parser.add_argument("--select", type=int, nargs="+", required=True, metavar="LINE",
                        help="要移动的声明的表头行号（从 1 开始）")
    parser.add_argument("--approve", type=int, nargs="+", default=[], metavar="LINE",
                        help="批准随行的声明的表头行号")
    parser.add_argument("--assign", nargs="+", default=[], metavar="COMMENT:HEADER",
                        help="让单独成行的注释随某个声明移动，如 15:16")
    parser.add_argument("--apply", action="store_true", help="实际执行移动（默认只预览）")
    parser.add_argument("-o", "--output", help="输出路径（默认写到标准输出）")
    args = parser.parse_args(argv)

    with open(args.file, encoding="utf-8") as fh:
        text = fh.read()
    plan = plan_move(text, args.select)
    if not args.apply:
        print(plan.preview(args.approve))
        return 0
    assignments = {}
    for pair in args.assign:
        comment_line, _, header_line = pair.partition(":")
        assignments[int(comment_line)] = int(header_line)
    try:
        result = plan.apply(args.approve, assignments)
    except MissingApprovalsError as exc:
        print(plan.preview(args.approve), file=sys.stderr)
        print(str(exc), file=sys.stderr)
        return 1
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(result)
    else:
        sys.stdout.write(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
