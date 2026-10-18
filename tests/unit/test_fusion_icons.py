# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Native Fusion icon + our badge, composited at startup (commands/fusion_icons.py)."""

import importlib.util
import os

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_spec = importlib.util.spec_from_file_location(
    'fe_fusion_icons', os.path.join(REPO_ROOT, 'commands', 'fusion_icons.py'))
fusion_icons = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fusion_icons)

NATIVE = ('<svg width="32" height="32" viewBox="0 0 32 32" xmlns="http://www.w3.org/2000/svg">'
          '<g clip-path="url(#c1)"><path d="M0 0h32v32z"/></g>'
          '<defs><clipPath id="c1"><rect width="32" height="32"/></clipPath></defs></svg>')
OVERLAY = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 256 256">'
           '<circle cx="190" cy="190" r="62"/></svg>')


def test_compose_scales_native_into_the_256_grid_and_keeps_the_badge():
    out = fusion_icons.compose_badged(NATIVE, OVERLAY, 16)
    assert 'width="16" height="16" viewBox="0 0 256 256"' in out
    assert 'scale(6.5600)' in out                       # 256 / 32 * 0.82
    assert '<circle cx="190" cy="190" r="62"/>' in out
    assert out.count('<svg') == 1                        # no nested <svg> for Fusion's renderer


def test_native_ids_are_prefixed_so_they_cannot_collide():
    out = fusion_icons.compose_badged(NATIVE, OVERLAY, 32)
    assert 'id="fe_n_c1"' in out and 'url(#fe_n_c1)' in out
    assert 'id="c1"' not in out


def test_a_hyphenated_id_attribute_is_not_rewritten():
    native = NATIVE.replace('<g clip-path', '<g data-id="keep" clip-path')
    out = fusion_icons.compose_badged(native, OVERLAY, 32)
    assert 'data-id="keep"' in out and 'id="fe_n_c1"' in out


def test_an_undecodable_native_icon_returns_the_fallback(tmp_path, monkeypatch):
    native = tmp_path / 'native'
    native.mkdir()
    (native / '32x32.svg').write_bytes(b'<svg>\xff\xfe broken</svg>')
    overlay = tmp_path / 'overlay'
    overlay.mkdir()
    for theme in fusion_icons._THEMES:
        (overlay / f'32x32-{theme}.svg').write_text(OVERLAY)
    monkeypatch.setattr(fusion_icons, 'native_icon_folder', lambda name, fallback: str(native))
    assert fusion_icons.native_badged_icon('solid/x', str(overlay), str(tmp_path / 'c'),
                                           'FALLBACK') == 'FALLBACK'


def test_missing_native_icon_returns_the_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(fusion_icons, 'native_icon_folder', lambda name, fallback: fallback)
    assert fusion_icons.native_badged_icon('solid/nope', str(tmp_path), str(tmp_path / 'c'),
                                           'FALLBACK') == 'FALLBACK'


def test_composite_written_for_every_theme_and_size(tmp_path, monkeypatch):
    native = tmp_path / 'native'
    native.mkdir()
    (native / '32x32-light_gray.svg').write_text(NATIVE)
    (native / '32x32-dark_blue.svg').write_text(NATIVE)
    overlay = tmp_path / 'overlay'
    overlay.mkdir()
    for theme in fusion_icons._THEMES:
        (overlay / f'32x32-{theme}.svg').write_text(OVERLAY)
    monkeypatch.setattr(fusion_icons, 'native_icon_folder', lambda name, fallback: str(native))
    out = fusion_icons.native_badged_icon('solid/x', str(overlay), str(tmp_path / 'cache'), 'FB')
    assert out.rstrip(os.sep) == str(tmp_path / 'cache')
    assert len(os.listdir(out)) == len(fusion_icons._THEMES) * len(fusion_icons._SIZES)
