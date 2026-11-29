import pytest

import tomlkit

from tomlkit import ReleaseOrder
from tomlkit import apply_release
from tomlkit.release import DuplicateSourceError
from tomlkit.release import InsufficientQuotaError
from tomlkit.release import SourceAlreadyPinnedError
from tomlkit.release import UnknownSourceError
from tomlkit.release import UnresolvablePoolError


BASE = """\
[legacy]
"l.1" = { endpoint = 'old' } # 旧池
l2 = { endpoint = 'old' }

[current]
r1 = { endpoint = 'old' }
r2 = { endpoint = 'old' }
r3 = { endpoint = 'pilot' }

[[catalog.sources]]
name = 'archive'
old_pool = 'l.1'
new_pool = 'r1'

[catalog.sources.transport]
timeout = 5

[audit]
level = 'info'

[[catalog.sources]]
name = 'south'
old_pool = 'l.1'
new_pool = 'r2'

[catalog.sources.transport]
timeout = 9

[[catalog.sources]]
name = 'west'
old_pool = 'l2'
new_pool = 'r1'

[[catalog.sources]]
name = 'manual'
old_pool = 'l2'
new_pool = 'r3'
endpoint = 'manual' # 保留
"""

PARTNER = """\

[[catalog.sources]]
name = 'partner'
old_pool = 'l2'
new_pool = 'r3'
"""

ORDER = {
    "endpoints": {"south": "next", "west": "next"},
    "pools": ["l.1", "l2", "r1", "r2"],
    "max_new_endpoints": 1,
}


def read_with(document, name, generation):
    """Read a source address the way one collector generation does."""
    for source in document["catalog"]["sources"]:
        if source["name"] != name:
            continue
        if "endpoint" in source:
            return str(source["endpoint"])
        pools = document["legacy" if generation == "old" else "current"]
        pool = source["old_pool" if generation == "old" else "new_pool"]
        return str(pools[pool]["endpoint"])
    raise AssertionError(f"no source named {name}")


def read_all(document):
    return {
        source["name"]: (
            read_with(document, source["name"], "old"),
            read_with(document, source["name"], "new"),
        )
        for source in document["catalog"]["sources"]
    }


def test_release_switches_named_sources_in_both_generations():
    document = tomlkit.parse(BASE)

    result = apply_release(document, ORDER)

    assert result.added_endpoints == {"archive": "old"}
    assert result.changed_pools == {
        ("legacy", "l.1"): ("old", "next"),
        ("legacy", "l2"): ("old", "next"),
        ("current", "r1"): ("old", "next"),
        ("current", "r2"): ("old", "next"),
    }
    assert read_all(document) == {
        "archive": ("old", "old"),
        "south": ("next", "next"),
        "west": ("next", "next"),
        "manual": ("manual", "manual"),
    }


def test_release_preserves_layout_comments_and_ordering():
    document = tomlkit.parse(BASE)
    apply_release(document, ORDER)

    assert (
        tomlkit.dumps(document)
        == """\
[legacy]
"l.1" = { endpoint = 'next' } # 旧池
l2 = { endpoint = 'next' }

[current]
r1 = { endpoint = 'next' }
r2 = { endpoint = 'next' }
r3 = { endpoint = 'pilot' }

[[catalog.sources]]
name = 'archive'
old_pool = 'l.1'
new_pool = 'r1'
endpoint = "old"

[catalog.sources.transport]
timeout = 5

[audit]
level = 'info'

[[catalog.sources]]
name = 'south'
old_pool = 'l.1'
new_pool = 'r2'

[catalog.sources.transport]
timeout = 9

[[catalog.sources]]
name = 'west'
old_pool = 'l2'
new_pool = 'r1'

[[catalog.sources]]
name = 'manual'
old_pool = 'l2'
new_pool = 'r3'
endpoint = 'manual' # 保留
"""
    )


def test_release_output_does_not_depend_on_order_entry_order():
    first = tomlkit.parse(BASE)
    apply_release(first, ORDER)

    second = tomlkit.parse(BASE)
    apply_release(
        second,
        ReleaseOrder(
            endpoints=[("west", "next"), ("south", "next")],
            pools=["r2", "r1", "l2", "l.1"],
            max_new_endpoints=1,
        ),
    )

    assert tomlkit.dumps(second) == tomlkit.dumps(first)


def test_release_reports_quota_shortfall_and_keeps_document():
    document = tomlkit.parse(BASE + PARTNER)

    with pytest.raises(InsufficientQuotaError) as error:
        apply_release(document, ORDER)

    assert error.value.required == 2
    assert error.value.allowed == 1
    assert tomlkit.dumps(document) == BASE + PARTNER


def test_release_with_higher_quota_prefers_untouched_pools():
    document = tomlkit.parse(BASE + PARTNER)

    result = apply_release(document, {**ORDER, "max_new_endpoints": 2})

    assert result.added_endpoints == {"south": "next", "west": "next"}
    assert result.changed_pools == {}
    assert read_all(document) == {
        "archive": ("old", "old"),
        "south": ("next", "next"),
        "west": ("next", "next"),
        "manual": ("manual", "manual"),
        "partner": ("old", "pilot"),
    }


def test_release_rejects_unknown_target():
    document = tomlkit.parse(BASE)

    with pytest.raises(UnknownSourceError) as error:
        apply_release(document, {"endpoints": {"ghost": "next"}})

    assert error.value.names == ("ghost",)
    assert tomlkit.dumps(document) == BASE


def test_release_rejects_target_with_manual_endpoint():
    document = tomlkit.parse(BASE)

    with pytest.raises(SourceAlreadyPinnedError) as error:
        apply_release(document, {"endpoints": {"manual": "next"}})

    assert error.value.names == ("manual",)
    assert tomlkit.dumps(document) == BASE


def test_release_rejects_duplicate_source_names_in_document():
    document = tomlkit.parse(
        BASE
        + """
[[catalog.sources]]
name = 'west'
old_pool = 'l2'
new_pool = 'r1'
"""
    )

    with pytest.raises(DuplicateSourceError) as error:
        apply_release(document, ORDER)

    assert error.value.names == ("west",)


def test_release_rejects_duplicate_source_names_in_order():
    document = tomlkit.parse(BASE)

    with pytest.raises(DuplicateSourceError) as error:
        apply_release(
            document,
            ReleaseOrder(endpoints=[("south", "a"), ("south", "b")]),
        )

    assert error.value.names == ("south",)
    assert tomlkit.dumps(document) == BASE


def test_release_rejects_unresolvable_pool_reference():
    broken = BASE.replace(
        "name = 'west'\nold_pool = 'l2'", "name = 'west'\nold_pool = 'missing'"
    )
    document = tomlkit.parse(broken)

    with pytest.raises(UnresolvablePoolError) as error:
        apply_release(document, ORDER)

    assert error.value.references == (("west", "old_pool", "missing"),)
    assert tomlkit.dumps(document) == broken


def test_release_rejects_source_without_pool_reference():
    broken = BASE.replace("name = 'west'\nold_pool = 'l2'\n", "name = 'west'\n")
    document = tomlkit.parse(broken)

    with pytest.raises(UnresolvablePoolError) as error:
        apply_release(document, ORDER)

    assert error.value.references == (("west", "old_pool", None),)
    assert tomlkit.dumps(document) == broken


def test_release_resolves_pool_names_with_dots_as_single_keys():
    document = tomlkit.parse(BASE)
    apply_release(document, ORDER)

    legacy = document["legacy"]
    assert "l.1" in legacy
    assert str(legacy["l.1"]["endpoint"]) == "next"
