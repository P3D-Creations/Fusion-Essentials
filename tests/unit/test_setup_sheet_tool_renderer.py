# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""The setup-sheet tool renderer: the outline each tool type is built from, the zone colours,
clipping at the gauge line, and the turning image package. Tools are synthetic ToolInfo values
(cm scalars, mm segments) in the shapes Fusion's library data takes."""

import base64
import importlib
import importlib.util
import struct
import sys
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

import pytest

_PKG_DIR = Path(__file__).parents[2] / "commands" / "setupSheets"
_PKG = "setup_sheets_under_test"


def _load(sub):
    if _PKG not in sys.modules:
        spec = importlib.util.spec_from_file_location(
            _PKG, _PKG_DIR / "__init__.py", submodule_search_locations=[str(_PKG_DIR)])
        mod = importlib.util.module_from_spec(spec)
        sys.modules[_PKG] = mod
        spec.loader.exec_module(mod)
    return importlib.import_module(f"{_PKG}.{sub}")


@pytest.fixture(scope="module")
def r():
    return _load("tool_renderer")


@pytest.fixture(scope="module")
def ToolInfo():
    return _load("sheet_data").ToolInfo


def _mill(ToolInfo, **kw):
    """A 10 mm tool, 20 mm flutes, 30 mm shoulder, 40 mm stickout (cm scalars)."""
    base = dict(tool_type="flat end mill", diameter=1.0, flute_length=2.0,
                shoulder_length=3.0, shaft_diameter=1.0, length_below_holder=4.0,
                overall_length=7.0, holder_segments=[(30.0, 20.0, 30.0)])
    base.update(kw)
    return ToolInfo(**base)


def _outline(r, tool):
    kind = r._classify(tool)
    g = r._Geo(tool, kind)
    pts, overlays = r._tool_outline(g, g.LBH)
    return pts, overlays


def _r_at(pts, z):
    """Radius of the outline at height z (first matching span)."""
    for (z0, r0), (z1, r1) in zip(pts, pts[1:]):
        if z0 <= z <= z1 and z1 > z0:
            return r0 + (r1 - r0) * (z - z0) / (z1 - z0)
    raise AssertionError(f"z={z} outside the outline")


class TestShaftSegments:
    def test_segments_stack_up_from_the_top_of_the_shoulder(self, r, ToolInfo):
        t = _mill(ToolInfo, shaft_sections=[(5.0, 6.0, 6.0), (4.0, 6.0, 10.0)],
                  shoulder_diameter=0.6)
        pts, _ = _outline(r, t)
        assert _r_at(pts, 32.0) == pytest.approx(3.0)   # first segment, 30..35 mm
        assert _r_at(pts, 37.0) == pytest.approx(4.0)   # taper 6 -> 10 over 35..39 mm
        assert _r_at(pts, 39.5) == pytest.approx(5.0)   # shank above the segments

    def test_segments_longer_than_the_stickout_are_cut_at_the_gauge_line(self, r, ToolInfo):
        t = _mill(ToolInfo, shaft_sections=[(50.0, 8.0, 8.0)])
        pts, _ = _outline(r, t)
        assert max(z for z, _ in pts) == pytest.approx(40.0)
        assert _r_at(pts, 10.0) == pytest.approx(5.0), "flutes keep their diameter"

    def test_without_segments_the_neck_steps_to_the_shank_at_45_degrees(self, r, ToolInfo):
        t = _mill(ToolInfo, shoulder_diameter=0.6, shaft_diameter=1.0)
        pts, _ = _outline(r, t)
        assert _r_at(pts, 30.0 + 1.0) == pytest.approx(4.0)
        assert _r_at(pts, 36.0) == pytest.approx(5.0)


