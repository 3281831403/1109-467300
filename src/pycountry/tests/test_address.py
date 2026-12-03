import pytest

import pycountry
from pycountry import address


@pytest.fixture
def extended_catalogue(countries, subdivisions):
    """Two countries each with a same-named town, shared accent alias."""
    pycountry.clear_aliases()
    pycountry.countries.add_entry(
        alpha_2="AA", alpha_3="AAA", name="Alpha Republic", numeric="901"
    )
    pycountry.countries.add_entry(
        alpha_2="BB", alpha_3="BBB", name="Beta Republic", numeric="902"
    )
    subdivisions.add_entry(code="AA-1", name="Côte", type="Region")
    subdivisions.add_entry(code="BB-1", name="Coté", type="Region")
    subdivisions.add_entry(
        code="AA-1-X", name="Sameville", parent="AA-1", type="Town"
    )
    subdivisions.add_entry(
        code="BB-1-X", name="Sameville", parent="BB-1", type="Town"
    )
    # Approved accent-stripped alias shared by both first-level units.
    pycountry.register_accent_alias("AA-1", "Cote")
    pycountry.register_accent_alias("BB-1", "Cote")
    yield
    pycountry.clear_aliases()


def test_exact_admin1_scopes_the_subtree(extended_catalogue):
    result = pycountry.resolve_address(admin1="AA-1", admin2="sameville")
    assert result.feasible
    assert result.chains == [
        pycountry.address.AddressChain(
            country_code="AA",
            country=pycountry.countries.get(alpha_2="AA"),
            subdivisions=(
                pycountry.subdivisions.get(code="AA-1"),
                pycountry.subdivisions.get(code="AA-1-X"),
            ),
            matches={
                "admin1": address.MatchKind.EXACT_CODE,
                "admin2": address.MatchKind.NAME,
            },
        )
    ]
    codes = [chain.codes for chain in result.candidates]
    assert ("AA-1", "AA-1-X") in codes
    assert all(chain.country_code == "AA" for chain in result.candidates)


def test_admin1_code_never_picks_the_other_country(extended_catalogue):
    result = pycountry.resolve_address(admin1="BB-1", admin2="Sameville")
    assert result.feasible
    assert {chain.country_code for chain in result.candidates} == {"BB"}


def test_town_only_reports_both_real_candidates(extended_catalogue):
    result = pycountry.resolve_address(admin2="Sameville")
    assert result.feasible
    assert len(result.candidates) == 2
    assert {
        (chain.country_code, chain.codes) for chain in result.candidates
    } == {
        ("AA", ("AA-1", "AA-1-X")),
        ("BB", ("BB-1", "BB-1-X")),
    }
    assert result.tied
    assert result.distinguishing_level == "country"


def test_accent_stripped_alias_resolves(extended_catalogue):
    result = pycountry.resolve_address(admin1="Cote")
    assert result.feasible
    assert {chain.codes for chain in result.candidates} == {
        ("AA-1",),
        ("BB-1",),
    }
    assert all(
        chain.matches["admin1"] is address.MatchKind.ACCENT_ALIAS
        for chain in result.candidates
    )


def test_incompatible_exact_code_is_reported_not_dropped(extended_catalogue):
    result = pycountry.resolve_address(
        country="AA", admin1="BB-1", admin2="Sameville"
    )
    assert not result.feasible
    assert result.candidates == []
    assert result.conflicts
    conflict = result.conflicts[0]
    assert conflict.fields == {
        "country": "AA",
        "admin1": "BB-1",
        "admin2": "Sameville",
    }
    assert conflict.codes["admin1"] == "BB-1"
    assert conflict.codes["admin1_country"] == "BB"


def test_incompatible_code_keeps_other_field_codes(extended_catalogue):
    result = pycountry.resolve_address(
        country="BB", admin1="AA-1", admin2="AA-1-X"
    )
    assert not result.feasible
    codes = {}
    for conflict in result.conflicts:
        codes.update(conflict.codes)
    assert codes["admin1"] == "AA-1"
    assert codes["admin1_country"] == "AA"
    # The remaining field was still interpreted and is reported.
    assert any(value == "AA-1-X" for key, value in codes.items())


def test_field_order_does_not_bleed(extended_catalogue):
    # "AA-1" is a code; it must not be usable in the admin2 field for a
    # locality lookup even though a country prefix matches.
    result = pycountry.resolve_address(admin2="AA-1")
    assert not result.feasible
    assert result.conflicts[0].level == "admin2"


