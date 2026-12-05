import pytest

from pycaption.cut_planning import (
    Box,
    CutPlanner,
    RenderOption,
    SceneBuilder,
    dfxp_render_option,
    effective_box,
    load_handoff,
)
from pycaption.geometry import Layout, Point, Size, Stretch, UnitEnum


WIDTH = 1000
HEIGHT = 562
FRAMERATE = 30
LOGO = Box.from_pixels(450, 0, 550, 112, WIDTH, HEIGHT)


def px_box(x0, y0, x1, y1):
    return Box.from_pixels(x0, y0, x1, y1, WIDTH, HEIGHT)


def planner(scenes, cut_start=20, cut_end=30):
    return CutPlanner(
        scenes,
        cut_start,
        cut_end,
        LOGO,
        framerate=FRAMERATE,
        video_width=WIDTH,
        video_height=HEIGHT,
    )


def locked_c_scene(plan1_box, plan2_box, original_box, start=22, end=28):
    builder = SceneBuilder("S1", locked_ids={"C"})
    builder.add_caption_timing(
        "C", start, end, FRAMERATE, original_box=original_box, text="C"
    )
    builder.add_option(RenderOption("plan1", {"C": plan1_box}))
    builder.add_option(RenderOption("plan2", {"C": plan2_box}))
    return builder.build()


class TestBox:
    def test_positive_area_overlap_blocks(self):
        assert LOGO.overlaps(px_box(500, 0, 600, 50))

    def test_edge_touch_is_not_overlap(self):
        # The box ends exactly where the logo begins: zero intersection area.
        touching = px_box(350, 0, 450, 100)
        assert not touching.overlaps(LOGO)

    def test_vertical_miss_is_not_overlap(self):
        # Horizontal span crosses the logo, but the height never reaches it.
        low = px_box(480, 400, 520, 460)
        assert not low.overlaps(LOGO)

    def test_pixel_to_percent_conversion(self):
        assert px_box(0, 0, 200, 112) == Box(0, 0, 20, 11200 / HEIGHT)


class TestEffectiveBox:
    def test_pixel_layout_is_relativized_and_kept(self):
        layout = Layout(
            Point(Size(100, UnitEnum.PIXEL), Size(200, UnitEnum.PIXEL)),
            Stretch(Size(300, UnitEnum.PIXEL), Size(100, UnitEnum.PIXEL)),
        )
        box = effective_box(layout, WIDTH, HEIGHT)
        assert box == Box(10, 20000 / HEIGHT, 40, 30000 / HEIGHT)

    def test_extent_past_screen_edge_is_clamped(self):
        layout = Layout(
            Point(Size(850, UnitEnum.PIXEL), Size(500, UnitEnum.PIXEL)),
            Stretch(Size(400, UnitEnum.PIXEL), Size(300, UnitEnum.PIXEL)),
        )
        box = effective_box(layout, WIDTH, HEIGHT)
        # fit_to_screen clamps horizontal extent to the 90% boundary and the
        # vertical extent to 95%.
        assert box.x0 == 85.0
        assert box.x1 == 90.0
        assert box.y1 == 95.0

    def test_layout_without_origin_has_no_box(self):
        layout = Layout(
            extent=Stretch(Size(30, UnitEnum.PERCENT), Size(10, UnitEnum.PERCENT))
        )
        assert effective_box(layout, WIDTH, HEIGHT) is None

    def test_absolute_layout_requires_video_dimensions(self):
        layout = Layout(
            Point(Size(100, UnitEnum.PIXEL), Size(0, UnitEnum.PIXEL)),
            Stretch(Size(100, UnitEnum.PIXEL), Size(50, UnitEnum.PIXEL)),
        )
        with pytest.raises(Exception):
            effective_box(layout)


class TestDfxpRenderOption:
    def _dfxp(self, region_extent, caption_id="C"):
        return f"""<tt xmlns="http://www.w3.org/ns/ttml"
        xmlns:tts="http://www.w3.org/ns/ttml#styling"
        xmlns:xml="http://www.w3.org/XML/1998/namespace"
        ttp:frameRate="30" tts:extent="1000px 562px">
        <head><layout>
        <region xml:id="r" tts:origin="0px 400px" tts:extent="{region_extent}"/>
        </layout></head>
        <body><div>
        <p xml:id="{caption_id}" region="r" begin="22f" end="28f">C</p>
        </div></body></tt>"""

    def test_region_inheritance_pixel_conversion_and_box_widths(self):
        option = dfxp_render_option("plan1", self._dfxp("200px 60px"), WIDTH, HEIGHT)
        assert option.box_for("C") == px_box(0, 400, 200, 460)

        wider = dfxp_render_option("plan2", self._dfxp("300px 60px"), WIDTH, HEIGHT)
        assert wider.box_for("C") == px_box(0, 400, 300, 460)

    def test_paragraph_without_id_is_index_addressed(self):
        markup = self._dfxp("200px 60px").replace('xml:id="C"', "")
        option = dfxp_render_option("plan1", markup, WIDTH, HEIGHT)
        assert option.box_for("0") == px_box(0, 400, 200, 460)


