"""
Regression tests for the release-time contract rule checks.

Two flows are covered:

* the preflight ``RefResolver`` session which walks relative ``$ref``-style
  fragments, keeps going after a broken reference, and optionally caches the
  fetched document bodies;
* the release ``fastjsonschema.compile`` step which snapshots the directory at
  compile time and keeps accepting the value that was allowed back then even
  when the directory changes afterwards.

All document bodies are supplied by an in-memory directory through a local
handler registered for the empty scheme, so relative paths resolve the same
way as files in a local directory (see ``test_relative_ref_in_remote_schema_*``).

The same fragment name (``definitions/lot~1a``) is defined by several documents
with distinguishable allowed values, which lets every assertion identify which
document version actually answered.
"""

import copy
from urllib import parse as urlparse

import pytest

from fastjsonschema import (
    JsonSchemaDefinitionException,
    JsonSchemaValueException,
    RefResolver,
    compile,
)


# Distinguishable allowed values, one per document/version.
ROOT_VALUE = 'ROOT'
NORTH_A_VALUE = 'N'
NORTH_B_VALUE = 'N2'
SOUTH_V1_VALUE = 'S1'
SOUTH_V2_VALUE = 'S2'
EAST_VALUE = 'E1'
WEST_VALUE = 'W1'

LOT_A_FRAGMENT = '#/definitions/lot~1a'
# The north document stores a literal ``lot~b`` key; JSON Pointer unescapes
# ``~0`` back to ``~``, so this fragment is what reaches it.
LOT_TILDE_B_FRAGMENT = '#/definitions/lot~0b'
MISSING_FRAGMENT = '#/definitions/missing'


class LocalDirectory:
    """In-memory directory serving contract documents via a local handler.

    Every handler call is recorded so tests can independently check which
    concrete URI (the actual fetch address, after relative resolution) was
    requested and how many times each document body was taken.
    """

    def __init__(self, documents):
        self.documents = documents
        self.fetch_log = []
        # URIs whose body must fail to load until the failure is removed here.
        self.broken_documents = set()

    def handler(self, uri):
        self.fetch_log.append(uri)
        if uri in self.broken_documents:
            raise OSError('document temporarily unavailable: {}'.format(uri))
        try:
            return self.documents[uri]
        except KeyError as exc:
            raise FileNotFoundError('unknown document: {}'.format(uri)) from exc

    def as_handlers(self):
        return {'': self.handler}

    def fetch_count(self, uri):
        return self.fetch_log.count(uri)

    def repair(self, uri):
        self.broken_documents.discard(uri)


def enum_rule(value):
    return {'enum': [value]}


def contract_document(value):
    return {'definitions': {'lot/a': enum_rule(value)}}


def north_document(value_a=NORTH_A_VALUE, value_b=NORTH_B_VALUE):
    return {'definitions': {'lot/a': enum_rule(value_a), 'lot~b': enum_rule(value_b)}}


# A family of directory layouts. Each entry varies the nesting depth, the
# folder names used for the same-named fragment, and the relative path needed
# to reach a sibling document.
LAYOUTS = [
    {
        'id': 'flat',
        'main': 'main.json',
        'north': 'north/rules.json',
        'south': 'south/rules.json',
        'east': 'east/rules.json',
        'west': 'west/rules.json',
        'to_sibling': '../{folder}/rules.json',
    },
    {
        'id': 'deep',
        'main': 'root/contract/main.json',
        'north': 'root/contract/sites/north/rules.json',
        'south': 'root/contract/sites/south/rules.json',
        'east': 'root/contract/sites/east/rules.json',
        'west': 'root/contract/sites/west/rules.json',
        'to_sibling': '../{folder}/rules.json',
    },
    {
        'id': 'deeper',
        'main': 'root/a/b/c/main.json',
        'north': 'root/a/b/c/stations/north/rules.json',
        'south': 'root/a/b/c/stations/south/rules.json',
        'east': 'root/a/b/c/stations/east/rules.json',
        'west': 'root/a/b/c/stations/west/rules.json',
        'to_sibling': '../{folder}/rules.json',
    },
    {
        'id': 'reversed',
        # Same fragment owned by differently named folders, lookup order in the
        # tests starts from the south document instead of the north one.
        'main': 'workspace/main.json',
        'north': 'workspace/zones/north/rules.json',
        'south': 'workspace/zones/south/rules.json',
        'east': 'workspace/zones/east/rules.json',
        'west': 'workspace/zones/west/rules.json',
        'to_sibling': '../{folder}/rules.json',
    },
]


