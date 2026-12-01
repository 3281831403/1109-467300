# encoding=utf-8
import os

from rdflib import Graph, Literal, URIRef
from rdflib.namespace import RDF, SKOS

from unioncatalog import search_key
from unioncatalog.gate import Concept, load_concepts, run_skosify_gate
from unioncatalog.catalog import resolve_screen, apply_changes

HYD = URIRef('http://example.org/hydraulic#')
SAF = URIRef('http://example.org/safety#')
ARC = URIRef('http://example.org/archive#')
FROZEN = URIRef('http://example.org/unioncatalog#frozen')

HERE = os.path.dirname(os.path.abspath(__file__))
VOCAB = os.path.join(os.path.dirname(HERE), 'unioncatalog', 'vocab')


def test_search_key_traditional_and_fullwidth():
    # 繁简、全半角、大小写、空白折叠后同键
    assert search_key('幫浦') == search_key('帮浦')
    assert search_key('ＰＵＭＰ') == search_key('pump')
    assert search_key('阀（Ａ）') == search_key('阀(a)')
    assert search_key('阀 (A)') == search_key('阀(A)')
    assert search_key('設備泵') == search_key('设备泵')
    # 不同名仍不同键
    assert search_key('仓储泵') != search_key('设备泵')


def _concept(uri, vocab, label, broaders=(), frozen=False):
    return Concept(uri, vocab, URIRef(str(uri) + '_scheme'), label,
                   broaders=set(broaders), frozen=frozen)


def test_pump_collision_frozen_kept_safety_moves_to_equipment():
    # 场景一：液压泵钉死“泵”，安全馆泵有 仓储/设备 两条上位；
    # 同屏已另有“仓储泵”，故“仓储泵”键被占，只能选“设备泵”
    hyd_pump = _concept(HYD + 'pump', 'hydraulic', '泵',
                        broaders=[HYD + 'equipment'], frozen=True)
    hyd_equipment = _concept(HYD + 'equipment', 'hydraulic', '液压设备')
    hyd_warehousepump = _concept(HYD + 'warehousepump', 'hydraulic', '仓储泵',
                                 broaders=[HYD + 'warehouse'])
    saf_equipment = _concept(SAF + 'equipment', 'safety', '设备')
    saf_warehouse = _concept(SAF + 'warehouse', 'safety', '仓储')
    saf_pump = _concept(SAF + 'pump', 'safety', '泵',
                        broaders=[SAF + 'warehouse', SAF + 'equipment'])
    by_uri = {c.uri: c for c in (
        hyd_pump, hyd_equipment, hyd_warehousepump,
        saf_equipment, saf_warehouse, saf_pump)}

    plan = resolve_screen('main', list(by_uri.values()), by_uri)

    assert plan.unresolved == []
    assert plan.changed_count == 1
    change = plan.changes[SAF + 'pump']
    assert change.new_label == '设备泵'
    assert change.added_chars == 2
    # 钉死项不动
    assert HYD + 'pump' not in plan.changes
    # 溯源：能点回馆内路径，两条路径都记录但不产生第二个限定值
    ancestor_uris = {candidate.ancestor for candidate in [change.candidate]}
    assert ancestor_uris == {SAF + 'equipment'}
    paths = change.candidate.paths
    assert all(SAF + 'equipment' in route for route in paths)


def test_duplicate_qualifier_value_via_two_paths_is_single_option():
    # 同一真实限定值（同 URI）经两条上位路径到达，只算一个候选，
    # 路径出处不得变成另一种搜索词
    top = _concept(SAF + 'equipment', 'safety', '设备')
    mid_a = _concept(SAF + 'midA', 'safety', '中间甲', broaders=[top.uri])
    mid_b = _concept(SAF + 'midB', 'safety', '中间乙', broaders=[top.uri])
    pump = _concept(SAF + 'pump', 'safety', '泵',
                    broaders=[mid_a.uri, mid_b.uri])
    by_uri = {c.uri: c for c in (top, mid_a, mid_b, pump)}
    plan = resolve_screen('s', [pump], by_uri)
    # 无碰撞 -> 不改名，且候选枚举中设备只出现一次
    from unioncatalog.catalog import _candidates
    labels = [cand.qualifier for cand in _candidates(pump, by_uri)]
    assert labels.count('设备') == 1


def test_separate_screens_do_not_force_rename():
    # 档案馆屏自己有“设备泵”，与主屏安全馆改名后的“设备泵”不共屏，
    # 档案馆的“泵”不与任何同屏概念撞键，故不改
    arc_equipment = _concept(ARC + 'equipment', 'archive', '設備')
    arc_pump = _concept(ARC + 'pump', 'archive', '泵',
                        broaders=[ARC + 'equipment'])
    arc_wp = _concept(ARC + 'warehousepump', 'archive', '設備泵',
                      broaders=[ARC + 'equipment'])
    by_uri = {c.uri: c for c in (arc_equipment, arc_pump, arc_wp)}
    plan = resolve_screen('archive', list(by_uri.values()), by_uri)
    assert plan.changes == {}
    assert plan.unresolved == []


