import pytest
from rdflib import Dataset

import pyld.jsonld as jsonld


def test_compound_literal_direction_without_language():
    """
    Compound literals with rdf:direction should become JSON-LD value
    objects when rdfDirection is compound-literal.
    """
    input = """
    <http://example.com/a> <http://example.org/label> _:cl1 .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#value> "no language" .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#direction> "rtl" .
    """

    expected = [
        {
            '@id': 'http://example.com/a',
            'http://example.org/label': [
                {'@value': 'no language', '@direction': 'rtl'}
            ],
        }
    ]

    result = jsonld.from_rdf(input, {'rdfDirection': 'compound-literal'})

    assert result == expected

def test_compound_literal_direction_with_language():
    """
    Compound literals with rdf:language should preserve the language
    when rdfDirection is compound-literal.
    """
    input = """
    <http://example.com/a> <http://example.org/label> _:cl1 .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#value> "en-US" .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#language> "en-us" .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#direction> "rtl" .
    """

    expected = [
        {
            '@id': 'http://example.com/a',
            'http://example.org/label': [
                {
                    '@value': 'en-US',
                    '@language': 'en-us',
                    '@direction': 'rtl',
                }
            ],
        }
    ]

    result = jsonld.from_rdf(input, {'rdfDirection': 'compound-literal'})

    assert result == expected

def test_shared_compound_literal_blank_node_remains_node():
    """
    Compound literal blank nodes must only be decoded once when referenced.
    """
    input = """
    <http://example.com/a> <http://example.org/label> _:cl1 .
    <http://example.com/b> <http://example.org/label> _:cl1 .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#value> "shared" .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#direction> "rtl" .
    """

    expected = [
        {
            '@id': '_:cl1',
            'http://www.w3.org/1999/02/22-rdf-syntax-ns#direction': [
                {'@value': 'rtl'}
            ],
            'http://www.w3.org/1999/02/22-rdf-syntax-ns#value': [
                {'@value': 'shared'}
            ],
        },
        {
            '@id': 'http://example.com/a',
            'http://example.org/label': [{'@id': '_:cl1'}],
        },
        {
            '@id': 'http://example.com/b',
            'http://example.org/label': [{'@id': '_:cl1'}],
        },
    ]

    result = jsonld.from_rdf(input, {'rdfDirection': 'compound-literal'})

    assert result == expected

def test_compound_literal_invalid_direction_fails():
    """
    Invalid rdf:direction values in compound literals must fail.
    """
    input = """
    <http://example.com/a> <http://example.org/label> _:cl1 .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#value> "bad" .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#direction> "up" .
    """

    with pytest.raises(jsonld.JsonLdError) as exc:
        jsonld.from_rdf(input, {'rdfDirection': 'compound-literal'})

    assert exc.value.code == 'invalid base direction'

def test_compound_literal_invalid_value_fails():
    """
    Invalid rdf:value entries in compound literals must fail.
    """
    input = """
    <http://example.com/a> <http://example.org/label> _:cl1 .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#value> "one" .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#value> "two" .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#direction> "rtl" .
    """

    with pytest.raises(jsonld.JsonLdError) as exc:
        jsonld.from_rdf(input, {'rdfDirection': 'compound-literal'})

    assert exc.value.code == 'invalid value object'

def test_compound_literal_invalid_language_fails():
    """
    Invalid rdf:language values in compound literals must fail.
    """
    input = """
    <http://example.com/a> <http://example.org/label> _:cl1 .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#value> "bad lang" .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#language> "bad_lang" .
    _:cl1 <http://www.w3.org/1999/02/22-rdf-syntax-ns#direction> "rtl" .
    """

    with pytest.raises(jsonld.JsonLdError) as exc:
        jsonld.from_rdf(input, {'rdfDirection': 'compound-literal'})

    assert exc.value.code == 'invalid language-tagged string'


RDF_FIRST = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#first'
RDF_REST = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#rest'
RDF_NIL = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#nil'


def _graph(result, name):
    return next(node for node in result if node.get('@id') == name)


def test_unshared_complete_chain_still_becomes_list():
    """
    A chain that is referenced once, contains only list statements, and is
    not signed off or used elsewhere should collapse to a concise @list.
    """
    input = f"""
    <http://example.com/A> <http://example.org/route> _:x <http://example.com/gA> .
    _:x <{RDF_FIRST}> "one" <http://example.com/gA> .
    _:x <{RDF_REST}> _:y <http://example.com/gA> .
    _:y <{RDF_FIRST}> "two" <http://example.com/gA> .
    _:y <{RDF_REST}> <{RDF_NIL}> <http://example.com/gA> .
    """

    result = jsonld.from_rdf(input, {'format': 'application/n-quads'})

    graph = _graph(result, 'http://example.com/gA')['@graph']
    route = _graph(graph, 'http://example.com/A')['http://example.org/route']
    assert route == [{'@list': [{'@value': 'one'}, {'@value': 'two'}]}]


