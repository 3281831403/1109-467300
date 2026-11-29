import pytest

from fastjsonschema import (
    DefaultReferencePolicy,
    ReferenceDeniedException,
    ReferenceTransportException,
    RefResolver,
    ResourceIdentityConflictException,
    RestrictiveReferencePolicy,
    TransportResponse,
    compile,
)
from fastjsonschema.draft07 import CodeGeneratorDraft07


HOST = 'https://contracts.example'
CURRENT = HOST + '/current'
ARCHIVE = HOST + '/archive'
LIVE = HOST + '/release/live/main.json'
ARCHIVE_FINAL = HOST + '/release/archive/main.json'
IDENTITY = HOST + '/canonical/r1.json'
PART = HOST + '/canonical/part.json'
ARCHIVE_PART = HOST + '/canonical/archive-part.json'
EVIL = 'https://evil.example/release/main.json'


def live_main():
    return {
        '$schema': 'http://json-schema.org/draft-07/schema',
        '$id': '../../canonical/r1.json',
        'type': 'object',
        'properties': {
            'currency': {'$ref': 'part.json#/definitions/currency'},
        },
    }


def part_cny():
    return {
        '$schema': 'http://json-schema.org/draft-07/schema',
        'definitions': {'currency': {'type': 'string', 'enum': ['CNY']}},
    }


def archive_main():
    return {
        '$schema': 'http://json-schema.org/draft-07/schema',
        '$id': '../../canonical/r1.json',
        'type': 'object',
        'properties': {
            'currency': {'$ref': 'archive-part.json#/definitions/currency'},
        },
    }


def archive_part_usd():
    return {
        '$schema': 'http://json-schema.org/draft-07/schema',
        'definitions': {'currency': {'type': 'string', 'enum': ['USD']}},
    }


class LocalTransport:
    """Local transport double: redirects are returned, never followed."""

    def __init__(self, routes):
        self.routes = dict(routes)
        self.requested = []

    def __call__(self, uri):
        self.requested.append(uri)
        if uri not in self.routes:
            raise ConnectionError('no local route for {}'.format(uri))
        return self.routes[uri]

    @staticmethod
    def document(uri, doc):
        return TransportResponse.json_document(uri, doc)

    @staticmethod
    def redirect(uri, target):
        return TransportResponse.redirect(uri, target)


def make_policy(transport, **kwargs):
    kwargs.setdefault('allowed_prefixes', (HOST + '/',))
    return RestrictiveReferencePolicy(transport=transport, **kwargs)


def contract(*refs):
    return {
        '$schema': 'http://json-schema.org/draft-07/schema',
        'type': 'object',
        'properties': {str(index): {'$ref': ref} for index, ref in enumerate(refs)},
    }


def routes(archive_target):
    return {
        CURRENT: LocalTransport.redirect(CURRENT, '/release/live/main.json'),
        ARCHIVE: LocalTransport.redirect(ARCHIVE, archive_target),
        LIVE: LocalTransport.document(LIVE, live_main()),
        PART: LocalTransport.document(PART, part_cny()),
        ARCHIVE_FINAL: LocalTransport.document(ARCHIVE_FINAL, archive_main()),
        ARCHIVE_PART: LocalTransport.document(ARCHIVE_PART, archive_part_usd()),
    }


def test_redirect_relative_id_and_declared_identity_based_resolution():
    transport = LocalTransport(routes(LIVE))
    validator = compile(contract(CURRENT), policy=make_policy(transport))

    assert PART in transport.requested
    assert (HOST + '/release/live/part.json') not in transport.requested

    data = {'0': {'currency': 'CNY'}}
    assert validator(data) == data
    with pytest.raises(Exception):
        validator({'0': {'currency': 'USD'}})

    sources = validator.sources
    assert len(sources) == 2
    main = next(source for source in sources if source.identity == IDENTITY)
    assert main.entry_points == [CURRENT, LIVE, IDENTITY]
    assert PART in main.subresources
    trace = main.fetches[0]
    assert trace.requested_uri == CURRENT
    assert trace.final_uri == LIVE
    assert trace.redirect_chain == (CURRENT, LIVE)


