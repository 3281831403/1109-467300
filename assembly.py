"""TOML 碎片拼接核准器。

站点采集的整单被切成若干片，片内行序不可改，片与片之间可任意
前后穿插，另有一些"装订线"要求某片必须先于另一片。本模块负责：

1. 只把影响同一父路径（这里是 ``station`` 数组）的片放进排列，
   与该路径无关的独立片保持原相对顺序，不做全排列。
2. 按本仓 ``toml.loads`` 的语义推演归属：表头一律从根出发，
   途中遇到表数组就取"读到当时"的最后一项作为父；带引号的
   ``["station.calibration"]`` 是字面键，与 ``station`` 数组无关。
3. 回答两类接收方问题：
   - 是否存在合法拼法（存在则给出一份整单）；
   - 某张原子表在所有合格拼法中是否都归同一站；归属可变时
     交出两份整单原件及各自归属的工位。
4. 核不出时指明相斥的装订线、表头或真正的重复定义处。
"""

import re

import toml


class AssemblyError(Exception):
    """拼接核准过程中的错误。"""


class DuplicateDefinition(AssemblyError):
    """同一父路径下出现真正的重复定义。"""

    def __init__(self, where, first, second):
        super(DuplicateDefinition, self).__init__(
            "重复定义 %s：%s 与 %s" % (where, first, second))
        self.where = where
        self.first = first
        self.second = second


class Header(object):
    """一条表头：``[a.b]`` / ``[[a.b]`` / ``["a.b"]``。"""

    def __init__(self, raw, is_array, groups):
        self.raw = raw
        self.is_array = is_array
        # groups 是解析后的键段；带引号的段是字面键（内部点不拆分）
        self.groups = groups

    @property
    def root(self):
        return self.groups[0]

    def __repr__(self):
        return "Header(%r)" % (self.raw,)