def build_directory(layout, south_value=SOUTH_V1_VALUE):
    documents = {
        layout['main']: contract_document(ROOT_VALUE),
        layout['north']: north_document(),
        layout['south']: contract_document(south_value),
        layout['east']: contract_document(EAST_VALUE),
        layout['west']: contract_document(WEST_VALUE),
    }
    return LocalDirectory(documents)


def sibling_ref(layout, origin, target, fragment):
    target_folder = target.rsplit('/', 1)[0].rsplit('/', 1)[-1]
    relative = layout['to_sibling'].format(folder=target_folder) + fragment
    # Independently verify the relative reference resolves to the intended
    # document address instead of silently hitting the wrong file.
    joined_uri, _ = urlparse.urldefrag(urlparse.urljoin(origin, relative))
    assert joined_uri == target, (
        '{}: relative ref {!r} from {} resolves to {}, expected {}'.format(
            layout['id'], relative, origin, joined_uri, target,
        )
    )
    return relative


def resolve(ref, resolver):
    """Enter a reference and return the resolved definition."""
    with resolver.resolving(ref) as definition:
        return definition


def assert_enum(definition, expected_value, label):
    assert definition == enum_rule(expected_value), (
        '{} resolved to {!r}, expected the rule allowing only {!r}'.format(
            label, definition, expected_value,
        )
    )