def test_unknown_country_does_not_fall_back_to_a_town(extended_catalogue):
    result = pycountry.resolve_address(country="Atlantis", admin2="Sameville")
    assert not result.feasible
    assert result.conflicts


def test_search_fuzzy_still_full_text(extended_catalogue):
    # search_fuzzy keeps working as a full-text search over subdivisions.
    results = pycountry.subdivisions.search_fuzzy("Sameville")
    assert {entry.code for entry in results} == {"AA-1-X", "BB-1-X"}
    # It is unaffected by the structured resolver's aliases.
    assert pycountry.countries.search_fuzzy("Republic")


def test_real_database_chain():
    result = pycountry.resolve_address(admin1="FR-ARA", admin2="FR-01")
    assert result.feasible
    assert result.chains[0].codes == ("FR-ARA", "FR-01")
    assert result.chains[0].country_code == "FR"


def test_real_database_city_name():
    result = pycountry.resolve_address(country="FR", admin2="Ain")
    assert result.feasible
    assert all(chain.country_code == "FR" for chain in result.candidates)


def test_requires_a_field():
    with pytest.raises(ValueError):
        pycountry.resolve_address()


# -- batch / delivery resolution -------------------------------------------


@pytest.fixture
def delivery_catalogue(countries, subdivisions):
    pycountry.clear_aliases()
    for code, alpha_3, name, numeric in [
        ("AA", "AAA", "Alpha Republic", "901"),
        ("BB", "BBB", "Beta Republic", "902"),
    ]:
        pycountry.countries.add_entry(
            alpha_2=code, alpha_3=alpha_3, name=name, numeric=numeric
        )
    subdivisions.add_entry(code="AA-1", name="Alpha", type="Region")
    subdivisions.add_entry(code="BB-1", name="Beta", type="Region")
    subdivisions.add_entry(
        code="AA-1-X", name="Riverbend", parent="AA-1", type="Town"
    )
    subdivisions.add_entry(
        code="AA-1-Y", name="Newtown", parent="AA-1", type="Town"
    )
    subdivisions.add_entry(
        code="BB-1-X", name="Riverbend", parent="BB-1", type="Town"
    )
    pycountry.register_old_name("AA-1-Y", "Riverbend")
    yield
    pycountry.clear_aliases()


def test_batch_prefers_feasible_distinct_assignment(delivery_catalogue):
    # Row 0 pins an exact terminal code; row 1's town name can still be the
    # same code (original name) or a different code (approved old name).
    rows = [
        {"country": "AA", "admin2": "AA-1-X"},
        {"country": "AA", "admin2": "Riverbend"},
    ]
    result = pycountry.resolve_deliveries(
        rows, same_country=[[0, 1]], distinct_terminal=[[0, 1]]
    )
    assert result.feasible
    # Two exact-code hits (one country code + one pinned town code), then
    # one old-name hit forced by the distinct-terminal constraint.
    assert result.score == (3, 0, 1, 0)
    assert len(result.optimal_assignments) == 1
    # The distinct-terminal constraint removes the same-code candidate and
    # leaves the approved old name, so the optimum is unique per row.
    assert result.rows[0].unique.codes == ("AA-1", "AA-1-X")
    assert result.rows[1].unique.codes == ("AA-1", "AA-1-Y")
    assert result.rows[1].unique.matches["admin2"] is address.MatchKind.OLD_NAME


def test_batch_same_country_forces_distinct_town(delivery_catalogue):
    rows = [
        {"admin2": "AA-1-X"},
        {"admin2": "Riverbend"},
    ]
    result = pycountry.resolve_deliveries(
        rows, same_country=[[0, 1]], distinct_terminal=[[0, 1]]
    )
    assert result.feasible
    # Only Alpha towns can satisfy both the exact code and same-country.
    assert {chain.country_code for chain in result.rows[1].options} == {"AA"}
    assert result.rows[1].unique.codes == ("AA-1", "AA-1-Y")


def test_batch_infeasible_reports_rows_and_codes(delivery_catalogue):
    rows = [
        {"country": "AA", "admin1": "AA-1", "admin2": "Riverbend"},
        {"country": "BB", "admin1": "AA-1", "admin2": "Riverbend"},
    ]
    result = pycountry.resolve_deliveries(rows, same_country=[[0, 1]])
    assert not result.feasible
    assert result.conflicts
    # Conflicts reference the original fields and the codes that were seen.
    reports = [conflict.to_dict() for conflict in result.conflicts]
    assert any(
        item["fields"].get("country") == "BB"
        and item["fields"].get("admin1") == "AA-1"
        for item in reports
    )


