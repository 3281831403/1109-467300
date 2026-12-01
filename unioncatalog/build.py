# -*- coding: utf-8 -*-
"""联合目录构建入口。

用法：
    python -m unioncatalog.build

产物（写入 unioncatalog/out/）：
- unioncatalog.ttl      合并后的 SKOS 联合目录（含改名、旧正词 altLabel、溯源）；
- change-report.csv     每列实际改名理由，或无法解除的碰撞；
- search-preflabels.csv 新增的检索偏好词表（含检索键与已查旧名）。
"""

import csv
import os

from rdflib import Graph

from .gate import (
    run_skosify_gate,
    load_concepts,
    load_screens_config,
)
from .catalog import build_screens, apply_changes
from .normalize import search_key

HERE = os.path.dirname(os.path.abspath(__file__))
VOCAB_DIR = os.path.join(HERE, 'vocab')
CONFIG_PATH = os.path.join(HERE, 'screens.cfg')
OUT_DIR = os.path.join(HERE, 'out')

VOCAB_FILES = [
    ('hydraulic', os.path.join(VOCAB_DIR, 'hydraulic.ttl')),
    ('safety', os.path.join(VOCAB_DIR, 'safety.ttl')),
    ('archive', os.path.join(VOCAB_DIR, 'archive.ttl')),
]


def build():
    os.makedirs(OUT_DIR, exist_ok=True)
    screens_config = load_screens_config(CONFIG_PATH)

    graphs = {}
    concepts_by_vocab = {}
    by_uri = {}
    for vocab, path in VOCAB_FILES:
        graph = run_skosify_gate(path)
        graphs[vocab] = graph
        concepts = load_concepts(graph, vocab)
        concepts_by_vocab[vocab] = concepts
        by_uri.update(concepts)

    plans, vocab_names = build_screens(screens_config, concepts_by_vocab, by_uri)

    # 把改名落到各词表图，再合并为联合目录
    merged = Graph()
    for vocab, graph in graphs.items():
        for plan in plans.values():
            touched = [change for change in plan.changes.values()
                       if change.concept.vocab == vocab]
            if touched:
                local = ScreenPlanView(plan, touched)
                apply_changes(graph, local)
        merged += graph

    ttl_path = os.path.join(OUT_DIR, 'unioncatalog.ttl')
    for prefix, uri in (
            ('hyd', 'http://example.org/hydraulic#'),
            ('saf', 'http://example.org/safety#'),
            ('arc', 'http://example.org/archive#'),
            ('uc', 'http://example.org/unioncatalog#')):
        merged.bind(prefix, uri)
    merged.serialize(destination=ttl_path, format='turtle')

    report_path = os.path.join(OUT_DIR, 'change-report.csv')
    with open(report_path, 'w', encoding='utf-8-sig', newline='') as fp:
        writer = csv.writer(fp)
        writer.writerow(['同屏', '机构', '概念URI', '原正词', '新偏好词',
                         '新增字符数', '限定上位URI', '限定词', '馆内溯源路径',
                         '理由或无法解除的碰撞'])
        for screen_name in sorted(plans):
            plan = plans[screen_name]
            frozen_by_key = {
                search_key(cluster[0].preflabel):
                any(c.frozen for c in cluster)
                for cluster in plan.clusters}
            for uri in sorted(plan.changes):
                change = plan.changes[uri]
                concept = change.concept
                routes = ' | '.join(
                    ' <- '.join(by_uri[node].preflabel
                                for node in [concept.uri] + route)
                    for route in change.candidate.paths)
                if frozen_by_key.get(search_key(change.old_label)):
                    cause = '钉死项不可改'
                else:
                    cause = '对侧概念馆内无可追上位路径、无法避让'
                writer.writerow([
                    screen_name,
                    vocab_names[concept.vocab],
                    concept.uri,
                    change.old_label,
                    change.new_label,
                    change.added_chars,
                    change.candidate.ancestor,
                    change.candidate.qualifier,
                    routes,
                    '同屏检索键“%s”撞名；%s，本概念取本词表真实上位'
                    '“%s”加限定；原正词降为 altLabel 继续可检索'
                    % (search_key(change.old_label), cause,
                       change.candidate.qualifier),
                ])
            for unresolved in plan.unresolved:
                for concept in unresolved.concepts:
                    writer.writerow([
                        screen_name,
                        vocab_names[concept.vocab],
                        concept.uri,
                        concept.preflabel,
                        '',
                        '',
                        '',
                        '',
                        '',
                        '无法解除：%s' % unresolved.reason,
                    ])

    index_path = os.path.join(OUT_DIR, 'search-preflabels.csv')
    with open(index_path, 'w', encoding='utf-8-sig', newline='') as fp:
        writer = csv.writer(fp)
        writer.writerow(['同屏', '机构', '概念URI', '新偏好词', '检索键',
                         '已查旧名(altLabel/hiddenLabel)', '状态'])
        for screen_name in sorted(plans):
            plan = plans[screen_name]
            unresolved_uris = {c.uri for u in plan.unresolved for c in u.concepts}
            for concept in plan.concepts:
                change = plan.changes.get(concept.uri)
                new_label = change.new_label if change else concept.preflabel
                old_names = sorted(concept.altlabels | concept.hiddenlabels)
                if change:
                    old_names = sorted(set(old_names) | {change.old_label})
                status = '改名' if change else (
                    '碰撞未解除' if concept.uri in unresolved_uris else '保留')
                writer.writerow([
                    screen_name,
                    vocab_names[concept.vocab],
                    concept.uri,
                    new_label,
                    search_key(new_label),
                    '；'.join(old_names),
                    status,
                ])

    return plans, ttl_path, report_path, index_path


class ScreenPlanView(object):
    """apply_changes 只需要 changes 字段的最小视图。"""

    def __init__(self, plan, changes):
        self.changes = {change.concept.uri: change for change in changes}


def main():
    plans, ttl_path, report_path, index_path = build()
    for screen_name, plan in sorted(plans.items()):
        print('屏 %s：概念 %d，改名 %d，增字 %d，未解除 %d'
              % (screen_name, len(plan.concepts), plan.changed_count,
                 plan.added_chars, len(plan.unresolved)))
    print('写出：%s' % ttl_path)
    print('写出：%s' % report_path)
    print('写出：%s' % index_path)


if __name__ == '__main__':
    main()