@pytest.mark.parametrize('layout', LAYOUTS, ids=[layout['id'] for layout in LAYOUTS])
def test_preflight_session_recovers_and_respects_cache(layout):
    directory = build_directory(layout)

    # 1. Snapshot the directory: compile a validator that only references the
    # south rules while the south document still allows S1.
    old_validator = compile(
        {'$ref': layout['south'] + LOT_A_FRAGMENT},
        handlers=directory.as_handlers(),
    )
    assert old_validator(SOUTH_V1_VALUE) == SOUTH_V1_VALUE
    with pytest.raises(JsonSchemaValueException):
        old_validator(SOUTH_V2_VALUE)

    # A fresh resolver for the interactive preflight session. An explicit
    # empty store keeps it isolated from the mutable default store.
    resolver = RefResolver.from_schema(
        directory.documents[layout['main']],
        handlers=directory.as_handlers(),
        store={},
    )
    # The main contract has no $id, so its root scope is the empty base URI.
    initial_scope = resolver.get_uri()
    # Fetches before this point (e.g. the compile step above) belong to other
    # resolver sessions and must not be counted against this preflight session.
    session_start = len(directory.fetch_log)

    def fetch_count_in_session(uri):
        return directory.fetch_log[session_start:].count(uri)

    # 2. From the main contract enter the north lot/a definition.
    assert_enum(
        resolve(layout['north'] + LOT_A_FRAGMENT, resolver),
        NORTH_A_VALUE,
        '{}: north lot/a'.format(layout['id']),
    )

    with resolver.resolving(layout['north'] + LOT_A_FRAGMENT):
        # 3. Still inside the north document, ask the south document for a
        # fragment that does not exist. The body is fetched, but the fragment
        # lookup fails and must exit only the inner query.
        missing_ref = sibling_ref(layout, layout['north'], layout['south'], MISSING_FRAGMENT)
        with pytest.raises(JsonSchemaDefinitionException, match='Unresolvable ref: missing'):
            resolve(missing_ref, resolver)
        assert resolver.get_uri() == layout['north'], (
            '{}: inner missing-fragment failure must restore the north scope, '
            'got {!r}'.format(layout['id'], resolver.get_uri())
        )

        # 4. A relative query right after the failed one must still be based on
        # the north document: its own literal lot~b key answers with N2.
        assert_enum(
            resolve(LOT_TILDE_B_FRAGMENT, resolver),
            NORTH_B_VALUE,
            '{}: north lot~b after inner failure'.format(layout['id']),
        )

        # 5. Cover a failure while taking the body itself. The east document is
        # temporarily broken at the handler level.
        east_ref = sibling_ref(layout, layout['north'], layout['east'], LOT_A_FRAGMENT)
        directory.broken_documents.add(layout['east'])
        with pytest.raises(OSError):
            resolve(east_ref, resolver)
        assert resolver.get_uri() == layout['north'], (
            '{}: body fetch failure must restore the north scope, got {!r}'.format(
                layout['id'], resolver.get_uri(),
            )
        )

        # 6. Removing the failure in the handler is enough; the failed body is
        # not negatively cached and retries against the same address.
        directory.repair(layout['east'])
        assert_enum(
            resolve(east_ref, resolver),
            EAST_VALUE,
            '{}: east lot/a after handler repair'.format(layout['id']),
        )
        assert fetch_count_in_session(layout['east']) == 2, (
            '{}: east body must be attempted twice (failed attempt + retry), '
            'got {} attempts'.format(
                layout['id'], fetch_count_in_session(layout['east']),
            )
        )

        # 7. Successful lookup, then return to the parent (north) scope.
        west_ref = sibling_ref(layout, layout['north'], layout['west'], LOT_A_FRAGMENT)
        assert_enum(resolve(west_ref, resolver), WEST_VALUE, '{}: west lot/a'.format(layout['id']))
        assert resolver.get_uri() == layout['north'], (
            '{}: must be back at the north scope after a successful sibling '
            'query, got {!r}'.format(layout['id'], resolver.get_uri())
        )

    # Leaving the north block returns to the main contract scope.
    assert resolver.get_uri() == initial_scope

    # 8. Change the south allowed value in the directory.
    directory.documents[layout['south']] = contract_document(SOUTH_V2_VALUE)

    # 9. Cached preflight: within this session the south body was fetched
    # exactly once (during the missing-fragment query) and keeps answering with
    # the old S1 value.
    south_fetches_before = fetch_count_in_session(layout['south'])
    assert south_fetches_before == 1, (
        '{}: south body should have been taken once in this session, got {}'.format(
            layout['id'], south_fetches_before,
        )
    )
    assert_enum(
        resolve(layout['south'] + LOT_A_FRAGMENT, resolver),
        SOUTH_V1_VALUE,
        '{}: cached south lot/a after mutation'.format(layout['id']),
    )
    assert fetch_count_in_session(layout['south']) == south_fetches_before, (
        '{}: cached run must not take the south body again'.format(layout['id'])
    )

    # 10. The main contract's own fragment never goes through the handler.
    assert_enum(
        resolve(LOT_A_FRAGMENT, resolver),
        ROOT_VALUE,
        '{}: main lot/a in cached run'.format(layout['id']),
    )
    assert fetch_count_in_session(layout['main']) == 0, (
        '{}: the main contract body must never be fetched'.format(layout['id'])
    )

    # 11. A cache-disabled preflight session takes the south body again and now
    # reads S2, while the main contract still answers ROOT.
    uncached = RefResolver.from_schema(
        directory.documents[layout['main']],
        handlers=directory.as_handlers(),
        store={},
        cache=False,
    )
    uncached_log_before = len(directory.fetch_log)
    assert_enum(
        resolve(layout['south'] + LOT_A_FRAGMENT, uncached),
        SOUTH_V2_VALUE,
        '{}: uncached south lot/a after mutation'.format(layout['id']),
    )
    assert len(directory.fetch_log) == uncached_log_before + 1, (
        '{}: cache=False must take the south body once more'.format(layout['id'])
    )
    assert directory.fetch_log[-1] == layout['south'], (
        '{}: uncached fetch hit the wrong address: {!r}'.format(
            layout['id'], directory.fetch_log[-1],
        )
    )
    assert_enum(
        resolve(LOT_A_FRAGMENT, uncached),
        ROOT_VALUE,
        '{}: main lot/a in uncached run'.format(layout['id']),
    )

    # 12. A validator compiled from the mutated directory only accepts S2; the
    # previously compiled validator still only accepts S1.
    new_validator = compile(
        {'$ref': layout['south'] + LOT_A_FRAGMENT},
        handlers=directory.as_handlers(),
    )
    assert new_validator(SOUTH_V2_VALUE) == SOUTH_V2_VALUE
    with pytest.raises(JsonSchemaValueException):
        new_validator(SOUTH_V1_VALUE)
    assert old_validator(SOUTH_V1_VALUE) == SOUTH_V1_VALUE
    with pytest.raises(JsonSchemaValueException):
        old_validator(SOUTH_V2_VALUE)


@pytest.mark.parametrize('layout', LAYOUTS, ids=[layout['id'] for layout in LAYOUTS])
def test_missing_fragment_does_not_cache_body_or_break_followup(layout):
    directory = build_directory(layout)
    resolver = RefResolver.from_schema(
        directory.documents[layout['main']],
        handlers=directory.as_handlers(),
        store={},
    )

    with resolver.resolving(layout['north'] + LOT_A_FRAGMENT):
        missing_ref = sibling_ref(layout, layout['north'], layout['south'], MISSING_FRAGMENT)
        with pytest.raises(JsonSchemaDefinitionException):
            resolve(missing_ref, resolver)

        # The body was fetched for the failed fragment lookup.
        assert directory.fetch_log == [layout['north'], layout['south']]

        # A later valid fragment in the same south document reuses the cached
        # body and resolves without another fetch.
        assert_enum(
            resolve(
                sibling_ref(layout, layout['north'], layout['south'], LOT_A_FRAGMENT),
                resolver,
            ),
            SOUTH_V1_VALUE,
            '{}: south lot/a after missing fragment'.format(layout['id']),
        )
        assert directory.fetch_log == [layout['north'], layout['south']], (
            '{}: fetched addresses {!r} do not match the expected sequence'.format(
                layout['id'], directory.fetch_log,
            )
        )