class TestTipShapes:
    def test_tapered_ball_starts_on_the_axis_and_widens_upward(self, r, ToolInfo):
        # DC is the taper cone's diameter at the tip plane: 2*RE*(1/cos - tan).
        t = _mill(ToolInfo, tool_type="tapered mill", diameter=0.1155, corner_radius=0.1,
                  taper_angle=30.0, flute_length=2.5, shoulder_length=2.5,
                  shoulder_diameter=0.3, shaft_diameter=0.3)
        pts, _ = _outline(r, t)
        assert pts[0] == pytest.approx((0.0, 0.0), abs=1e-3)
        # On the cone: r = DC/2 + z * tan(30), up to the 3 mm shoulder diameter.
        assert _r_at(pts, 1.2) == pytest.approx(0.5775 + 1.2 * 0.57735, rel=1e-3)
        assert _r_at(pts, 2.4) == pytest.approx(1.5)

    def test_tapered_bull_keeps_a_flat_at_the_tip(self, r, ToolInfo):
        t = _mill(ToolInfo, tool_type="tapered mill", diameter=0.2, corner_radius=0.05,
                  taper_angle=20.0, shoulder_diameter=0.6, shaft_diameter=0.6)
        pts, _ = _outline(r, t)
        assert pts[0][0] == 0.0 and pts[0][1] > 0.2

    def test_dovetail_is_widest_at_the_bottom(self, r, ToolInfo):
        t = _mill(ToolInfo, tool_type="dovetail mill", diameter=2.0, tip_diameter=2.0,
                  taper_angle=45.0, flute_length=0.6, shoulder_diameter=0.8,
                  shaft_diameter=1.0)
        pts, _ = _outline(r, t)
        assert _r_at(pts, 0.1) > _r_at(pts, 5.9)
        assert _r_at(pts, 0.0) == pytest.approx(10.0)

    def test_corner_rounding_mill_arc_is_concave(self, r, ToolInfo):
        t = _mill(ToolInfo, tool_type="radius mill", diameter=0.4, corner_radius=0.5,
                  flute_length=0.6, shoulder_diameter=1.4, shaft_diameter=1.0)
        pts, _ = _outline(r, t)
        assert _r_at(pts, 0.0) == pytest.approx(2.0)
        assert _r_at(pts, 5.0) == pytest.approx(7.0)
        chord_mid = (2.0 + 7.0) / 2
        assert _r_at(pts, 2.5) < chord_mid, "a convex bulge would sit outside the chord"

    def test_drill_point_uses_the_full_point_angle(self, r, ToolInfo):
        t = _mill(ToolInfo, tool_type="drill", tip_angle=90.0)
        pts, _ = _outline(r, t)
        assert pts[0] == (0.0, 0.0)
        assert _r_at(pts, 2.5) == pytest.approx(2.5), "90 deg point: radius grows 1:1"

    def test_probe_stem_runs_at_shaft_diameter_down_to_the_ball(self, r, ToolInfo):
        t = _mill(ToolInfo, tool_type="probe", diameter=0.6, flute_length=1.2,
                  shoulder_length=1.2, shaft_diameter=0.45, corner_radius=0.3)
        pts, overlays = _outline(r, t)
        assert pts[0] == pytest.approx((3.0, 2.25))
        assert {round(rr, 6) for _, rr in pts} == {2.25}
        assert overlays == [("circle", (3.0, 0.0, 3.0), "probe")]

    def test_center_drill_ta_is_the_included_countersink_angle(self, r, ToolInfo):
        # A stock center drill's TA 60 is the included angle: 30 from the axis, so r grows
        # tan(30) per mm above the pilot.
        half = _load("tool_json").taper_half_angle(60.0, "center drill")
        assert half == 30.0
        t = _mill(ToolInfo, tool_type="center drill", diameter=1.0, tip_diameter=0.3,
                  tip_length=0.4, tip_angle=118.0, taper_angle=half)
        pts, _ = _outline(r, t)
        assert _r_at(pts, 5.0) == pytest.approx(1.5 + 1.0 * 0.57735, rel=1e-3)

    def test_thread_mill_teeth_alternate_between_major_and_minor(self, r, ToolInfo):
        t = _mill(ToolInfo, tool_type="thread mill", diameter=1.0, flute_length=0.45,
                  thread_pitch=0.15, thread_profile_angle=60.0, shoulder_diameter=0.8)
        pts, _ = _outline(r, t)
        teeth = [p for p in pts if p[0] <= 4.5]
        assert sum(1 for _, rr in teeth if rr == pytest.approx(5.0)) == 3