def _split_groups(inner):
    """按不在引号内的点拆分表头路径。"""
    parts = []
    buf = []
    quote = None
    for ch in inner:
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in '"\'':
            quote = ch
            buf.append(ch)
        elif ch == '.':
            parts.append(''.join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append(''.join(buf))
    groups = []
    for part in parts:
        part = part.strip()
        if len(part) >= 2 and part[0] in '"\'' and part[-1] == part[0]:
            groups.append(part[1:-1])
        else:
            groups.append(part)
    return tuple(groups)


def parse_headers(text):
    """抽出一片中的全部表头（片内正文完整，逐行扫即可）。"""
    headers = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith('#'):
            continue
        if stripped.startswith('[['):
            inner = stripped[2:stripped.index(']]')]
            headers.append(Header(stripped, True, _split_groups(inner)))
        elif stripped.startswith('['):
            inner = stripped[1:stripped.index(']')]
            headers.append(Header(stripped, False, _split_groups(inner)))
    return headers


_ID_RE = re.compile(r'''^\s*id\s*=\s*["']([^"']+)["']''', re.M)


class Fragment(object):
    """一片 TOML 原件：正文完整，行序不可改。"""

    def __init__(self, fid, text):
        self.fid = fid
        self.text = text
        self.headers = parse_headers(text)
        self.roots = set(h.root for h in self.headers)

    @property
    def station_id(self):
        """``[[station]]`` 片正文里的真实工位 ID（显示名可重复）。"""
        match = _ID_RE.search(self.text)
        return match.group(1) if match else None

    def __repr__(self):
        return "Fragment(%r)" % (self.fid,)


def _topo_orders(nodes, edges):
    """枚举 nodes 在 edges 约束下的全部拓扑序（节点数很小）。"""
    adjacency = {n: [] for n in nodes}
    indegree = {n: 0 for n in nodes}
    for before, after in edges:
        if before in indegree and after in indegree:
            adjacency[before].append(after)
            indegree[after] += 1
    order = []
    placed = set()

    def recurse():
        if len(order) == len(nodes):
            yield tuple(order)
            return
        for node in nodes:
            if node in placed or indegree[node] != 0:
                continue
            placed.add(node)
            order.append(node)
            for nxt in adjacency[node]:
                indegree[nxt] -= 1
            for result in recurse():
                yield result
            for nxt in adjacency[node]:
                indegree[nxt] += 1
            order.pop()
            placed.discard(node)

    return recurse()


def _find_cycle(nodes, edges):
    """在约束图里找一条环，用于指认相斥的装订线。"""
    adjacency = {n: [] for n in nodes}
    for before, after in edges:
        adjacency.setdefault(before, []).append(after)
        adjacency.setdefault(after, [])
    state = {}
    stack = []

    def visit(node):
        state[node] = 1
        stack.append(node)
        for nxt in adjacency.get(node, []):
            if state.get(nxt) == 1:
                return stack[stack.index(nxt):] + [nxt]
            if state.get(nxt) is None:
                cycle = visit(nxt)
                if cycle:
                    return cycle
        stack.pop()
        state[node] = 2
        return None

    for node in nodes:
        if state.get(node) is None:
            cycle = visit(node)
            if cycle:
                return cycle
    return None


class Assembly(object):
    """一批碎片 + 装订线 + 归属要求。"""

    def __init__(self, fragments, bindings=(), station_order=(),
                 requirements=()):
        self.fragments = list(fragments)
        self.by_id = dict((f.fid, f) for f in self.fragments)
        # 装订线：(先发的片, 后发的片)
        self.bindings = list(bindings)
        # 工位登记顺序，如 ["west-1", "west-2"]
        self.station_order = list(station_order)
        # 归属要求：(片 id, 期望归属的真实工位 ID)
        self.requirements = list(requirements)
        self.candidates_evaluated = 0
        self.last_duplicate = None

    # ---- 分片 -------------------------------------------------------

    def _relevant(self):
        """影响 station 父路径的片；无表头的片依附上下文，保守计入。"""
        relevant = []
        for frag in self.fragments:
            if not frag.headers or 'station' in frag.roots:
                relevant.append(frag)
        return relevant

    def _unrelated(self, relevant):
        chosen = set(f.fid for f in relevant)
        return [f for f in self.fragments if f.fid not in chosen]

    # ---- 归属推演（与 decoder 同一套规则） --------------------------

    def _simulate(self, ordered):
        """按 decoder 的"表头从根出发、数组取末项"规则推演归属。

        返回 (stations, attribution)：
        stations 是 [[station]] 片按出现次序的列表；
        attribution 是 {片 id: 归属的 [[station]] 片}。
        """
        stations = []
        current = -1
        attribution = {}
        defined = {}
        station_ids = []
        for frag in ordered:
            for header in frag.headers:
                groups = header.groups
                if groups[0] != 'station':
                    continue
                if len(groups) == 1:
                    if not header.is_array:
                        continue
                    if (frag.station_id is not None and
                            frag.station_id in station_ids):
                        raise DuplicateDefinition(
                            '[[station]] 真实工位 ID',
                            frag.station_id, frag.fid)
                    station_ids.append(frag.station_id)
                    stations.append(frag)
                    current = len(stations) - 1
                    continue
                if current < 0:
                    raise AssemblyError(
                        "%s 的 %s 之前没有任何 [[station]] 父项"
                        % (frag.fid, header.raw))
                parent = stations[current]
                if not header.is_array:
                    key = (parent.fid, groups[1:])
                    if key in defined:
                        raise DuplicateDefinition(
                            'station[%s].%s' % (parent.station_id,
                                                '.'.join(groups[1:])),
                            defined[key], frag.fid)
                    defined[key] = frag.fid
                attribution.setdefault(frag.fid, parent)
        return stations, attribution

    def _check(self, ordered):
        """校验一个相关片排列是否满足登记顺序与归属要求。"""
        stations, attribution = self._simulate(ordered)
        ids = [f.station_id for f in stations]
        if self.station_order and ids != self.station_order:
            return None
        for fid, want in self.requirements:
            parent = attribution.get(fid)
            if parent is None or parent.station_id != want:
                return None
        return attribution

    # ---- 整单装配 ---------------------------------------------------

    def _assemble(self, ordered_relevant, unrelated):
        parts = [f.text for f in unrelated]
        parts += [f.text for f in ordered_relevant]
        return '\n'.join(p.rstrip('\n') for p in parts) + '\n'

    def _valid_orderings(self):
        """产出全部合格拼法：(排列, 归属表, 整单文本, 解析结果)。"""
        relevant = self._relevant()
        unrelated = self._unrelated(relevant)
        edges = [b for b in self.bindings
                 if b[0] in self.by_id and b[1] in self.by_id]
        ids = [f.fid for f in relevant]
        by_id = self.by_id
        for order in _topo_orders(ids, edges):
            self.candidates_evaluated += 1
            ordered = [by_id[i] for i in order]
            try:
                attribution = self._check(ordered)
            except DuplicateDefinition as err:
                self.last_duplicate = err
                continue
            except AssemblyError:
                continue
            if attribution is None:
                continue
            document = self._assemble(ordered, unrelated)
            parsed = toml.loads(document)
            yield ordered, attribution, document, parsed

    # ---- 接收方接口 -------------------------------------------------

    def find_one(self):
        """确认一份合法拼法即可先读：返回 (整单, 归属, 解析结果)。"""
        for ordered, attribution, document, parsed in self._valid_orderings():
            return {
                'order': [f.fid for f in ordered],
                'document': document,
                'parsed': parsed,
                'attribution': self._named_attribution(attribution),
            }
        return None

    def check_invariant(self, fid):
        """某张原子表是否在所有合格拼法中都归同一站。

        返回 {'invariant': True, 'station': 工位 ID}；归属可变时返回
        {'invariant': False, 'samples': [(整单, 工位), (整单, 工位)]}，
        两份整单均为可读的完整原件。
        """
        seen = {}
        for ordered, attribution, document, parsed in self._valid_orderings():
            parent = attribution.get(fid)
            station = parent.station_id if parent is not None else None
            if station not in seen:
                seen[station] = document
            if len(seen) > 1:
                break
        if not seen:
            return None
        if len(seen) == 1:
            station = next(iter(seen))
            return {'invariant': True, 'station': station}
        samples = [(doc, station) for station, doc in seen.items()]
        return {'invariant': False, 'samples': samples[:2]}

    def _named_attribution(self, attribution):
        return dict((fid, frag.station_id)
                    for fid, frag in attribution.items())

    # ---- 核不出时的诊断 ----------------------------------------------

    def diagnose(self):
        """核不出合法拼法时，指明相斥处。返回诊断字符串列表。"""
        findings = []
        ids = [f.fid for f in self.fragments]
        cycle = _find_cycle(ids, self.bindings)
        if cycle:
            findings.append(
                "装订线自相成环：%s" % ' -> '.join(cycle))
            return findings

        # 逐条撤下装订线试拼，指认与归属要求相斥的那一条
        for binding in self.bindings:
            trial = Assembly(self.fragments,
                             [b for b in self.bindings if b != binding],
                             self.station_order, self.requirements)
            found = trial.find_one()
            if found:
                before, after = binding
                findings.append(
                    "装订线 %s -> %s 与归属要求相斥；撤下后可按 %s 重开"
                    % (before, after, '、'.join(found['order'])))
                for fid, want in self.requirements:
                    got = found['attribution'].get(fid)
                    findings.append(
                        "  归属要求：%s 应归 %s（该拼法下归 %s）"
                        % (fid, want, got))
                return findings

        # 不是装订线问题：看是不是真正的重复定义或表头错误
        if self.last_duplicate is not None:
            findings.append("真正重复定义：%s" % self.last_duplicate)
            return findings
        relevant = self._relevant()
        edges = [b for b in self.bindings]
        ids = [f.fid for f in relevant]
        last_error = None
        for order in _topo_orders(ids, edges):
            ordered = [self.by_id[i] for i in order]
            try:
                self._simulate(ordered)
            except DuplicateDefinition as err:
                findings.append("真正重复定义：%s" % err)
                return findings
            except AssemblyError as err:
                last_error = err
                continue
            document = self._assemble(ordered, self._unrelated(relevant))
            try:
                toml.loads(document)
            except toml.TomlDecodeError as err:
                findings.append("表头/键值重复定义：%s" % err)
                return findings
        if last_error is not None:
            findings.append("表头缺少父数组项：%s" % last_error)
        if not findings:
            findings.append("归属要求彼此矛盾，无任何排列同时满足")
        return findings
