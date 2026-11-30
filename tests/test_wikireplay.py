"""Tests for the wikireplay expansion engine and the archived scenario."""

from __future__ import annotations

from pathlib import Path

import pytest

from wikireplay import Expander, TemplateSource, WikiStore

ARCHIVE = Path(__file__).resolve().parent.parent / "wiki_archive"


class StubStore:
    def __init__(self, templates=None, pages=None, renames=None):
        self.templates = templates or {}
        self.pages = pages or {}
        self.renames = renames or {}
        self.publications = []

    def resolve(self, name):
        name = str(name).strip()
        seen = set()
        while name in self.renames and name not in seen:
            seen.add(name)
            name = self.renames[name]
        return name

    def has_template(self, title):
        return any(key[0] == title for key in self.templates)

    def has_page(self, title):
        return title in self.pages

    def versions(self, title):
        found = [v for t, v in self.templates if t == title]
        return sorted(found, key=lambda v: int(v[1:]))

    def latest_version(self, title):
        return self.versions(title)[-1]

    def get_template(self, title, version=None):
        version = version or self.latest_version(title)
        return TemplateSource(title, version, self.templates[(title, version)])

    def get_page(self, title):
        return self.pages[title]


@pytest.fixture
def store():
    return WikiStore(ARCHIVE)


def render(text, templates=None, renames=None, pins=None):
    stub = StubStore(templates=templates, pages={"首页": text}, renames=renames)
    return Expander(stub, pins=pins).render_page("首页")


class TestParameters:
    def test_empty_param_stays_empty(self):
        result = render("{{T|x=}}", {("T", "v1"): "[{{{x|默认}}}]"})
        assert result.text == "[]"

    def test_missing_param_uses_default(self):
        result = render("{{T}}", {("T", "v1"): "[{{{x|默认}}}]"})
        assert result.text == "[默认]"

    def test_positional_params(self):
        result = render("{{T|一|二}}", {("T", "v1"): "{{{2}}}{{{1}}}"})
        assert result.text == "二一"

    def test_param_without_default_stays_literal(self):
        result = render("{{T}}", {("T", "v1"): "{{{x}}}"})
        assert result.text == "{{{x}}}"

    def test_renames_resolve(self):
        result = render(
            "{{旧名}}",
            {("新名", "v1"): "内容"},
            renames={"旧名": "新名"},
        )
        assert result.text == "内容"
        assert result.templates_used == {"新名": "v1"}


class TestVisibilityTags:
    def test_includeonly_transcluded_not_viewed(self):
        templates = {("T", "v1"): "<includeonly>转</includeonly><noinclude>读</noinclude>"}
        assert render("{{T}}", templates).text == "转"
        stub = StubStore(templates=templates)
        assert Expander(stub).render_template_page("T").text == "读"

    def test_onlyinclude_limits_transclusion(self):
        templates = {("T", "v1"): "前<onlyinclude>中</onlyinclude>后"}
        assert render("{{T}}", templates).text == "中"
        stub = StubStore(templates=templates)
        assert Expander(stub).render_template_page("T").text == "前中后"

    def test_noinclude_shown_when_viewed(self):
        templates = {("T", "v1"): "正<noinclude>附</noinclude>"}
        assert render("{{T}}", templates).text == "正"
        stub = StubStore(templates=templates)
        assert Expander(stub).render_template_page("T").text == "正附"


class TestLoops:
    def test_loop_keeps_placeholder_and_continues(self):
        result = render("前{{T}}后", {("T", "v1"): "甲{{首页}}乙"})
        assert result.text == "前甲{{首页}}乙后"
        assert len(result.loops) == 1
        assert result.loops[0].title == "首页"
        assert result.loops[0].placeholder == "{{首页}}"

    def test_loop_via_param_default(self):
        result = render("{{T}}", {("T", "v1"): "x{{{see|{{首页}}}}}y"})
        assert result.text == "x{{首页}}y"
        assert result.loops[0].title == "首页"

    def test_kept_expansion_is_not_lent_to_loop(self):
        templates = {("T", "v1"): "x{{{see|{{首页}}}}}y"}
        stub = StubStore(templates=templates, pages={"首页": "{{T}}"})
        published = Expander(stub, pins={"T": "v1"}).render_page("首页")
        assert published.text == "x{{首页}}y"
        again = Expander(stub).render_page("首页")
        assert "{{首页}}" in again.text
        assert again.text.count("x") == 1


class TestArchivedScenario:
    def test_same_text_different_sources(self, store):
        jia = Expander(store, pins={"汇总": "v1"}).render_page("甲报告")
        yi = Expander(store, pins={"汇总": "v1", "备用": "v1"}).render_page("乙报告")
        assert "未提交" in jia.text
        assert "未提交" in yi.text
        jia_src = {p.source_title for p in jia.pieces if "未提交" in p.text}
        yi_src = {p.source_title for p in yi.pieces if "未提交" in p.text}
        assert jia_src == {"甲报告"}
        assert yi_src == {"备用"}

    def test_signed_jia_pinned_to_old_summary(self, store):
        jia = Expander(store, pins={"汇总": "v1"}).render_page("甲报告")
        assert jia.templates_used == {"汇总": "v1"}
        assert "参见" not in jia.text

    def test_correction_republishes_only_affected_piece(self, store):
        pins_old = {"汇总": "v1", "备用": "v1"}
        pins_new = {"汇总": "v1", "备用": "v2"}
        yi_old = Expander(store, pins=pins_old).render_page("乙报告")
        yi_new = Expander(store, pins=pins_new).render_page("乙报告")
        assert "未提交" in yi_old.text
        assert "未提交（待补录）" in yi_new.text
        old_rest = [p for p in yi_old.pieces if p.source_title != "备用"]
        new_rest = [p for p in yi_new.pieces if p.source_title != "备用"]
        assert [(p.text, p.source_title, p.source_version) for p in old_rest] == [
            (p.text, p.source_title, p.source_version) for p in new_rest
        ]
        jia_before = Expander(store, pins={"汇总": "v1"}).render_page("甲报告")
        jia_after = Expander(store, pins={"汇总": "v1"}).render_page("甲报告")
        assert jia_before.text == jia_after.text
        assert "备用" not in jia_after.templates_used

    def test_summary_noinclude_call_is_not_a_loop_for_jia(self, store):
        jia = Expander(store, pins={"汇总": "v1"}).render_page("甲报告")
        assert jia.loops == []
        assert "模板说明" not in jia.text

    def test_summary_v2_default_loops_back_to_entry(self, store):
        result = Expander(store).render_page("甲报告")
        assert result.templates_used["汇总"] == "v2"
        assert "{{甲报告}}" in result.text
        assert "读数栏目：未提交；备注：数据已复核" in result.text
        loop = result.loops[0]
        assert loop.title == "甲报告"
        assert "参见" in loop.via
        assert loop.stack == ["甲报告", "汇总"]

    def test_viewing_summary_page_shows_noinclude(self, store):
        view = Expander(store, pins={"备用": "v1"}).render_template_page("汇总", "v1")
        assert "模板说明" in view.text
        assert "{{汇总模板|读数=未提交|备注=数据已复核}}" in view.text
        assert view.loops[0].title == "汇总"

    def test_fallback_view_hides_includeonly(self, store):
        view = Expander(store).render_template_page("备用", "v1")
        assert "未提交" not in view.text
        assert "备用读数模板" in view.text