def test_signed_chain_node_keeps_identifier_and_graph_links():
    """
    A chain cell that an external index signs off by original blank node
    number must keep its identifier, and the same node must remain reachable
    from the graph that uses it as a detail node.
    """
    input = f"""
    <http://example.com/A> <http://example.org/route> _:x <http://example.com/gA> .
    _:x <{RDF_FIRST}> "one" <http://example.com/gA> .
    _:x <{RDF_REST}> _:y <http://example.com/gA> .
    _:y <{RDF_FIRST}> "two" <http://example.com/gA> .
    _:y <{RDF_REST}> <{RDF_NIL}> <http://example.com/gA> .
    <http://example.com/index> <http://example.org/signs> _:y .
    <http://example.com/W> <http://example.org/detail> _:y <http://example.com/gB> .
    _:y <http://example.org/status> "open" <http://example.com/gB> .
    """

    result = jsonld.from_rdf(input, {'format': 'application/n-quads'})

    graph_a = _graph(result, 'http://example.com/gA')['@graph']
    graph_b = _graph(result, 'http://example.com/gB')['@graph']
    index = _graph(result, 'http://example.com/index')

    # The chain is not anonymised: both cells retain their identifiers.
    head = _graph(graph_a, '_:x')
    assert head[RDF_REST] == [{'@id': '_:y'}]
    assert '_:y' in (node['@id'] for node in graph_a)
    signed = _graph(graph_a, '_:y')
    assert signed[RDF_FIRST] == [{'@value': 'two'}]
    assert signed[RDF_REST] == [{'@id': RDF_NIL}]

    # The index names the real cell, and graph B still asserts its properties.
    assert index['http://example.org/signs'] == [{'@id': '_:y'}]
    assert _graph(graph_b, '_:y')['http://example.org/status'] == [
        {'@value': 'open'}
    ]
    assert _graph(graph_b, 'http://example.com/W')['http://example.org/detail'] == [
        {'@id': '_:y'}
    ]
    assert sum(
        1
        for node in graph_a + graph_b + [index]
        for value in node.values()
        if isinstance(value, list)
        and any(isinstance(item, dict) and '@list' in item for item in value)
    ) == 0


def test_cross_graph_use_alone_protects_chain():
    """
    A chain cell used as a detail node in another graph has identity there,
    so the source graph may not turn it into an anonymous @list entry even
    without an extra sign-off statement.
    """
    input = f"""
    <http://example.com/A> <http://example.org/route> _:x <http://example.com/gA> .
    _:x <{RDF_FIRST}> "one" <http://example.com/gA> .
    _:x <{RDF_REST}> _:y <http://example.com/gA> .
    _:y <{RDF_FIRST}> "two" <http://example.com/gA> .
    _:y <{RDF_REST}> <{RDF_NIL}> <http://example.com/gA> .
    <http://example.com/W> <http://example.org/detail> _:y <http://example.com/gB> .
    _:y <http://example.org/status> "open" <http://example.com/gB> .
    """

    result = jsonld.from_rdf(input, {'format': 'application/n-quads'})

    graph_a = _graph(result, 'http://example.com/gA')['@graph']
    graph_b = _graph(result, 'http://example.com/gB')['@graph']
    assert _graph(graph_a, 'http://example.com/A')[
        'http://example.org/route'
    ] == [{'@id': '_:x'}]
    assert _graph(graph_a, '_:y')[RDF_REST] == [{'@id': RDF_NIL}]
    assert _graph(graph_b, '_:y')['http://example.org/status'] == [
        {'@value': 'open'}
    ]


def test_nested_lists_still_collapse_without_reprocessing():
    """
    Inner lists are converted before their enclosing list. The already
    converted inner head must not be processed again as an outer cell.
    """
    doc = {
        '@context': {
            'ex': 'http://example.com/',
            'items': {'@id': 'ex:items', '@container': '@list'},
        },
        'ex:A': {'items': [['a', 'b'], ['c']]},
    }
    nquads = jsonld.to_rdf(doc, {'format': 'application/n-quads'})

    result = jsonld.from_rdf(nquads, {'format': 'application/n-quads'})

    values = [
        value
        for node in result
        for value in node.get('http://example.com/items', [])
    ]
    assert values == [
        {
            '@list': [
                {'@list': [{'@value': 'a'}, {'@value': 'b'}]},
                {'@list': [{'@value': 'c'}]},
            ]
        }
    ]


def test_isolated_lookalike_chain_still_uses_list():
    """
    A second, shape-identical chain with no sign-off or outside reference in
    the same graph should still collapse to @list.
    """
    input = f"""
    <http://example.com/A> <http://example.org/route> _:x <http://example.com/gA> .
    _:x <{RDF_FIRST}> "one" <http://example.com/gA> .
    _:x <{RDF_REST}> _:y <http://example.com/gA> .
    _:y <{RDF_FIRST}> "two" <http://example.com/gA> .
    _:y <{RDF_REST}> <{RDF_NIL}> <http://example.com/gA> .
    <http://example.com/A> <http://example.org/isolated> _:u <http://example.com/gA> .
    _:u <{RDF_FIRST}> "a" <http://example.com/gA> .
    _:u <{RDF_REST}> _:v <http://example.com/gA> .
    _:v <{RDF_FIRST}> "b" <http://example.com/gA> .
    _:v <{RDF_REST}> <{RDF_NIL}> <http://example.com/gA> .
    <http://example.com/index> <http://example.org/signs> _:y .
    """

    result = jsonld.from_rdf(input, {'format': 'application/n-quads'})
    graph = _graph(result, 'http://example.com/gA')['@graph']
    subject = _graph(graph, 'http://example.com/A')

    assert subject['http://example.org/isolated'] == [
        {'@list': [{'@value': 'a'}, {'@value': 'b'}]}
    ]
    assert subject['http://example.org/route'] == [{'@id': '_:x'}]