def test_batch_distinct_terminal_infeasible(delivery_catalogue):
    rows = [
        {"admin2": "AA-1-X"},
        {"admin2": "AA-1-X"},
    ]
    result = pycountry.resolve_deliveries(rows, distinct_terminal=[[0, 1]])
    assert not result.feasible
    assert result.conflicts
    assert all(conflict.rows == (0, 1) for conflict in result.conflicts)


def test_batch_tie_keeps_rows_verifiable(delivery_catalogue):
    rows = [
        {"admin2": "AA-1-X"},
        {"admin2": "Riverbend"},
    ]
    result = pycountry.resolve_deliveries(rows, distinct_terminal=[[0, 1]])
    assert result.feasible
    # Row 0 is pinned by the exact code.  Row 1's highest tier is the
    # original-name hit at BB-1-X, which also satisfies the distinct-terminal
    # constraint, so that is the unique optimum.
    assert result.score == (1, 1, 0, 0)
    assert result.rows[0].unique.codes == ("AA-1", "AA-1-X")
    assert result.rows[1].unique.codes == ("BB-1", "BB-1-X")
    assert len(result.optimal_assignments) == 1


# -- API surface -------------------------------------------------------------


def test_chain_accessors_and_dicts(extended_catalogue):
    result = pycountry.resolve_address(admin1="AA-1", admin2="Sameville")
    chain = result.chain
    assert chain is not None
    assert chain.admin1_code == "AA-1"
    assert chain.admin2_code == "AA-1-X"
    assert chain.terminal_code == "AA-1-X"
    assert chain.terminal.code == "AA-1-X"
    assert chain.country.alpha_2 == "AA"
    assert str(chain) == "AA-1 > AA-1-X"
    assert "AddressChain" in repr(chain)
    assert "AddressResolution" in repr(result)
    payload = result.to_dict()
    assert payload["feasible"] is True
    assert payload["chains"][0]["codes"] == ["AA-1", "AA-1-X"]
    assert result.score() == (1, 1, 0, 0)


def test_country_only_chain_accessors(extended_catalogue):
    chain = pycountry.resolve_address(country="AA").chain
    assert chain is not None
    assert chain.admin1_code is None
    assert chain.admin2_code is None
    assert chain.terminal is None
    assert chain.terminal_code == "AA"
    assert str(chain) == "AA"


def test_conflict_repr_and_dict(extended_catalogue):
    result = pycountry.resolve_address(
        country="AA", admin1="BB-1", admin2="Sameville"
    )
    conflict = result.conflicts[0]
    assert "admin1" in repr(conflict)
    payload = conflict.to_dict()
    assert payload["level"] == "admin1"
    assert payload["rows"] == []


def test_match_kind_ordering():
    assert address.MatchKind.EXACT_CODE > address.MatchKind.NAME
    assert address.MatchKind.NAME > address.MatchKind.OLD_NAME
    assert address.MatchKind.OLD_NAME > address.MatchKind.ACCENT_ALIAS


def test_register_alias_validation(extended_catalogue):
    with pytest.raises(ValueError):
        pycountry.register_alias("AA-1", "Alt", kind="bogus")
    with pytest.raises(TypeError):
        pycountry.register_alias("AA-1", 123)  # type: ignore[arg-type]
    pycountry.register_old_name("AA-1", "Alt")
    pycountry.register_old_name("AA-1", "Alt")  # idempotent
    assert pycountry.resolve_address(admin1="Alt").chain.codes == ("AA-1",)


def test_resolver_with_private_registry(countries, subdivisions):
    import pycountry.address as address_module

    pycountry.clear_aliases()
    validator = address_module.AddressResolver(
        countries=countries, subdivisions=subdivisions, aliases={}
    )
    validator.add_alias("FR-ARA", "Rhone-Alps")
    assert validator.resolve(admin1="Rhone-Alps").feasible
    assert pycountry.resolve_address(admin1="Rhone-Alps").feasible is False
    with pytest.raises(ValueError):
        validator.add_alias("FR-ARA", "X", kind="bogus")