def test_unresolvable_when_all_qualifiers_blocked_and_one_frozen():
    # 钉死的“泵”占住原键；安全馆泵唯一候选“设备泵”又被同屏固定项占住，
    # 保留原名和加限定都不可行 -> 无法解除
    hyd_pump = _concept(HYD + 'pump', 'hydraulic', '泵', frozen=True)
    hyd_blocker = _concept(HYD + 'blocker', 'hydraulic', '设备泵')
    saf_equipment = _concept(SAF + 'equipment', 'safety', '设备')
    saf_pump = _concept(SAF + 'pump', 'safety', '泵',
                        broaders=[SAF + 'equipment'])
    by_uri = {c.uri: c for c in (hyd_pump, hyd_blocker, saf_equipment, saf_pump)}
    plan = resolve_screen('main', list(by_uri.values()), by_uri)
    assert plan.changed_count == 0
    assert len(plan.unresolved) == 1
    assert '钉死' in plan.unresolved[0].reason
    assert '设备泵' in plan.unresolved[0].reason


def test_apply_changes_keeps_old_preflabel_as_altlabel():
    graph = Graph()
    equipment = _concept(SAF + 'equipment', 'safety', '设备')
    pump = _concept(SAF + 'pump', 'safety', '泵', broaders=[SAF + 'equipment'])
    by_uri = {c.uri: c for c in (equipment, pump)}
    graph.add((pump.uri, RDF.type, SKOS.Concept))
    graph.add((pump.uri, SKOS.prefLabel, Literal('泵', lang='zh')))
    graph.add((equipment.uri, RDF.type, SKOS.Concept))
    graph.add((equipment.uri, SKOS.prefLabel, Literal('设备', lang='zh')))

    plan = resolve_screen('main', [pump, equipment], by_uri)
    # 单概念无碰撞，构造一次人为碰撞来验证落图逻辑
    other = _concept(HYD + 'pump', 'hydraulic', '泵', frozen=True)
    by_uri[other.uri] = other
    plan = resolve_screen('main', [pump, equipment, other], by_uri)
    assert plan.changed_count == 1

    apply_changes(graph, plan)
    assert (pump.uri, SKOS.prefLabel, Literal('设备泵', lang='zh')) in graph
    assert (pump.uri, SKOS.altLabel, Literal('泵', lang='zh')) in graph
    assert (pump.uri, SKOS.prefLabel, Literal('泵', lang='zh')) not in graph


def test_skosify_gate_on_example_vocabs():
    # 端到端：三张样例词表均通过 Skosify 标签核验闸门并可装载
    for name in ('hydraulic', 'safety', 'archive'):
        graph = run_skosify_gate(os.path.join(VOCAB, name + '.ttl'))
        concepts = load_concepts(graph, name)
        assert concepts
        for concept in concepts.values():
            # S14：每概念 zh prefLabel 只剩一条
            prefs = list(graph.objects(concept.uri, SKOS.prefLabel))
            zh_prefs = [lit for lit in prefs
                        if (lit.language or '').startswith('zh')]
            assert len(zh_prefs) == 1


def test_end_to_end_build_outputs():
    from unioncatalog.build import build
    plans, ttl_path, report_path, index_path = build()
    assert os.path.isfile(ttl_path)
    assert os.path.isfile(report_path)
    assert os.path.isfile(index_path)

    main_plan = plans['main']
    assert main_plan.changed_count == 2
    assert main_plan.changes[SAF + 'pump'].new_label == '设备泵'
    # 阀：繁体全角“閥（Ａ）”与半角“阀(A)”同键，无上位者保留，有上位者避让
    valve_change = main_plan.changes[SAF + 'valve']
    assert valve_change.old_label == '閥（Ａ）'
    assert valve_change.new_label == '设备閥（Ａ）'
    # 最少改名优先：液压馆钉死项与无上位的液压阀零改动
    assert main_plan.added_chars == 4

    archive_plan = plans['archive']
    assert archive_plan.changed_count == 0

    merged = Graph()
    merged.parse(ttl_path, format='turtle')
    # 联合目录内同屏检索键不再撞名（跨屏允许相同）
    main_vocabs = ('hydraulic', 'safety')
    seen = {}
    for concept in [c for p in plans.values() for c in p.concepts]:
        if concept.vocab not in main_vocabs:
            continue
        change = main_plan.changes.get(concept.uri)
        label = change.new_label if change else concept.preflabel
        key = search_key(label)
        assert key not in seen, (key, label, seen.get(key))
        seen[key] = concept.uri