def test_relative_id_is_based_on_final_response_address_not_request():
    # A bare relative id resolves differently against /current vs the final
    # /release/live/main.json, so this pins the required base.
    final_based_identity = HOST + '/release/live/r1.json'
    request_based_identity = HOST + '/r1.json'
    document = {'$id': 'r1.json', 'type': 'string'}
    transport = LocalTransport({
        CURRENT: LocalTransport.redirect(CURRENT, '/release/live/main.json'),
        LIVE: LocalTransport.document(LIVE, document),
    })
    validator = compile(contract(CURRENT), policy=make_policy(transport))
    source = validator.sources[0]
    assert source.identity == final_based_identity
    assert source.identity != request_based_identity


def test_every_entry_point_resolves_to_the_same_rule():
    transport = LocalTransport(routes(LIVE))
    validator = compile(contract(CURRENT, LIVE, IDENTITY), policy=make_policy(transport))

    assert transport.requested == [CURRENT, LIVE, PART]
    assert IDENTITY not in transport.requested

    for index in range(3):
        data = {str(index): {'currency': 'CNY'}}
        assert validator(data) == data
        with pytest.raises(Exception):
            validator({str(index): {'currency': 'USD'}})


def test_same_fragment_from_any_entry_point_uses_one_rule():
    transport = LocalTransport(routes(LIVE))
    fragment = '#/properties/currency'
    validator = compile(
        contract(CURRENT + fragment, LIVE + fragment, IDENTITY + fragment),
        policy=make_policy(transport),
    )
    for index in range(3):
        assert validator({str(index): 'CNY'}) == {str(index): 'CNY'}
        with pytest.raises(Exception):
            validator({str(index): 'USD'})
    # The three entries share one generated validation function/resource.
    assert len([s for s in validator.sources if s.identity == IDENTITY]) == 1


def test_second_fetch_same_document_reuses_resource_and_keeps_route():
    transport = LocalTransport(routes(LIVE))
    validator = compile(contract(CURRENT, ARCHIVE), policy=make_policy(transport))

    sources = validator.sources
    mains = [source for source in sources if source.identity == IDENTITY]
    assert len(mains) == 1
    main = mains[0]
    assert main.entry_points == [CURRENT, LIVE, IDENTITY, ARCHIVE]
    chains = [trace.redirect_chain for trace in main.fetches]
    assert (CURRENT, LIVE) in chains
    assert (ARCHIVE, LIVE) in chains
    assert validator({'0': {'currency': 'CNY'}}) == {'0': {'currency': 'CNY'}}


def test_identity_conflict_ends_compilation_and_isolates_the_attempt():
    transport = LocalTransport(routes(ARCHIVE_FINAL))
    resolver = RefResolver.from_schema(
        contract(CURRENT, ARCHIVE), policy=make_policy(transport), store={},
    )
    generator = CodeGeneratorDraft07(
        contract(CURRENT, ARCHIVE), resolver=resolver,
    )

    with pytest.raises(ResourceIdentityConflictException) as exc_info:
        exec(generator.func_code, generator.global_state)

    conflict = exc_info.value
    assert conflict.conflicting_identity == IDENTITY
    assert conflict.requested_uri == ARCHIVE
    assert conflict.final_uri == ARCHIVE_FINAL
    assert conflict.redirect_chain == (ARCHIVE, ARCHIVE_FINAL)

    existing = conflict.existing
    assert existing.entry_points == [CURRENT, LIVE, IDENTITY]
    assert existing.fetches[0].redirect_chain == (CURRENT, LIVE)

    accepted = resolver.sources()
    accepted_entries = {entry for source in accepted for entry in source.entry_points}
    assert ARCHIVE not in accepted_entries
    assert ARCHIVE_FINAL not in accepted_entries
    accepted_subresources = {sub for source in accepted for sub in source.subresources}
    assert ARCHIVE_PART not in accepted_subresources
    assert ARCHIVE_PART not in transport.requested

    with pytest.raises(ResourceIdentityConflictException):
        compile(contract(CURRENT, ARCHIVE), policy=make_policy(LocalTransport(routes(ARCHIVE_FINAL))))