def test_same_labels_from_separate_parser_scopes_do_not_couple():
    """
    Two files parsed into one dataset keep independent blank node identity,
    even when both print as _:x, so only the genuinely single-use chain is
    abbreviated.
    """
    first = f"""
    <http://example.com/A> <http://example.org/route> _:x <http://example.com/gA> .
    _:x <{RDF_FIRST}> "one" <http://example.com/gA> .
    _:x <{RDF_REST}> _:y <http://example.com/gA> .
    _:y <{RDF_FIRST}> "two" <http://example.com/gA> .
    _:y <{RDF_REST}> <{RDF_NIL}> <http://example.com/gA> .
    """
    second = f"""
    <http://example.com/W> <http://example.org/detail> _:x <http://example.com/gB> .
    _:x <http://example.org/status> "open" <http://example.com/gB> .
    """

    dataset = Dataset()
    dataset.parse(data=first, format='nquads')
    dataset.parse(data=second, format='nquads')

    result = jsonld.from_rdf(dataset)

    graph_a = _graph(result, 'http://example.com/gA')['@graph']
    graph_b = _graph(result, 'http://example.com/gB')['@graph']
    route = _graph(graph_a, 'http://example.com/A')['http://example.org/route']
    assert route == [{'@list': [{'@value': 'one'}, {'@value': 'two'}]}]

    detail = _graph(graph_b, 'http://example.com/W')['http://example.org/detail']
    assert len(detail) == 1
    detail_id = detail[0]['@id']
    assert _graph(graph_b, detail_id)['http://example.org/status'] == [
        {'@value': 'open'}
    ]


def test_signoff_in_one_file_does_not_block_other_file_list():
    """
    A signed cell in one parsed file is a different blank node from the
    identically printed label in another file. Each file's chain is complete
    and singly used on its own, so both collapse even though the labels match.
    """
    signed = f"""
    <http://example.com/A> <http://example.org/route> _:x <http://example.com/gA> .
    _:x <{RDF_FIRST}> "one" <http://example.com/gA> .
    _:x <{RDF_REST}> _:y <http://example.com/gA> .
    _:y <{RDF_FIRST}> "two" <http://example.com/gA> .
    _:y <{RDF_REST}> <{RDF_NIL}> <http://example.com/gA> .
    <http://example.com/index> <http://example.org/signs> _:y <http://example.com/gIndex> .
    <http://example.com/index> <http://example.org/graphName> <http://example.com/gA> <http://example.com/gIndex> .
    """
    free = f"""
    <http://example.com/C> <http://example.org/route> _:x <http://example.com/gC> .
    _:x <{RDF_FIRST}> "alpha" <http://example.com/gC> .
    _:x <{RDF_REST}> _:y <http://example.com/gC> .
    _:y <{RDF_FIRST}> "beta" <http://example.com/gC> .
    _:y <{RDF_REST}> <{RDF_NIL}> <http://example.com/gC> .
    """

    dataset = Dataset()
    dataset.parse(data=signed, format='nquads')
    dataset.parse(data=free, format='nquads')

    result = jsonld.from_rdf(dataset)

    signed_graph = _graph(result, 'http://example.com/gA')['@graph']
    free_graph = _graph(result, 'http://example.com/gC')['@graph']
    index_graph = _graph(result, 'http://example.com/gIndex')['@graph']
    index = _graph(index_graph, 'http://example.com/index')
    signed_cell = index['http://example.org/signs'][0]['@id']

    # The index names the signed file's own cell and its graph.
    assert signed_cell.startswith('_:')
    assert index['http://example.org/graphName'] == [
        {'@id': 'http://example.com/gA'}
    ]
    # The identically printed cell in gC is a different node: the free list
    # compacts, while the signed list keeps the indexed cell explicit.
    assert _graph(free_graph, 'http://example.com/C')[
        'http://example.org/route'
    ] == [{'@list': [{'@value': 'alpha'}, {'@value': 'beta'}]}]

    route = _graph(signed_graph, 'http://example.com/A')[
        'http://example.org/route'
    ]
    assert route == [{'@id': route[0]['@id']}]
    assert route[0]['@id'].startswith('_:')
    assert _graph(signed_graph, route[0]['@id'])[RDF_REST] == [
        {'@id': signed_cell}
    ]
    assert _graph(signed_graph, signed_cell)[RDF_REST] == [{'@id': RDF_NIL}]

