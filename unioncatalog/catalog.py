# -*- coding: utf-8 -*-
"""同屏消歧引擎。

规则（与业务约定一一对应）：
- 只在同一“屏”（联合检索区）内按检索键比较 prefLabel，不同屏的同名不动；
- 钉死（uc:frozen=true）的显示词不能改，同屏其余概念必须避让；
- 限定词只能取本概念所属词表内沿 skos:broader 真实可追到的上位概念，
  新偏好词 = 上位词偏好词 + 原偏好词；
- 同一上位概念即使经两条路径可达也只算一个限定值（按 URI 去重），
  路径出处只写入溯源，不另生成搜索词；
- 新偏好词的检索键不得与同屏任何现行偏好词（含他项改名结果）相撞；
- 目标：先最小化被改名概念数，再最小化新增字符总数，最后按字典序兜底。
"""

from rdflib import Literal, URIRef
from rdflib.namespace import SKOS

from .normalize import search_key

UC_QUALIFIED_BY = URIRef('http://example.org/unioncatalog#disambiguatedBy')
UC_QUALIFIER_PATH = URIRef('http://example.org/unioncatalog#qualifierPath')
UC_CHANGE_NOTE = URIRef('http://example.org/unioncatalog#changeNote')


class Candidate(object):
    """一个可加的限定值及其馆内溯源路径。"""

    def __init__(self, ancestor, qualifier, new_label, key, depth, paths):
        self.ancestor = ancestor
        self.qualifier = qualifier
        self.new_label = new_label
        self.key = key
        self.depth = depth
        self.paths = paths  # 每条 path 为从直接上位到该祖先的 URI 列表

    def added_chars(self, base_label):
        return len(self.new_label) - len(base_label)


class Change(object):
    """一条已采纳的改名。"""

    def __init__(self, concept, new_label, candidate):
        self.concept = concept
        self.old_label = concept.preflabel
        self.new_label = new_label
        self.candidate = candidate

    @property
    def added_chars(self):
        return len(self.new_label) - len(self.old_label)


class UnresolvedCluster(object):
    """一屏内无法解除的碰撞。"""

    def __init__(self, key, concepts, reason):
        self.key = key
        self.concepts = concepts
        self.reason = reason


class ScreenPlan(object):
    """一屏的消歧结果。"""

    def __init__(self, name, concepts):
        self.name = name
        self.concepts = sorted(concepts, key=lambda c: str(c.uri))
        self.clusters = []
        self.changes = {}
        self.unresolved = []

    @property
    def changed_count(self):
        return len(self.changes)

    @property
    def added_chars(self):
        return sum(change.added_chars for change in self.changes.values())


def _ancestor_paths(concept, by_uri):
    """返回 {上位概念 URI: [[直接上位, ..., 该上位], 另一条路径...]}。

    沿 skos:broader 在所属词表内 BFS，按 URI 去重；同一祖先可有多条路径。
    """
    result = {}
    queue = [(parent, [parent]) for parent in sorted(concept.broaders, key=str)]
    seen_edges = set()
    while queue:
        ancestor, path = queue.pop(0)
        result.setdefault(ancestor, [])
        if path not in result[ancestor]:
            result[ancestor].append(path)
        parent_concept = by_uri.get(ancestor)
        if parent_concept is None:
            continue
        for grand in sorted(parent_concept.broaders, key=str):
            if grand in path:
                continue  # 路径内成环，停止该分支
            edge = (tuple(path), grand)
            if edge in seen_edges:
                continue
            seen_edges.add(edge)
            queue.append((grand, path + [grand]))
    return result


def _candidates(concept, by_uri):
    """枚举本概念馆内可追的全部限定候选，按深度、限定词排序。"""
    paths = _ancestor_paths(concept, by_uri)
    candidates = []
    for ancestor, routes in sorted(paths.items(), key=lambda item: str(item[0])):
        parent_concept = by_uri.get(ancestor)
        if parent_concept is None or parent_concept.vocab != concept.vocab:
            continue  # 只用所属词表中真能追到的上位
        qualifier = parent_concept.preflabel
        depth = min(len(route) for route in routes)
        new_label = qualifier + concept.preflabel
        candidates.append(Candidate(
            ancestor=ancestor,
            qualifier=qualifier,
            new_label=new_label,
            key=search_key(new_label),
            depth=depth,
            paths=routes,
        ))
    candidates.sort(key=lambda cand: (cand.depth, cand.new_label,
                                       str(cand.ancestor)))
    return candidates


def _cluster_concepts(concepts):
    """按 prefLabel 检索键聚类，只返回 size>1 的碰撞簇。"""
    groups = {}
    for concept in concepts:
        groups.setdefault(search_key(concept.preflabel), []).append(concept)
    return [sorted(members, key=lambda c: str(c.uri))
            for members in groups.values() if len(members) > 1]