def test_redirect_target_refused_before_it_is_requested():
    transport = LocalTransport(routes(EVIL))
    policy = make_policy(transport)

    with pytest.raises(ReferenceDeniedException) as exc_info:
        compile(contract(CURRENT, ARCHIVE), policy=policy)

    denied = exc_info.value
    assert denied.uri == ARCHIVE
    assert denied.target == EVIL
    assert EVIL not in transport.requested

    # The very same policy instance still compiles a /current-only contract.
    validator = compile(contract(CURRENT), policy=policy)
    assert validator({'0': {'currency': 'CNY'}}) == {'0': {'currency': 'CNY'}}
    with pytest.raises(Exception):
        validator({'0': {'currency': 'USD'}})


def test_initial_request_outside_allowlist_is_denied_without_contacting():
    transport = LocalTransport(routes(LIVE))
    with pytest.raises(ReferenceDeniedException) as exc_info:
        compile(contract(EVIL), policy=make_policy(transport))
    assert exc_info.value.target is None
    assert EVIL not in transport.requested


def test_transport_failure_is_distinct_from_denial():
    def failing_transport(uri):
        raise ConnectionError('network down')

    policy = make_policy(failing_transport)
    with pytest.raises(ReferenceTransportException) as exc_info:
        compile(contract(CURRENT), policy=policy)
    assert exc_info.value.uri == CURRENT
    assert 'network down' in exc_info.value.reason


def test_oversized_response_is_reported_as_transport_failure():
    transport = LocalTransport({
        CURRENT: LocalTransport.redirect(CURRENT, '/release/live/main.json'),
        LIVE: LocalTransport.document(LIVE, live_main()),
    })
    policy = make_policy(transport, max_response_bytes=8)
    with pytest.raises(ReferenceTransportException) as exc_info:
        compile(contract(CURRENT), policy=policy)
    assert exc_info.value.final_uri == LIVE
    assert 'exceeds the limit' in exc_info.value.reason


def test_declared_identity_outside_allowlist_is_denied():
    transport = LocalTransport({
        CURRENT: LocalTransport.document(CURRENT, live_main()),
    })
    policy = make_policy(transport, allowed_prefixes=(CURRENT,))
    with pytest.raises(ReferenceDeniedException) as exc_info:
        compile(contract(CURRENT), policy=policy)
    assert exc_info.value.reason == 'identity'
    assert exc_info.value.uri == IDENTITY


def test_legacy_handlers_without_policy_keep_working():
    repo = {
        'sch://main': {
            'type': 'object',
            'properties': {'value': {'$ref': 'sch://part'}},
        },
        'sch://part': {'type': 'string'},
    }
    validator = compile({'$ref': 'sch://main'}, handlers={'sch': repo.__getitem__})
    assert validator({'value': 'ok'}) == {'value': 'ok'}

    resolver = RefResolver.from_schema({'$ref': 'sch://main'}, handlers={'sch': repo.__getitem__})
    assert isinstance(resolver.policy, DefaultReferencePolicy)


def test_pure_local_fragments_remain_supported():
    validator = compile({
        'type': 'object',
        'definitions': {'name': {'type': 'string', 'minLength': 1}},
        'properties': {'name': {'$ref': '#/definitions/name'}},
        'required': ['name'],
    })
    assert validator({'name': 'x'}) == {'name': 'x'}
    with pytest.raises(Exception):
        validator({'name': ''})
