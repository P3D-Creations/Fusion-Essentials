# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""cam_data's tool read, from an operation's raw parameter values to the card rows a sheet prints
in mm and in inch. Raw values follow the units the live sweep reads back: feeds and surface speed
mm/min, lengths (feed per revolution included) cm. The milling tool is the Datron example: 8 mm
at 38000 rpm, cutting feed 700 mm/min."""

import importlib
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from tests.fakes.cam import FakeCAMParameter, FakeCAMParameters, FakeOperation, FakeTool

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
def cd():
    return _load("cam_data")


@pytest.fixture(scope="module")
def pdf():
    return _load("pdf_writer")


def _op(params, tool_json=None, description="Example tool"):
    parameters = FakeCAMParameters([FakeCAMParameter(k, value=v) for k, v in params.items()])
    return FakeOperation("Op", parameters=parameters, tool=FakeTool(description=description),
                         tool_json=json.dumps(tool_json) if tool_json else None)


_DATRON = {"tool_number": 3, "tool_type": "flat end mill", "tool_diameter": 0.8,
           "tool_fluteLength": 2.2, "tool_bodyLength": 3.0, "tool_overallLength": 6.0,
           "tool_spindleSpeed": 38000.0, "tool_feedCutting": 700.0}

_CSS_TURNING = {"tool_number": 2, "tool_type": "turning general",
                "tool_useConstantSurfaceSpeed": True, "tool_surfaceSpeed": 180000.0,
                "tool_feedCuttingRel": 0.018, "tool_maximumSpindleSpeed": 3000.0}


def _rows(pdf, t, units, doc_units="mm"):
    return dict(pdf._card_rows(t, units, doc_units))


class TestMillingRows:
    def test_mm_rows(self, cd, pdf):
        rows = _rows(pdf, cd._read_tool(_op(_DATRON), "mm"), "mm")
        assert (rows["Dia"], rows["Flute L"], rows["Below H"], rows["Assy L"]) == \
            ("8 mm", "22 mm", "30 mm", "60 mm")
        assert (rows["Max RPM"], rows["Max Feed"]) == ("38000", "700 mm/min")

    def test_inch_rows(self, cd, pdf):
        rows = _rows(pdf, cd._read_tool(_op(_DATRON), "in"), "in")
        assert (rows["Dia"], rows["Below H"]) == ("0.315 in", "1.181 in")
        assert rows["Max Feed"] == "27.6 in/min"

    def test_the_shaft_is_inside_the_stickout(self, cd):
        t = cd._read_tool(_op(dict(_DATRON, tool_shaftLength=1.0)), "mm")
        assert t.length_below_holder == pytest.approx(3.0)

    def test_the_stickout_cap_runs_after_the_tool_json_overlay(self, cd):
        # No LB: assembly gauge 130 mm - holder gauge 50 mm = 80 mm, past the 60 mm OAL.
        tj = {"unit": "millimeters", "geometry": {"assemblyGaugeLength": 130.0},
              "holder": {"gaugeLength": 50.0}}
        t = cd._read_tool(_op(_DATRON, tool_json=tj), "mm")
        assert t.length_below_holder == pytest.approx(6.0)


class TestTurningRows:
    def test_css_is_read_from_the_operations_switch(self, cd):
        t = cd._read_tool(_op(_CSS_TURNING), "mm")
        assert t.is_css and t.surface_speed == pytest.approx(180000.0)
        assert t.feed_per_rev == pytest.approx(0.18)

    def test_mm_rows(self, cd, pdf):
        rows = _rows(pdf, cd._read_tool(_op(_CSS_TURNING), "mm"), "mm")
        assert (rows["Sfc Spd"], rows["Feed/Rev"], rows["Max RPM"]) == \
            ("180 m/min", "0.18 mm/rev", "3000")

    def test_inch_rows(self, cd, pdf):
        rows = _rows(pdf, cd._read_tool(_op(_CSS_TURNING), "in"), "in")
        # 180000 mm/min / 304.8 = 590.6 ft/min; 0.18 mm / 25.4 = 0.0071 in.
        assert (rows["Sfc Spd"], rows["Feed/Rev"]) == ("591 ft/min", "0.0071 in/rev")

    @pytest.mark.parametrize("doc_units,want", [("in", "591 ft/min"), ("mm", "180 m/min")])
    def test_dual_shows_the_documents_unit(self, cd, pdf, doc_units, want):
        rows = _rows(pdf, cd._read_tool(_op(_CSS_TURNING), "dual"), "dual", doc_units)
        assert rows["Sfc Spd"] == want
