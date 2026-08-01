"""Pure path helpers: cloud-name sanitizing and the export-tree mirror (backupManager.paths)."""

import os

import pytest

from backup_loader import load


@pytest.fixture
def paths():
    return load('paths')


class TestSanitizeComponent:
    def test_forbidden_windows_characters_become_underscores(self, paths):
        assert paths.sanitize_component('a/b:c*d?e') == 'a_b_c_d_e'

    def test_a_clean_name_is_unchanged(self, paths):
        assert paths.sanitize_component('Example Project') == 'Example Project'

    def test_trailing_dot_and_space_are_trimmed(self, paths):
        """Windows forbids a trailing dot or space on a path component."""
        assert paths.sanitize_component('Fixture. ') == 'Fixture'

    def test_empty_or_whitespace_becomes_a_single_underscore(self, paths):
        """A name that sanitized to nothing needs a placeholder so a folder never vanishes."""
        assert paths.sanitize_component('') == '_'
        assert paths.sanitize_component('   ') == '_'

    def test_all_illegal_keeps_one_underscore_per_character(self, paths):
        """'///' stays '___', not collapsed to '_' - distinct names must stay distinct folders."""
        assert paths.sanitize_component('///') == '___'


class TestMirrorExportPath:
    def test_mirrors_hub_project_folder_document(self, paths):
        result = paths.mirror_export_path(
            r'D:\Backups', 'Example Hub', ['Example Project', 'Fixtures'], 'Bracket')
        assert result == os.path.join(
            r'D:\Backups', 'Example Hub', 'Example Project', 'Fixtures', 'Bracket.f3d')

    def test_illegal_cloud_names_are_sanitized_into_the_path(self, paths):
        result = paths.mirror_export_path(
            r'D:\Backups', 'Hub:Prod', ['A/B'], 'Part?1')
        assert result == os.path.join(r'D:\Backups', 'Hub_Prod', 'A_B', 'Part_1.f3d')

    def test_same_folder_documents_land_together(self, paths):
        """Two documents under one cloud folder must map to the same local folder (relationships kept)."""
        a = paths.mirror_export_path(r'D:\B', 'H', ['Proj', 'Sub'], 'A')
        b = paths.mirror_export_path(r'D:\B', 'H', ['Proj', 'Sub'], 'B')
        assert os.path.dirname(a) == os.path.dirname(b)

    def test_extension_is_configurable_and_normalized(self, paths):
        assert paths.mirror_export_path(r'D:\B', 'H', [], 'X', extension='.f3z').endswith('X.f3z')
        assert paths.mirror_export_path(r'D:\B', 'H', [], 'X', extension='f3d').endswith('X.f3d')

    def test_empty_folder_chain_puts_the_document_directly_under_the_hub(self, paths):
        result = paths.mirror_export_path(r'D:\B', 'H', [], 'Loose')
        assert result == os.path.join(r'D:\B', 'H', 'Loose.f3d')