@pytest.mark.parametrize('layout', LAYOUTS, ids=[layout['id'] for layout in LAYOUTS])
def test_body_fetch_failure_is_retriable_without_polluting_scope(layout):
    directory = build_directory(layout)
    directory.broken_documents.add(layout['east'])
    resolver = RefResolver.from_schema(
        directory.documents[layout['main']],
        handlers=directory.as_handlers(),
        store={},
    )

    with resolver.resolving(layout['north'] + LOT_A_FRAGMENT):
        east_ref = sibling_ref(layout, layout['north'], layout['east'], LOT_A_FRAGMENT)

        # The first attempts fail while taking the body; the session survives
        # and keeps resolving relative to the north document in between.
        for attempt in (1, 2):
            with pytest.raises(OSError):
                resolve(east_ref, resolver)
            assert resolver.get_uri() == layout['north']
            assert directory.fetch_log[-1] == layout['east'], (
                '{}: attempt {} did not request the east body at {}'.format(
                    layout['id'], attempt, layout['east'],
                )
            )

        directory.repair(layout['east'])
        assert_enum(
            resolve(east_ref, resolver),
            EAST_VALUE,
            '{}: east lot/a after repair'.format(layout['id']),
        )
        assert directory.fetch_count(layout['east']) == 3
        assert resolver.get_uri() == layout['north']


@pytest.mark.parametrize('layout', LAYOUTS, ids=[layout['id'] for layout in LAYOUTS])
def test_lookup_order_between_documents_sharing_fragment_name(layout):
    # Both stations define definitions/lot~1a; only the addressed document may
    # answer, regardless of the order in which the documents are visited.
    directory = build_directory(layout)
    resolver = RefResolver.from_schema(
        directory.documents[layout['main']],
        handlers=directory.as_handlers(),
        store={},
    )

    ordered_refs = [
        (layout['south'], SOUTH_V1_VALUE),
        (layout['north'], NORTH_A_VALUE),
        (layout['east'], EAST_VALUE),
        (layout['west'], WEST_VALUE),
    ]
    for address, expected in ordered_refs:
        assert_enum(
            resolve(address + LOT_A_FRAGMENT, resolver),
            expected,
            '{}: forward order {}'.format(layout['id'], address),
        )

    for address, expected in reversed(ordered_refs):
        assert_enum(
            resolve(address + LOT_A_FRAGMENT, resolver),
            expected,
            '{}: reverse order {}'.format(layout['id'], address),
        )

    # Each body was taken exactly once even though each is read in both orders.
    for address, _ in ordered_refs:
        assert directory.fetch_count(address) == 1, (
            '{}: {} fetched {} times, expected once'.format(
                layout['id'], address, directory.fetch_count(address),
            )
        )

    # Mutating one document must not change the answers of its same-named peers.
    directory.documents[layout['south']] = contract_document(SOUTH_V2_VALUE)
    assert_enum(
        resolve(layout['north'] + LOT_A_FRAGMENT, resolver),
        NORTH_A_VALUE,
        '{}: north lot/a unaffected by south mutation'.format(layout['id']),
    )
    assert_enum(
        resolve(layout['south'] + LOT_A_FRAGMENT, resolver),
        SOUTH_V1_VALUE,
        '{}: south lot/a still cached at S1'.format(layout['id']),
    )


def test_resolver_does_not_mutate_contract_documents():
    layout = LAYOUTS[0]
    directory = build_directory(layout)
    main_before = copy.deepcopy(directory.documents[layout['main']])
    north_before = copy.deepcopy(directory.documents[layout['north']])

    resolver = RefResolver.from_schema(
        directory.documents[layout['main']],
        handlers=directory.as_handlers(),
        store={},
    )
    with resolver.resolving(layout['north'] + LOT_A_FRAGMENT):
        resolve(sibling_ref(layout, layout['north'], layout['south'], LOT_A_FRAGMENT), resolver)

    assert directory.documents[layout['main']] == main_before
    assert directory.documents[layout['north']] == north_before
