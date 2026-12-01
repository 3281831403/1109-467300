# -*- coding: utf-8 -*-
"""Skosify 核验闸门与词表装载。

每个机构词表先整体过一遍 skosify.skosify，复用其标签核验：
- S14 preflabel_uniqueness：每语言至多一条 prefLabel；
- S13 label_overlap(fix=True)：prefLabel/altLabel/hiddenLabel 重叠时删次属性；
- transform_labels：去空白、补默认语言。
核验通过后的图才允许进入联合目录的同屏消歧。
"""

import logging
from configparser import ConfigParser

from rdflib import Literal, URIRef
from rdflib.namespace import RDF, SKOS

import skosify

FROZEN = URIRef('http://example.org/unioncatalog#frozen')


class Concept(object):
    """一个概念在联合目录里所需的最小信息。"""

    def __init__(self, uri, vocab, scheme, preflabel, altlabels=None,
                 hiddenlabels=None, broaders=None, frozen=False):
        self.uri = uri
        self.vocab = vocab
        self.scheme = scheme
        self.preflabel = preflabel
        self.altlabels = set(altlabels or [])
        self.hiddenlabels = set(hiddenlabels or [])
        self.broaders = set(broaders or [])
        self.frozen = frozen

    def __repr__(self):
        return 'Concept(%s, %r)' % (self.uri, self.preflabel)


def run_skosify_gate(source):
    """对单个词表文件跑 Skosify 全流程，返回核验后的 Graph。"""
    logging.info('Skosify 标签核验闸门：%s', source)
    return skosify.skosify(source)


def _zh_labels(graph, subject, predicate):
    return [str(o) for o in graph.objects(subject, predicate)
            if isinstance(o, Literal) and (o.language or '').startswith('zh')]


def load_concepts(graph, vocab):
    """从核验后的图读出全部概念（仅取 zh 标签）。"""
    concepts = {}
    for uri in graph.subjects(RDF.type, SKOS.Concept):
        scheme = graph.value(uri, SKOS.inScheme, any=True)
        prefs = _zh_labels(graph, uri, SKOS.prefLabel)
        if not prefs:
            continue
        concepts[uri] = Concept(
            uri=uri,
            vocab=vocab,
            scheme=scheme,
            preflabel=sorted(prefs)[0],
            altlabels=_zh_labels(graph, uri, SKOS.altLabel),
            hiddenlabels=_zh_labels(graph, uri, SKOS.hiddenLabel),
            broaders=set(graph.objects(uri, SKOS.broader)),
            frozen=(uri, FROZEN, Literal(True)) in graph,
        )
    return concepts


def load_screens_config(path):
    """读同屏配置，返回 (scheme->vocab, vocab->机构名, 屏->vocab 列表)。"""
    parser = ConfigParser()
    parser.read(path, encoding='utf-8')
    scheme_to_vocab = dict(parser.items('schemes'))
    vocab_names = dict(parser.items('names'))
    screens = {}
    for screen, raw in parser.items('screens'):
        screens[screen] = [part.strip() for part in raw.split(',') if part.strip()]
    return scheme_to_vocab, vocab_names, screens