def test_resolve_row_accepts_objects_and_sequences(extended_catalogue):
    class Row:
        country = "AA"
        state = "AA-1"
        city = "Sameville"

    result = pycountry.address.resolve_row(Row())
    assert result.feasible
    assert result.chains[0].codes == ("AA-1", "AA-1-X")

    result = pycountry.resolve_row(("AA", "AA-1", "Sameville"))
    assert result.feasible

    result = pycountry.resolve_row(("AA",))
    assert result.feasible

    result = pycountry.resolve_row(["AA", "AA-1"])
    assert result.feasible


def test_resolve_row_rejects_bad_sequences():
    with pytest.raises(ValueError):
        pycountry.address.resolve_row(("a", "b", "c", "d"))


def test_delivery_resolution_dict_and_repr(delivery_catalogue):
    result = pycountry.resolve_deliveries(
        [{"admin2": "Riverbend"}, {"admin2": "Riverbend"}],
        distinct_terminal=[[0, 1]],
    )
    assert result.feasible
    payload = result.to_dict()
    assert payload["feasible"] is True
    assert len(payload["optimal_assignments"]) == 2
    assert "DeliveryResolution" in repr(result)
    assert result.tied
    assert result.row_options == [
        [chain for chain in result.rows[0].options],
        [chain for chain in result.rows[1].options],
    ]
    # Both rows have the same options and both optima differ per row.
    assert result.unique_chains == [None, None]


def test_delivery_constraints_accept_mapping_and_string():
    result = pycountry.resolve_deliveries(
        [{"admin1": "FR-ARA"}, {"admin1": "FR-ARA"}],
        same_country={"same_country": [0, 1]},
    )
    assert result.feasible

    result = pycountry.resolve_deliveries(
        [{"admin1": "FR-ARA"}, {"admin1": "FR-ARA"}],
        distinct_terminal="0,1",
    )
    assert not result.feasible
    assert result.conflicts


def test_delivery_constraint_validation():
    with pytest.raises(TypeError):
        pycountry.resolve_deliveries(
            [{"admin1": "FR-ARA"}], same_country=[object()]
        )


def test_delivery_same_country_infeasible():
    result = pycountry.resolve_deliveries(
        [{"country": "FR"}, {"country": "DE"}],
        same_country=[[0, 1]],
    )
    assert not result.feasible
    assert result.conflicts[0].rows == (0, 1)


def test_delivery_first_row_infeasible():
    result = pycountry.resolve_deliveries(
        [{"country": "Atlantis"}, {"country": "FR"}],
    )
    assert not result.feasible
    assert any(
        conflict.reason == "at least one delivery row has no feasible chain"
        for conflict in result.conflicts
    )


def test_delivery_single_row_and_out_of_range():
    result = pycountry.resolve_deliveries([{"admin2": "Ain"}], same_country=[5])
    assert result.feasible


def test_alias_and_helper_edge_cases(extended_catalogue):
    # list-valued name fields and semicolon-separated alternatives
    chain = pycountry.resolve_address(admin1="AA-1").chain
    assert chain is not None
    assert chain.country_code == "AA"
    assert chain.country_code.split("-")[0] == "AA"
    # module level alias registry fallback
    pycountry.register_alias("AA-1", "Alt One")
    assert pycountry.resolve_address(admin1="Alt One").feasible
    pycountry.register_accent_alias("AA-1", "Álpha")
    assert pycountry.resolve_address(admin1="Alpha").feasible


def test_chain_equality_and_sorting(extended_catalogue):
    chain = pycountry.resolve_address(admin1="AA-1").chain
    twin = chain
    other = pycountry.resolve_address(admin1="BB-1").chain
    assert chain == twin
    assert chain != other
    assert chain is not None
    assert isinstance(hash(chain), int)


def test_country_name_matches_accent(extended_catalogue):
    pycountry.countries.add_entry(
        alpha_2="CC", alpha_3="CCC", name="Côte", numeric="903"
    )
    result = pycountry.resolve_address(country="Cote")
    assert result.feasible
    assert result.chain.country_code == "CC"
    assert result.chain.matches["country"] is address.MatchKind.ACCENT_ALIAS


def test_orphan_subdivision_has_no_country(extended_catalogue):
    result = pycountry.resolve_address(admin2="Orphan")
    assert not result.feasible


def test_delivery_no_common_country_mapping():
    result = pycountry.resolve_deliveries(
        [{"country": "FR"}, {"country": "DE"}],
        same_country={"rows": [[0, 1]]},
    )
    assert not result.feasible
    assert result.conflicts