def resolve_screen(name, concepts, by_uri):
    """对一屏求最优消歧方案，返回 ScreenPlan。"""
    plan = ScreenPlan(name, concepts)
    plan.clusters = _cluster_concepts(concepts)

    movable = []
    dead_keys = set()
    for cluster in plan.clusters:
        key = search_key(cluster[0].preflabel)
        frozen = [c for c in cluster if c.frozen]
        if len(frozen) > 1:
            plan.unresolved.append(UnresolvedCluster(
                key, cluster, '同屏存在两条以上钉死的显示词，均不可改'))
            dead_keys.add(key)
            continue
        movable.extend(c for c in cluster if not c.frozen)
    movable.sort(key=lambda c: str(c.uri))

    # 不可动概念（钉死项、簇外概念）的现行键为固定占用；
    # 可动概念的最终键在回溯中动态占位，保证“谁改名”只由代价决定。
    movable_set = set(movable)
    fixed_keys = {}
    for concept in sorted(concepts, key=lambda c: str(c.uri)):
        if concept not in movable_set:
            fixed_keys.setdefault(search_key(concept.preflabel), concept.uri)

    # 每个可动概念的取值域：保留原名（代价 0）或某个限定候选
    domains = {}
    for concept in movable:
        domains[concept.uri] = [None] + _candidates(concept, by_uri)

    best = {'cost': None, 'assignment': None}

    def cost_key(assignment):
        changed = sum(1 for new in assignment.values() if new is not None)
        added = 0
        for uri, candidate in assignment.items():
            if candidate is not None:
                added += candidate.added_chars(by_uri[uri].preflabel)
        return (changed, added,
                tuple((str(uri),
                       '' if candidate is None else candidate.new_label)
                      for uri, candidate in sorted(assignment.items())))

    order = sorted(domains, key=str)

    def search(index, assignment, taken):
        if index == len(order):
            cost = cost_key(assignment)
            if best['cost'] is None or cost < best['cost']:
                best['cost'] = cost
                best['assignment'] = dict(assignment)
            return
        if best['cost'] is not None and cost_key(assignment) >= best['cost']:
            return  # 分支限界：代价已不可能更优（各项代价非负）
        uri = order[index]
        concept = by_uri[uri]
        for option in domains[uri]:
            final_key = (search_key(concept.preflabel) if option is None
                         else option.key)
            if final_key in taken:
                continue
            taken.add(final_key)
            assignment[uri] = option
            search(index + 1, assignment, taken)
            del assignment[uri]
            taken.remove(final_key)

    search(0, {}, set(fixed_keys))

    if best['assignment'] is None:
        # 全局无解：逐簇给出无法解除的具体理由
        for cluster in plan.clusters:
            key = search_key(cluster[0].preflabel)
            if key in dead_keys:
                continue
            reasons = []
            for concept in cluster:
                if concept.frozen:
                    reasons.append('%s 显示词钉死不可改' % concept.preflabel)
                    continue
                options = _candidates(concept, by_uri)
                if not options:
                    reasons.append('%s（%s）馆内无可追上位路径，无限定词可用'
                                   % (concept.preflabel, concept.vocab))
                else:
                    blocked = []
                    for opt in options:
                        owner_uri = fixed_keys.get(opt.key)
                        owner = by_uri.get(owner_uri)
                        owner_label = owner.preflabel if owner else '另一改名项'
                        blocked.append('%s 已被同屏 %s 占用'
                                       % (opt.new_label, owner_label))
                    reasons.append('%s（%s）全部候选受限：%s'
                                   % (concept.preflabel, concept.vocab,
                                      '；'.join(blocked)))
            plan.unresolved.append(UnresolvedCluster(
                key, cluster, '；'.join(reasons)))
        return plan

    for uri, candidate in best['assignment'].items():
        if candidate is None:
            continue
        concept = by_uri[uri]
        plan.changes[uri] = Change(concept, candidate.new_label, candidate)
    return plan


def build_screens(screens_config, concepts_by_vocab, by_uri):
    """按同屏配置逐屏求解。"""
    _, vocab_names, screens = screens_config
    plans = {}
    for screen_name, vocabs in screens.items():
        members = [c for vocab in vocabs
                   for c in concepts_by_vocab.get(vocab, {}).values()]
        plans[screen_name] = resolve_screen(screen_name, members, by_uri)
    return plans, vocab_names


def apply_changes(graph, plan):
    """把改名落到核验后的图：旧正词降级 altLabel，附馆内溯源。"""
    for change in plan.changes.values():
        concept = change.concept
        old_literal = Literal(change.old_label, lang='zh')
        new_literal = Literal(change.new_label, lang='zh')
        graph.remove((concept.uri, SKOS.prefLabel, old_literal))
        graph.add((concept.uri, SKOS.prefLabel, new_literal))
        if (concept.uri, SKOS.altLabel, old_literal) not in graph:
            graph.add((concept.uri, SKOS.altLabel, old_literal))
        graph.add((concept.uri, UC_QUALIFIED_BY, change.candidate.ancestor))
        for route in change.candidate.paths:
            rendered = ' <- '.join(
                [concept.preflabel]
                + [by_uri_label(node, graph) for node in route])
            graph.add((concept.uri, UC_QUALIFIER_PATH,
                       Literal(rendered, lang='zh')))
        note = ('原正词“%s”降为 altLabel 继续可检索；限定词“%s”取自本词表'
                '上位路径，新增 %d 字'
                % (change.old_label, change.candidate.qualifier,
                   change.added_chars))
        graph.add((concept.uri, UC_CHANGE_NOTE, Literal(note, lang='zh')))


def by_uri_label(uri, graph):
    label = graph.value(uri, SKOS.prefLabel, any=True)
    return str(label) if label is not None else str(uri)