class TestClipZ:
    def test_a_step_on_a_boundary_is_split_between_the_two_zones(self, r):
        disc = [(0.0, 10.0), (1.0, 10.0), (1.0, 3.0), (5.0, 3.0)]
        assert r._clip_z(disc, 0.0, 1.0) == [(0.0, 10.0), (1.0, 10.0)]
        assert r._clip_z(disc, 1.0, 5.0) == [(1.0, 3.0), (5.0, 3.0)]

    def test_crossings_are_interpolated(self, r):
        assert r._clip_z([(0.0, 0.0), (10.0, 10.0)], 2.0, 4.0) == [(2.0, 2.0), (4.0, 4.0)]


def _zones(r, svg):
    """{zone: (y_top, y_bottom, width)} of each zone polygon in px, plus the gauge line's y."""
    out = {}
    root = ET.fromstring(svg)
    for zone in ("flute", "shoulder", "shaft", "holder"):
        polys = [e for e in root.iter() if e.tag.endswith("polygon")
                 and e.get("fill") == r.STYLE[zone][0]]
        if polys:
            pts = [tuple(map(float, p.split(","))) for p in polys[0].get("points").split()]
            ys, xs = [y for _, y in pts], [x for x, _ in pts]
            out[zone] = (min(ys), max(ys), max(xs) - min(xs))
    gauge = [e for e in root.iter() if e.tag.endswith("line")]
    out["gauge"] = float(gauge[0].get("y1"))
    return out


class TestMillingSvg:
    def test_each_zone_gets_its_own_colour(self, r, ToolInfo):
        svg = r.render_tool_svg(_mill(ToolInfo, shoulder_diameter=0.8))
        fills = {e.get("fill") for e in ET.fromstring(svg).iter()
                 if e.tag.endswith("polygon")}
        for zone in ("flute", "shoulder", "shaft", "holder"):
            assert r.STYLE[zone][0] in fills, zone

    def test_zone_colours_are_distinct(self, r):
        fills = [r.STYLE[k][0] for k in ("flute", "shoulder", "shaft", "holder")]
        assert len(set(fills)) == 4

    def test_a_tall_holder_is_cut_with_a_break_line(self, r, ToolInfo):
        t = _mill(ToolInfo, holder_segments=[(300.0, 20.0, 60.0)])
        svg = r.render_tool_svg(t)
        holder = [e for e in ET.fromstring(svg).iter()
                  if e.get("fill") == r.STYLE["holder"][0]][0]
        ys = [float(p.split(",")[1]) for p in holder.get("points").split()]
        assert len(set(round(y, 1) for y in ys if y < min(ys) + 3)) >= 2, "zig-zag top edge"

    @pytest.mark.parametrize("tool_type", ["flat end mill", "ball end mill", "drill",
                                           "chamfer mill", "reamer", "spot drill"])
    def test_zones_span_flute_shoulder_and_shaft_lengths(self, r, ToolInfo, tool_type):
        # _mill: flutes 0-20 mm, shoulder 20-30 mm, shaft 30-40 mm up to the gauge line.
        t = _mill(ToolInfo, tool_type=tool_type, tip_angle=118.0, taper_angle=30.0,
                  tip_diameter=0.3, shoulder_diameter=0.8)
        z = _zones(r, r.render_tool_svg(t))
        y_tip = z["flute"][1]
        s = (y_tip - z["gauge"]) / 40.0
        assert s > 0
        assert z["flute"][0] == pytest.approx(y_tip - 20 * s, abs=0.02)
        assert z["shoulder"][:2] == pytest.approx((y_tip - 30 * s, y_tip - 20 * s), abs=0.02)
        assert z["shaft"][:2] == pytest.approx((z["gauge"], y_tip - 30 * s), abs=0.02)
        assert z["shoulder"][2] == pytest.approx(8 * s, abs=0.02)   # shoulder diameter 8 mm
        assert z["holder"][1] == pytest.approx(z["gauge"], abs=0.02)

    def test_flute_width_is_the_diameter_at_the_stickouts_scale(self, r, ToolInfo):
        z = _zones(r, r.render_tool_svg(_mill(ToolInfo, shoulder_diameter=0.8)))
        s = (z["flute"][1] - z["gauge"]) / 40.0
        assert z["flute"][2] == pytest.approx(10 * s, abs=0.02)

    def test_a_wide_tool_is_fitted_to_the_width_cap(self, r, ToolInfo):
        t = _mill(ToolInfo, tool_type="slot mill", diameter=50.0, flute_length=0.3,
                  shoulder_length=0.3, length_below_holder=0.3, shaft_diameter=2.0)
        root = ET.fromstring(r.render_tool_svg(t, 200))
        assert float(root.get("width")) <= 250