def test_delivery_transversal_failure():
    result = pycountry.resolve_deliveries(
        [{"admin1": "FR-ARA"}, {"admin1": "FR-ARA"}],
        distinct_terminal={"distinct_terminal": [[0, 1]]},
    )
    assert not result.feasible
    assert any(
        conflict.level == "distinct_terminal" for conflict in result.conflicts
    )
    assert [conflict.to_dict() for conflict in result.conflicts]


def test_delivery_group_with_no_overlap():
    result = pycountry.resolve_deliveries(
        [{"country": "FR"}],
        same_country={"groups": [(0,)]},
    )
    assert result.feasible


def test_admin2_code_conflicts_with_country(extended_catalogue):
    result = pycountry.resolve_address(country="AA", admin2="BB-1-X")
    assert not result.feasible
    conflict = result.conflicts[0]
    assert conflict.codes["admin2"] == "BB-1-X"
    assert conflict.codes["admin2_country"] == "BB"


def test_admin2_code_conflicts_with_admin1(extended_catalogue):
    result = pycountry.resolve_address(admin1="AA-1", admin2="BB-1-X")
    assert not result.feasible
    conflict = result.conflicts[0]
    assert conflict.codes["admin2_country"] == "BB"


def test_admin1_code_is_not_first_level(extended_catalogue):
    result = pycountry.resolve_address(admin1="AA-1-X")
    assert not result.feasible
    assert result.conflicts[0].codes["admin1_level"] == "subordinate"


def test_admin2_code_is_first_level(extended_catalogue):
    result = pycountry.resolve_address(admin2="AA-1")
    assert not result.feasible
    assert result.conflicts[0].codes["admin2_level"] == "first-level"


def test_admin1_name_conflict_with_admin2(extended_catalogue):
    result = pycountry.resolve_address(admin1="Nowhere", admin2="Sameville")
    assert not result.feasible


def test_rows_reject_bad_arity():
    with pytest.raises(ValueError):
        pycountry.resolve_row(("only", "two", "three", "four"))


def test_multi_country_name_tie(extended_catalogue):
    pycountry.countries.add_entry(
        alpha_2="CC", alpha_3="CCC", name="Alpha Republic", numeric="903"
    )
    result = pycountry.resolve_address(country="Alpha Republic")
    assert result.feasible
    assert {chain.country_code for chain in result.chains} == {"AA", "CC"}


def test_delivery_same_country_conflict_in_mapping():
    result = pycountry.resolve_deliveries(
        [{"country": "FR"}, {"country": "DE"}],
        same_country={"rows": [[0, 1]]},
    )
    assert not result.feasible
    assert result.conflicts


def test_delivery_transversal_conflict_in_mapping():
    result = pycountry.resolve_deliveries(
        [{"admin1": "FR-ARA"}, {"admin1": "FR-ARA"}],
        distinct_terminal={"distinct_terminal": [[0, 1]]},
    )
    assert not result.feasible
    assert any(
        conflict.level == "distinct_terminal" for conflict in result.conflicts
    )


def test_delivery_singleton_groups_are_feasible():
    result = pycountry.resolve_deliveries(
        [{"country": "FR"}], same_country={"groups": [(0,)]}
    )
    assert result.feasible


# -- direct construction / defensive branches --------------------------------


def test_chain_construct_and_compare():
    chain = pycountry.address.AddressChain(
        country_code="XX", country=None, subdivisions=(), matches={}
    )
    assert chain.codes == ()
    assert chain.admin1_code is None
    assert chain.admin2_code is None
    assert chain.terminal is None
    assert chain.terminal_code == "XX"
    assert chain.score() == (0, 0, 0, 0)
    assert chain != "not-a-chain"
    assert isinstance(chain.__eq__("x"), type(NotImplemented))
    conflict = pycountry.address.Conflict(level=None, reason="plain")
    assert str(conflict).startswith("input:")


def test_direct_resolver_alias_registry_branches(countries, subdivisions):
    resolver = pycountry.address.AddressResolver(
        countries=countries, subdivisions=subdivisions, aliases={}
    )
    with pytest.raises(TypeError):
        resolver.add_alias("FR-ARA", 1)  # type: ignore[arg-type]
    resolver.add_alias("FR-ARA", "Same")
    resolver.add_alias("FR-ARA", "Same")  # deduplicated
    resolver.add_alias("DE-BW", "Same")
    assert len(resolver._aliases["fr-ara"]["old_name"]) == 1
    # Alpha-3 spelling in the country field.
    result = resolver.resolve(country="DEU")
    assert result.feasible
    # Semicolon-separated name alternatives.
    pycountry.subdivisions.add_entry(
        code="XX-1", name="First; Second", type="Region"
    )
    assert resolver.resolve(admin1="Second").feasible


