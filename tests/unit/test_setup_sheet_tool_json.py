# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""from_tool_json: a library tool's JSON decoded into the ToolInfo the setup-sheet renderer reads.

The fixtures are synthetic tool JSON in the shape Fusion's Tool.toJson() writes (invented values).
ToolInfo keeps scalar lengths in cm and segment lists in mm, the same convention cam_data fills."""

import copy
import importlib
import importlib.util
import json
import math
import sys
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
def tj():
    return _load("tool_json")


def _end_mill(**geom):
    g = {"DC": 0.5, "LCF": 1.0, "LB": 1.5, "OAL": 3.0, "NOF": 4, "RE": 0.03, "SFDM": 0.5,
         "shoulder-length": 1.1, "shoulder-diameter": 0.48, "tip-diameter": 0.44,
         "assemblyGaugeLength": 4.5}
    g.update(geom)
    return {
        "type": "bull nose end mill", "unit": "inches", "description": "Example 1/2 bull",
        "vendor": "Acme", "product-id": "AC-500",
        "geometry": g,
        "holder": {"unit": "inches", "gaugeLength": 3.0, "description": "Example ER32",
                   "product-id": "H-1",
                   "segments": [{"height": 1.0, "lower-diameter": 1.0, "upper-diameter": 1.25},
                                {"height": 2.0, "lower-diameter": 1.75, "upper-diameter": 1.75}]},
        "shaft": {"type": "shaft",
                  "segments": [{"height": 0.25, "lower-diameter": 0.4, "upper-diameter": 0.5}]},
        "post-process": {"number": 12, "length-offset": 12, "diameter-offset": 40,
                         "comment": ""},
    }


def _inch_tool_in_mm_holder():
    """A 1/4 in end mill (inch JSON, no LB) in a metric holder: gauge 50 mm, segments in mm."""
    return {
        "type": "flat end mill", "unit": "inches", "description": "Example 1/4 flat",
        "guid": "guid-inch-1",
        "geometry": {"DC": 0.25, "LCF": 0.75, "OAL": 6.0, "NOF": 3, "SFDM": 0.25,
                     "assemblyGaugeLength": 4.0},
        "holder": {"unit": "millimeters", "gaugeLength": 50.0, "description": "Example SK40",
                   "segments": [{"height": 20.0, "lower-diameter": 25.0, "upper-diameter": 32.0}]},
        "post-process": {"number": 4},
    }


def _turning(**over):
    j = {
        "type": "turning general", "unit": "millimeters", "description": "Example CNMG",
        "geometry": {"SC": "C", "INSD": 12.7, "SIZE_SPECIFICATION_MODE": "IC", "RE": 0.8,
                     "S": 4.76, "RA": 0, "OAL": 30, "tool_insertWidth": 0,
                     "tool_grooveWidth": 0},
        "holder": {"HAND": "L", "W": 20, "H": 20, "OAL": 125, "LH": 30, "CW": 25,
                   "THSC": "L", "tool_roundShank": False},
        "setup": {"angle": 0, "compensation": "tip tangent"},
        "post-process": {"number": 3, "compensation-offset": 13, "comment": ""},
    }
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(j.get(k), dict):
            j[k].update(v)
        else:
            j[k] = v
    return j


class TestUnitsMatchCamData:
    def test_scalar_lengths_land_in_cm_from_inches(self, tj):
        t = tj.from_tool_json(_end_mill())
        assert t.diameter == pytest.approx(1.27)
        assert t.flute_length == pytest.approx(2.54)
        assert t.corner_radius == pytest.approx(0.03 * 2.54)
        assert t.shoulder_length == pytest.approx(1.1 * 2.54)
        assert t.shoulder_diameter == pytest.approx(0.48 * 2.54)
        assert t.shaft_diameter == pytest.approx(1.27)

    def test_scalar_lengths_land_in_cm_from_millimetres(self, tj):
        j = _end_mill(DC=12.0, LCF=20.0)
        j["unit"] = "millimeters"
        t = tj.from_tool_json(j)
        assert t.diameter == pytest.approx(1.2)
        assert t.flute_length == pytest.approx(2.0)

    def test_segments_land_in_mm(self, tj):
        t = tj.from_tool_json(_end_mill())
        assert t.holder_segments[0] == pytest.approx((25.4, 25.4, 31.75))
        assert t.shaft_sections == [pytest.approx((6.35, 10.16, 12.7))]

    def test_holder_segments_use_the_holders_own_unit(self, tj):
        j = _end_mill()
        j["holder"]["unit"] = "millimeters"
        t = tj.from_tool_json(j)
        assert t.holder_segments[0] == pytest.approx((1.0, 1.0, 1.25))

    def test_length_below_holder_is_lb_when_the_json_has_one(self, tj):
        t = tj.from_tool_json(_end_mill(LB=1.25))   # agl - hgl would give 1.5 in
        assert t.length_below_holder == pytest.approx(1.25 * 2.54)

    def test_without_lb_an_inch_tool_in_a_mm_holder_subtracts_in_each_own_unit(self, tj):
        t = tj.from_tool_json(_inch_tool_in_mm_holder())
        assert t.length_below_holder == pytest.approx(4.0 * 2.54 - 5.0)   # 101.6 - 50 mm
        assert t.holder_segments[0] == pytest.approx((20.0, 25.0, 32.0))

    def test_an_inch_tool_in_a_mm_holder_with_lb_keeps_lb(self, tj):
        j = _inch_tool_in_mm_holder()
        j["geometry"]["LB"] = 2.0
        assert tj.from_tool_json(j).length_below_holder == pytest.approx(2.0 * 2.54)

    def test_stickout_is_capped_at_the_overall_length(self, tj):
        t = tj.from_tool_json(_end_mill(LB=9.0))
        assert t.length_below_holder == pytest.approx(3.0 * 2.54)

    def test_length_below_holder_falls_back_to_lb_without_a_holder(self, tj):
        j = _end_mill(LB=1.25)
        del j["holder"]
        t = tj.from_tool_json(j)
        assert t.length_below_holder == pytest.approx(1.25 * 2.54)
        assert t.holder_segments == []

    def test_sig_is_the_full_point_angle(self, tj):
        t = tj.from_tool_json(_end_mill(SIG=118))
        assert t.tip_angle == 118

    @pytest.mark.parametrize("tool_type,ta,half", [
        ("center drill", 60, 30), ("chamfer mill", 45, 45), ("tapered mill", 5, 5)])
    def test_ta_is_included_for_a_center_drill_and_half_elsewhere(self, tj, tool_type, ta,
                                                                  half):
        j = _end_mill(TA=ta)
        j["type"] = tool_type
        assert tj.from_tool_json(j).taper_angle == half

    def test_a_tip_angle_already_read_from_parameters_is_kept(self, tj):
        t = tj.ToolInfo(tip_angle=135.0)
        tj.apply_tool_json(t, _end_mill(SIG=118))
        assert t.tip_angle == 135.0

    def test_identity_and_offsets(self, tj):
        t = tj.from_tool_json(json.dumps(_end_mill()))
        assert (t.tool_number, t.length_offset, t.diameter_offset) == (12, 12, 40)
        assert (t.vendor, t.part_number, t.holder_description) == ("Acme", "AC-500", "Example ER32")
        assert t.number_of_flutes == 4
        assert not t.is_turning_tool

    def test_rejects_json_that_is_not_an_object(self, tj):
        with pytest.raises(ValueError, match="list"):
            tj.from_tool_json("[1, 2]")

    def test_the_guid_is_the_tools_identity(self, tj):
        assert tj.from_tool_json(_inch_tool_in_mm_holder()).guid == "guid-inch-1"

    def test_a_decode_that_raises_partway_leaves_the_tool_untouched(self, tj):
        t = tj.ToolInfo(tool_type="from parameters", description="Kept", diameter=0.6)
        before = copy.deepcopy(t)
        bad = _end_mill(profile=[{"end": [0, 0]}, {"end": ["not a number", 1]}])
        with pytest.raises(ValueError):
            tj.apply_tool_json(t, bad)   # type, vendor, holder decode before the profile raises
        assert t == before


class TestHolderOnlyAndForm:
    def test_holder_only_entry_reads_top_level_segments(self, tj):
        j = {"type": "holder", "unit": "millimeters", "gaugeLength": 50,
             "segments": [{"height": 20, "lower-diameter": 20, "upper-diameter": 25},
                          {"height": 30, "lower-diameter": 40, "upper-diameter": 40}]}
        t = tj.from_tool_json(j)
        assert t.holder_segments == [(20, 20, 25), (30, 40, 40)]

    def test_form_profile_arcs_are_tessellated_on_their_circle(self, tj):
        profile = [{"end": [0, 0]}, {"end": [2, 0]},
                   {"arc": True, "ccw": True, "center": [2, 1], "end": [3, 1]},
                   {"end": [3, 10]}, {"end": [0, 10]}]
        pts = tj.tessellate_profile(profile, 1.0)
        arc = [p for p in pts if 0 < p[0] < 1]
        assert arc, "the arc contributes intermediate points"
        for z, r in arc:
            assert math.hypot(r - 2, z - 1) == pytest.approx(1.0)
        assert pts[-1] == (10, 3), "the closing point back on the axis is dropped"


class TestTurning:
    def test_insert_and_holder_decode(self, tj):
        t = tj.from_tool_json(_turning())
        assert t.is_turning_tool
        assert t.insert_shape == "C"
        assert t.insert_type == "ISO C 80°"
        assert t.inscribed_circle == pytest.approx(1.27)
        assert t.edge_length == 0
        assert t.nose_radius == pytest.approx(0.08)
        assert t.hand == "L"
        assert t.holder_type == "ISO L"
        assert (t.holder_shank_width, t.holder_length, t.holder_cutting_width) == \
            pytest.approx((2.0, 12.5, 2.5))
        assert t.compensation_mode == "Tip tangent"
        assert t.compensation_offset == 13

    def test_cutting_edge_size_mode_fills_edge_length_not_ic(self, tj):
        t = tj.from_tool_json(_turning(geometry={"SC": "V", "INSD": 16.6,
                                                 "SIZE_SPECIFICATION_MODE": "CE"}))
        assert t.edge_length == pytest.approx(1.66)
        assert t.inscribed_circle == 0

    def test_grooving_insert_size_is_not_reported_as_ic(self, tj):
        t = tj.from_tool_json(_turning(
            type="turning grooving",
            geometry={"SC": "groove round", "INSD": 10, "tool_insertWidth": 3,
                      "tool_grooveWidth": 3.2}))
        assert t.inscribed_circle == 0
        assert t.insert_width == pytest.approx(0.3)
        assert t.groove_width == pytest.approx(0.32)
        assert t.insert_type == "Groove round"


class TestSolidDesignation:
    @pytest.mark.parametrize("where", ["comment", "description"])
    def test_tag_in_comment_or_description_marks_a_solid_tool(self, tj, where):
        j = _turning()
        if where == "comment":
            j["post-process"]["comment"] = "[solid]"
        else:
            j["description"] = "Example bar [Solid Carbide]"
        t = tj.from_tool_json(j)
        assert t.is_solid_tool
        assert "[" not in t.description

    def test_a_description_that_merely_says_solid_carbide_is_not_tagged(self, tj):
        t = tj.from_tool_json(_turning(description="3/16 Solid Carbide Boring Bar"))
        assert not t.is_solid_tool
        assert t.description == "3/16 Solid Carbide Boring Bar"

    def test_strip_leaves_no_double_spaces(self, tj):
        assert tj.strip_solid_tag("Bar  [ SOLID ]  x") == "Bar x"

    def test_strip_keeps_whitespace_away_from_the_tag(self, tj):
        assert tj.strip_solid_tag("Bar  12 mm\n2 fl [solid]") == "Bar  12 mm\n2 fl"
        t = tj.from_tool_json(_turning(description="3/16  Boring bar"))
        assert t.description == "3/16  Boring bar"