def _turn(ToolInfo, **kw):
    base = dict(tool_type="turning general", is_turning_tool=True, insert_shape="C",
                inscribed_circle=1.27, nose_radius=0.08, hand="R", holder_style="L",
                holder_shank_width=2.0, holder_length=12.5, holder_head_length=3.0,
                holder_cutting_width=2.5, holder_type="ISO L")
    base.update(kw)
    return ToolInfo(**base)


def _png(w, h):
    raw = b"".join(b"\x00" + b"\x80" * w * 3 for _ in range(h))
    def chunk(kind, data):
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


class TestTurning:
    def test_left_hand_mirrors_the_right_hand_tool(self, r, ToolInfo):
        right = r._turning_model(_turn(ToolInfo, hand="R"))
        left = r._turning_model(_turn(ToolInfo, hand="L"))
        assert [(-x, y) for x, y in right.insert] == pytest.approx(left.insert)

    def test_ic_sizes_the_insert(self, r, ToolInfo):
        m = r._turning_model(_turn(ToolInfo))
        assert m.ic[2] * 2 == pytest.approx(12.7)

    def test_edge_length_sizes_the_insert_when_ic_is_absent(self, r, ToolInfo):
        m = r._turning_model(_turn(ToolInfo, insert_shape="V", inscribed_circle=0,
                                   edge_length=1.66, nose_radius=0))
        # A 35 deg rhombus: IC = edge * sin(35).
        assert m.ic[2] * 2 == pytest.approx(16.6 * 0.5736, rel=1e-3)

    @pytest.mark.parametrize("shape,tt,sub", [
        ("groove round", "turning grooving", "grooving"),
        ("thread iso double", "turning threading", "threading"),
        ("C", "turning boring", "boring"),
        ("C", "turning general", "general"),
    ])
    def test_sub_type(self, r, ToolInfo, shape, tt, sub):
        assert r._classify_turning(_turn(ToolInfo, insert_shape=shape, tool_type=tt)) == sub

    def test_package_has_three_panels_and_a_block_placeholder(self, r, ToolInfo):
        svg = r.render_turning_package_svg(_turn(ToolInfo))
        root = ET.fromstring(svg)
        texts = [e.text for e in root.iter() if e.tag.endswith("text")]
        assert "Insert" in texts and "Holder + insert" in texts
        assert "Holder + insert + block" in texts and "no block image" in texts
        assert not [e for e in root.iter() if e.tag.endswith("image")]

    def test_block_image_fills_the_third_slot_keeping_its_aspect(self, r, ToolInfo, tmp_path):
        png = tmp_path / "block.png"
        png.write_bytes(_png(300, 100))
        svg = r.render_turning_package_svg(_turn(ToolInfo, block_image=str(png)))
        img = [e for e in ET.fromstring(svg).iter() if e.tag.endswith("image")][0]
        assert img.get("href").startswith("data:image/png;base64,")
        assert float(img.get("width")) / float(img.get("height")) == pytest.approx(3.0, rel=1e-3)
        assert base64.b64decode(img.get("href").split(",", 1)[1]) == png.read_bytes()

    def test_solid_tool_draws_one_body_and_no_insert(self, r, ToolInfo):
        svg = r.render_turning_package_svg(_turn(ToolInfo, is_solid_tool=True))
        fills = {e.get("fill") for e in ET.fromstring(svg).iter() if e.tag.endswith("polygon")}
        assert r.STYLE["solid"][0] in fills
        assert r.STYLE["insert"][0] not in fills
        assert r.STYLE["holder"][0] not in fills

    def test_render_tool_svg_routes_turning_types_away_from_milling(self, r, ToolInfo):
        # "turning boring" would otherwise match the milling boring-bar keyword.
        svg = r.render_tool_svg(_turn(ToolInfo, tool_type="turning boring",
                                      is_turning_tool=False))
        fills = {e.get("fill") for e in ET.fromstring(svg).iter() if e.tag.endswith("polygon")}
        assert r.STYLE["insert"][0] in fills and r.STYLE["flute"][0] not in fills