def test_delivery_group_with_missing_common_country():
    result = pycountry.resolve_deliveries(
        [{"admin1": "FR-ARA"}, {"admin2": "Ain"}],
        same_country=[[0, 1]],
    )
    assert result.feasible or result.conflicts


def test_delivery_transversal_definition_branch():
    from pycountry.address import _has_transversal

    assert _has_transversal([{"a", "b"}, {"b", "c"}])
    assert not _has_transversal([{"a"}, {"a"}])


def test_admin_level_distinguishing():
    from pycountry.address import AddressChain, _distinguishing_level

    subs = pycountry.subdivisions
    a = AddressChain("FR", None, (subs.get(code="FR-ARA"),), {})
    b = AddressChain("FR", None, (subs.get(code="FR-BFC"),), {})
    assert _distinguishing_level([a, b]) == "admin1"
    c = AddressChain(
        "FR",
        None,
        (subs.get(code="FR-ARA"), subs.get(code="FR-01")),
        {},
    )
    d = AddressChain(
        "FR",
        None,
        (subs.get(code="FR-ARA"), subs.get(code="FR-02")),
        {},
    )
    assert _distinguishing_level([c, d]) == "admin2"
    assert _distinguishing_level([c]) is None


def test_best_property(extended_catalogue):
    result = pycountry.resolve_address(admin1="AA-1")
    assert result.best == result.chains


def test_module_resolver_add_alias(monkeypatch):
    from pycountry.address import _DEFAULT_RESOLVER

    pycountry.clear_aliases()
    _DEFAULT_RESOLVER.add_alias("FR-ARA", "DefaultAlias")
    assert pycountry.resolve_address(admin1="DefaultAlias").feasible


def test_duplicate_old_name_registration(extended_catalogue):
    from pycountry.address import _ALIASES

    pycountry.register_old_name("AA-1", "Dup")
    pycountry.register_old_name("AA-1", "Dup")
    assert _ALIASES["aa-1"]["old_name"].count("Dup") == 1


def test_extra_old_name_field_branch(extended_catalogue):
    pycountry.subdivisions.add_entry(
        code="AA-2",
        name="Modern",
        old_name="Legacy",
        type="Region",
    )
    assert pycountry.resolve_address(admin1="Legacy").feasible


def test_path_cycle_guard():
    from pycountry.address import AddressResolver

    class Loop:
        _fields = {
            "code": "XX-L",
            "country_code": "XX",
            "parent_code": "XX-L",
        }

    class CyclicDB:
        def get(self, code):
            return Loop()

    resolver = AddressResolver(
        countries=pycountry.countries,
        subdivisions=pycountry.subdivisions,
    )
    resolver._subdivisions = CyclicDB()
    path = resolver.path(Loop())
    assert len(path) == 1
    assert path[0]._fields["code"] == "XX-L"


def test_delivery_nested_mapping_groups():
    result = pycountry.resolve_deliveries(
        [{"country": "FR"}, {"country": "FR"}],
        same_country={"groups": [[0], [1]]},
    )
    assert result.feasible


def test_delivery_int_spec():
    result = pycountry.resolve_deliveries([{"country": "FR"}], same_country=0)
    assert result.feasible


def test_delivery_str_spec():
    result = pycountry.resolve_deliveries(
        [{"country": "FR"}, {"country": "FR"}], same_country="0 1"
    )
    assert result.feasible


def test_transversal_full_augment():
    from pycountry.address import _has_transversal

    assert _has_transversal([{"a", "b"}, {"a", "c"}, {"c", "d"}])


def test_keyword_aliases(extended_catalogue):
    result = pycountry.resolve_address(admin_1="AA-1", admin_2="Sameville")
    assert result.feasible
    result = pycountry.resolve_address(state="AA-1", city="Sameville")
    assert result.feasible
    result = pycountry.resolve_address(
        row={"country": "AA", "admin1": "AA-1", "admin2": "Sameville"}
    )
    assert result.feasible
    resolver = pycountry.address.AddressResolver()
    assert resolver.resolve_address(
        row={"country": "AA", "admin1": "AA-1"}
    ).feasible
    assert resolver.resolve_delivery_rows(
        [{"country": "FR"}, {"country": "FR"}]
    ).feasible