class TestCanonicalFilmExample:
    def test_only_frames_outside_locked_caption_are_editable(self):
        scene = locked_c_scene(
            plan1_box=px_box(0, 400, 200, 460),
            plan2_box=px_box(0, 400, 300, 460),
            original_box=px_box(0, 400, 250, 460),
        )
        result = planner([scene]).plan()

        assert result.editable_ranges == [(20, 22), (28, 30)]
        blocked = next(
            segment for segment in result.segments if segment.start_frame == 22
        )
        assert not blocked.editable
        assert [item.caption_id for item in blocked.visible] == ["C"]
        assert blocked.visible[0].locked
        assert not blocked.visible[0].blocked_by_logo

    def test_two_writings_with_the_same_c_box_open_the_whole_window(self):
        same_box = px_box(0, 400, 250, 460)
        scene = locked_c_scene(same_box, same_box, same_box)
        assert planner([scene]).plan().editable_ranges == [(20, 30)]

    def test_start_and_end_frames_are_not_spanning_frames(self):
        # A moved box is illegal only while C is lit; frames 22 and 28 are the
        # half-open boundaries, so the window stays editable outside [22,28).
        scene = locked_c_scene(
            plan1_box=px_box(480, 400, 520, 460),
            plan2_box=px_box(480, 400, 520, 460),
            original_box=px_box(0, 400, 250, 460),
        )
        assert planner([scene]).plan().editable_ranges == [(20, 22), (28, 30)]

    def test_concurrent_caption_is_still_checked_against_logo(self):
        builder = SceneBuilder("S1", locked_ids={"C"})
        builder.add_caption_timing(
            "C", 22, 28, FRAMERATE, original_box=px_box(0, 400, 250, 460)
        )
        # D is lit at the same time as C and its original box hits the logo.
        builder.add_caption_timing(
            "D", 22, 28, FRAMERATE, original_box=px_box(480, 0, 520, 100)
        )
        # The option keeps C's original box but does not render D at all.
        builder.add_option(RenderOption("plan1", {"C": px_box(0, 400, 250, 460)}))
        result = planner([builder.build()]).plan()
        assert result.editable_ranges == [(20, 22), (28, 30)]
        middle = next(
            segment for segment in result.segments if segment.start_frame == 22
        )
        assert not middle.editable
        d_visible = next(item for item in middle.visible if item.caption_id == "D")
        assert d_visible.blocked_by_logo
        assert d_visible.option_id is None


class TestOptionSelection:
    def test_each_scene_takes_its_only_clear_option(self):
        clear = px_box(0, 400, 200, 460)
        blocked = px_box(480, 0, 520, 100)

        scene_a = SceneBuilder("A")
        scene_a.add_caption_timing("A", 10, 25, FRAMERATE)
        scene_a.add_option(RenderOption("plan1", {"A": clear}))
        scene_a.add_option(RenderOption("plan2", {"A": blocked}))

        scene_b = SceneBuilder("B")
        scene_b.add_caption_timing("B", 25, 40, FRAMERATE)
        scene_b.add_option(RenderOption("plan1", {"B": blocked}))
        scene_b.add_option(RenderOption("plan2", {"B": clear}))

        result = planner([scene_a.build(), scene_b.build()]).plan()
        assert result.editable_ranges == [(20, 30)]
        first, second = result.segments
        assert first.assignment["A"] == "plan1"
        assert second.assignment["B"] == "plan2"

    def test_dropped_caption_falls_back_to_its_original_box(self):
        scene = SceneBuilder("O")
        scene.add_caption_timing(
            "O", 20, 30, FRAMERATE, original_box=px_box(480, 0, 520, 100)
        )
        scene.add_option(RenderOption("empty", {}))
        result = planner([scene.build()]).plan()

        assert result.editable_ranges == []
        visible = result.segments[0].visible[0]
        assert visible.option_id is None
        assert visible.blocked_by_logo

    def test_rendering_a_blocked_original_caption_clear_rescues_frames(self):
        scene = SceneBuilder("O")
        scene.add_caption_timing(
            "O", 20, 30, FRAMERATE, original_box=px_box(480, 0, 520, 100)
        )
        scene.add_option(RenderOption("empty", {}))
        scene.add_option(RenderOption("rescue", {"O": px_box(0, 400, 200, 460)}))
        assert planner([scene.build()]).plan().editable_ranges == [(20, 30)]

    def test_unknown_option_caption_is_rejected(self):
        scene = SceneBuilder("S")
        scene.add_option(RenderOption("x", {"Z": px_box(0, 0, 100, 50)}))
        with pytest.raises(ValueError, match="without timing"):
            planner([scene.build()])