class TestSavingDrawings:
    def test_one_failing_tool_costs_only_its_own_drawing(self, r, ToolInfo, tmp_path,
                                                          monkeypatch):
        real = r.tool_svg_markup

        def markup(tool, *a, **kw):
            if tool.tool_number == 7:
                raise RuntimeError("boom")
            return real(tool, *a, **kw)
        monkeypatch.setattr(r, "tool_svg_markup", markup)
        tools = [_mill(ToolInfo, tool_number=n, description=f"Mill {n}") for n in (1, 7, 9)]
        paths, failures = r.save_all_tool_svgs(tools, str(tmp_path), "Doc")
        assert sorted(paths) == sorted(r.drawing_key(t) for t in (tools[0], tools[2]))
        assert failures == ["T7 Mill 7: RuntimeError: boom"]

    def test_the_same_number_on_two_machines_gets_each_tools_own_drawing(self, r, ToolInfo,
                                                                          tmp_path):
        md = _load("markdown_writer")
        a = _mill(ToolInfo, tool_number=5, uid="T5", guid="A", description="T5")
        b = _mill(ToolInfo, tool_number=5, uid="T5", guid="B", description="T5", diameter=0.3)
        paths, failures = r.save_all_tool_svgs([a, b], str(tmp_path), "Doc")
        assert failures == [] and len(paths) == 2
        block_b = md._single_tool_block(b, "mm", paths)
        assert md._read_svg_inline(paths[r.drawing_key(b)]) in block_b
        assert md._read_svg_inline(paths[r.drawing_key(a)]) not in block_b

    def test_a_holder_with_zero_diameters_still_renders(self, r, ToolInfo):
        t = ToolInfo(tool_type="holder", holder_segments=[(30.0, 0.0, 0.0)])
        assert ET.fromstring(r.render_tool_svg(t)).get("width")


@pytest.mark.parametrize("tool_type", [
    "flat end mill", "ball end mill", "bull nose end mill", "chamfer mill", "dovetail mill",
    "tapered mill", "face mill", "lollipop mill", "thread mill", "slot mill", "radius mill",
    "form mill", "center drill", "spot drill", "drill", "counter sink", "counter bore",
    "reamer", "boring bar", "tap right hand", "engrave", "probe", "holder", "laser cutter",
])
def test_every_milling_type_renders_well_formed_svg(r, ToolInfo, tool_type):
    t = _mill(ToolInfo, tool_type=tool_type, corner_radius=0.2, tip_diameter=0.3,
              tip_length=0.4, taper_angle=30.0, tip_angle=118.0, thread_pitch=0.15,
              shoulder_diameter=0.6, max_diameter=1.2)
    root = ET.fromstring(r.render_tool_svg(t))
    assert float(root.get("width")) > 0 and float(root.get("height")) > 0
    assert any(e.tag.endswith(("polygon", "circle")) for e in root.iter())