class TestFullFilmRoute:
    @staticmethod
    def _scene(scene_id, size_index, caption_id, box):
        builder = SceneBuilder(scene_id, size_index=size_index)
        builder.add_caption_timing(caption_id, 10, 40, FRAMERATE)
        builder.add_option(RenderOption("a", {caption_id: box}))
        return builder.build()

    def test_working_size_group_is_chosen(self):
        blocked = px_box(480, 0, 520, 100)
        clear = px_box(0, 400, 200, 460)
        scenes = [
            self._scene("s1", 0, "X", blocked),
            self._scene("s2", 0, "Y", blocked),
            self._scene("s1", 1, "X", clear),
            self._scene("s2", 1, "Y", clear),
        ]
        cut_planner = planner(scenes)
        assert cut_planner.plan().editable_ranges == []
        assert cut_planner.full_film_route() == (1, {"s1": "a", "s2": "a"})

    def test_no_route_when_every_group_has_a_blocked_scene(self):
        blocked = px_box(480, 0, 520, 100)
        scenes = [
            self._scene("s1", 0, "X", blocked),
            self._scene("s2", 0, "Y", blocked),
        ]
        assert planner(scenes).full_film_route() is None

    def test_blocked_original_may_be_covered_by_another_scene(self):
        # X is owned by s1 and its original box hits the logo, but only s2's
        # option renders X clear. The constant route must allow this
        # cross-scene coverage rather than requiring s1 to render it itself.
        blocked = px_box(480, 0, 520, 100)
        clear = px_box(0, 400, 200, 460)
        s1 = SceneBuilder("s1")
        s1.add_caption_timing("X", 10, 40, FRAMERATE, original_box=blocked)
        s1.add_option(RenderOption("a", {}))
        s2 = SceneBuilder("s2")
        s2.add_option(RenderOption("b", {"X": clear}))
        cut_planner = planner([s1.build(), s2.build()])
        assert cut_planner.plan().editable_ranges == [(20, 30)]
        assert cut_planner.full_film_route() == (None, {"s1": "a", "s2": "b"})


class TestHandoffLoader:
    def test_loads_canonical_example(self):
        data = {
            "framerate": FRAMERATE,
            "video": {"width": WIDTH, "height": HEIGHT},
            "logo": {"x0": 450, "y0": 0, "x1": 550, "y1": 112},
            "cut": {"start": 20, "end": 30},
            "scenes": [
                {
                    "scene_id": "S1",
                    "locked": ["C"],
                    "captions": [
                        {"id": "C", "start": 22, "end": 28, "box": [0, 400, 250, 460]}
                    ],
                    "options": [
                        {"option_id": "plan1", "boxes": {"C": [0, 400, 200, 460]}},
                        {"option_id": "plan2", "boxes": {"C": [0, 400, 300, 460]}},
                    ],
                }
            ],
        }
        assert load_handoff(data).plan().editable_ranges == [(20, 22), (28, 30)]

    def test_dfxp_source_and_options_end_to_end(self):
        def dfxp(extent):
            return f"""<tt xmlns="http://www.w3.org/ns/ttml"
            xmlns:tts="http://www.w3.org/ns/ttml#styling"
            xmlns:xml="http://www.w3.org/XML/1998/namespace"
            ttp:frameRate="30" tts:extent="1000px 562px">
            <head><layout>
            <region xml:id="r" tts:origin="0px 400px" tts:extent="{extent}"/>
            </layout></head>
            <body><div region="r">
            <p xml:id="C" begin="22f" end="28f">C</p>
            </div></body></tt>"""

        data = {
            "framerate": FRAMERATE,
            "video": {"width": WIDTH, "height": HEIGHT},
            "logo": {"x0": 450, "y0": 0, "x1": 550, "y1": 112},
            "cut": {"start": 20, "end": 30},
            "scenes": [
                {
                    "scene_id": "S1",
                    "locked": ["C"],
                    "source_dfxp": dfxp("250px 60px"),
                    "options": [
                        {"option_id": "plan1", "dfxp": dfxp("200px 60px")},
                        {"option_id": "plan2", "dfxp": dfxp("300px 60px")},
                    ],
                }
            ],
        }
        assert load_handoff(data).plan().editable_ranges == [(20, 22), (28, 30)]

        same_data = data
        same_data["scenes"][0]["options"] = [
            {"option_id": "alt1", "dfxp": dfxp("250px 60px")},
            {"option_id": "alt2", "dfxp": dfxp("250px 60px")},
        ]
        assert load_handoff(same_data).plan().editable_ranges == [(20, 30)]


class TestEventSegmentation:
    def test_segment_count_tracks_caption_boundaries_not_frames(self):
        builder = SceneBuilder("S")
        # Three captions starting inside a 1000-frame cut window.
        for index, start in enumerate((100, 250, 700)):
            builder.add_caption_timing(
                f"c{index}",
                start,
                start + 50,
                FRAMERATE,
                original_box=px_box(0, 400, 100, 460),
            )
        builder.add_option(
            RenderOption(
                "o",
                {
                    "c0": px_box(0, 400, 100, 460),
                    "c1": px_box(0, 400, 100, 460),
                    "c2": px_box(0, 400, 100, 460),
                },
            )
        )
        result = planner([builder.build()], 0, 1000).plan()
        # Two window edges plus six caption edges, giving seven segments.
        assert len(result.segments) == 7
        assert result.editable_ranges == [(0, 1000)]
