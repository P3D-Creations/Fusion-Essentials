"""Reading Fusion's crash-recovery manifest and the ._xx identity sidecar (backupManager).

The behaviour that carries the whole feature's safety is verify_target: a restore writes one
document's content where another's lives, so a wrong match destroys work. These tests pin that it
refuses on a name-only match, refuses on a lineage mismatch, and treats the two spellings of a
lineage URN as the same document.

Fixtures below are trimmed copies of the real files' shapes, including the UTF-16 encoding
declaration Fusion writes, because that declaration is exactly what makes ElementTree reject a str.
"""

import pytest

from backup_loader import load


@pytest.fixture
def ri():
    return load('recovery_index')


MANIFEST = """<?xml version="1.0" encoding="UTF-16"?>
<AutoSavedFileList>
  <ID_b1ded985be6e442e96b29466724b8949 DocHubId="examplehub" DocHubName="Example Hub"
      DocIdentifier="FusionDocType" Fusion_PID="9568"
      Name="Bracket_nc" SavedTime="20260731T205622"
      SourceFile="C:/cache/W.login/F/_Bracket_nc.d0062c53.f3d">
    <RecoveryPath>C:/cache/CrashRecovery/b1ded985be6e442e96b29466724b8949.backup</RecoveryPath>
  </ID_b1ded985be6e442e96b29466724b8949>
  <ID_aa11bb22cc33dd44ee55ff6677889900 DocHubId="examplehub" DocHubName="Example Hub"
      DocIdentifier="FusionDocType" Name="Fixture" SavedTime="20260730T101500"
      SourceFile="C:/cache/W.login/F/_Fixture.99887766.f3d">
    <RecoveryPath>C:/cache/CrashRecovery/aa11bb22cc33dd44ee55ff6677889900.backup</RecoveryPath>
  </ID_aa11bb22cc33dd44ee55ff6677889900>
</AutoSavedFileList>
"""

#: An entry Fusion left behind with no RecoveryPath - there is nothing to restore from it.
MANIFEST_WITH_EMPTY_ENTRY = """<?xml version="1.0" encoding="UTF-16"?>
<AutoSavedFileList>
  <ID_deadbeefdeadbeefdeadbeefdeadbeef Name="Ghost" SavedTime="20260101T000000"/>
  <SomethingElse Name="not a recovery record"/>
</AutoSavedFileList>
"""

SIDECAR = """<?xml version="1.0" encoding="UTF-16"?>
<MetaData Version="1.6">
  <WIPFileMetaData AssetType="FusionAssetType" DocType="FusionDocType" FileVersion="22" LocalVersion="22">
    <Name>Bracket_nc</Name>
    <FileName>Bracket_nc.f3d</FileName>
    <DesignFilePath>C:/cache/W.login/F/_Bracket_nc.d0062c53.f3d</DesignFilePath>
    <hubUrl>https://examplehub.autodesk360.com</hubUrl>
    <hubId>examplehub</hubId>
    <ProjectName>Example Project</ProjectName>
    <LineageUri>urn:adsk.wipprod:dm.lineage:AAAAAAAAAAAAAAAAAAAAAA</LineageUri>
    <VersionUri>urn:adsk.wipprod:fs.file:vf.AAAAAAAAAAAAAAAAAAAAAA?version=22</VersionUri>
    <storageUri>urn:adsk.objects:os.object:wip.dm.prod/aaaaaaaa.f3d</storageUri>
    <parentFolderUrn>urn:adsk.wipprod:fs.folder:co.BBBBBBBBBBBBBBBBBBBBBB</parentFolderUrn>
    <ProjectId>000000000000000000</ProjectId>
  </WIPFileMetaData>
</MetaData>
"""

SIDECAR_NO_LINEAGE = """<?xml version="1.0" encoding="UTF-16"?>
<MetaData Version="1.6">
  <WIPFileMetaData FileVersion="3">
    <Name>Unsaved thing</Name>
  </WIPFileMetaData>
</MetaData>
"""

LINEAGE = 'urn:adsk.wipprod:dm.lineage:AAAAAAAAAAAAAAAAAAAAAA'
VERSION_URN = 'urn:adsk.wipprod:fs.file:vf.AAAAAAAAAAAAAAAAAAAAAA?version=22'
OTHER_LINEAGE = 'urn:adsk.wipprod:dm.lineage:ZZZZZZZZZZZZZZZZZZZZZZ'


class TestDecodeXmlBytes:
    def test_decodes_utf16_with_bom(self, ri):
        assert ri.decode_xml_bytes(MANIFEST.encode('utf-16')).lstrip().startswith('<?xml')

    def test_decodes_utf8(self, ri):
        assert ri.decode_xml_bytes(b'<a>hi</a>') == '<a>hi</a>'


class TestParseManifest:
    def test_reads_every_field_of_a_record(self, ri):
        entry = ri.parse_manifest(MANIFEST)[0]
        assert entry.recovery_id == 'b1ded985be6e442e96b29466724b8949'
        assert entry.name == 'Bracket_nc'
        assert entry.source_file == 'C:/cache/W.login/F/_Bracket_nc.d0062c53.f3d'
        assert entry.recovery_path.endswith('b1ded985be6e442e96b29466724b8949.backup')
        assert entry.hub_id == 'examplehub'
        assert entry.doc_type == 'FusionDocType'
        assert entry.saved_time.year == 2026 and entry.saved_time.hour == 20

    def test_orders_newest_first(self, ri):
        assert [e.name for e in ri.parse_manifest(MANIFEST)] == ['Bracket_nc', 'Fixture']

    def test_accepts_utf16_bytes_with_an_encoding_declaration(self, ri):
        """The real file is UTF-16 AND declares it - the shape ElementTree rejects as a str."""
        assert len(ri.parse_manifest(MANIFEST.encode('utf-16'))) == 2

    def test_skips_records_with_no_recovery_path_and_non_record_elements(self, ri):
        assert ri.parse_manifest(MANIFEST_WITH_EMPTY_ENTRY) == []


class TestParseSidecar:
    def test_reads_the_identity_fields(self, ri):
        identity = ri.parse_sidecar(SIDECAR)
        assert identity.lineage_urn == LINEAGE
        assert identity.version_urn == VERSION_URN
        assert identity.parent_folder_urn.endswith('co.BBBBBBBBBBBBBBBBBBBBBB')
        assert identity.project_name == 'Example Project'
        assert identity.file_version == 22
        assert identity.local_version == 22
        assert identity.file_name == 'Bracket_nc.f3d'

    def test_returns_none_without_a_lineage_urn(self, ri):
        """No lineage means the recovery cannot be identified, so it must not be restorable."""
        assert ri.parse_sidecar(SIDECAR_NO_LINEAGE) is None


class TestLineageOf:
    def test_version_urn_and_lineage_urn_reduce_to_the_same_id(self, ri):
        assert ri.lineage_of(VERSION_URN) == ri.lineage_of(LINEAGE)

    def test_none_stays_none(self, ri):
        assert ri.lineage_of(None) is None

    def test_different_documents_do_not_collide(self, ri):
        assert ri.lineage_of(LINEAGE) != ri.lineage_of(OTHER_LINEAGE)


class TestVerifyTarget:
    def test_matching_lineage_passes(self, ri):
        verdict = ri.verify_target(ri.parse_sidecar(SIDECAR), target_lineage_urn=LINEAGE)
        assert verdict.ok
        assert ('lineage', LINEAGE, LINEAGE, True) in verdict.checks

    def test_version_urn_as_the_target_still_matches_its_lineage(self, ri):
        assert ri.verify_target(ri.parse_sidecar(SIDECAR), target_lineage_urn=VERSION_URN).ok

    def test_lineage_mismatch_is_refused_and_names_both_sides(self, ri):
        verdict = ri.verify_target(ri.parse_sidecar(SIDECAR), target_lineage_urn=OTHER_LINEAGE)
        assert not verdict.ok
        assert 'lineage mismatch' in verdict.reason
        assert LINEAGE in verdict.reason and OTHER_LINEAGE in verdict.reason

    def test_name_only_match_is_refused(self, ri):
        """Fusion permits duplicate document names, so a name match can never authorize a restore."""
        verdict = ri.verify_target(ri.parse_sidecar(SIDECAR), target_name='Bracket_nc')
        assert not verdict.ok
        assert 'no target lineage URN' in verdict.reason

    def test_matching_lineage_but_wrong_folder_is_refused(self, ri):
        verdict = ri.verify_target(
            ri.parse_sidecar(SIDECAR),
            target_lineage_urn=LINEAGE,
            target_folder_urn='urn:adsk.wipprod:fs.folder:co.SOMEWHEREELSE',
        )
        assert not verdict.ok
        assert 'parent_folder' in verdict.reason

    def test_matching_lineage_but_wrong_version_is_refused(self, ri):
        verdict = ri.verify_target(ri.parse_sidecar(SIDECAR), target_lineage_urn=LINEAGE,
                                   target_version=21)
        assert not verdict.ok
        assert 'version' in verdict.reason

    def test_all_supplied_fields_agreeing_passes_and_reports_each_check(self, ri):
        verdict = ri.verify_target(
            ri.parse_sidecar(SIDECAR),
            target_lineage_urn=LINEAGE,
            target_name='Bracket_nc',
            target_folder_urn='urn:adsk.wipprod:fs.folder:co.BBBBBBBBBBBBBBBBBBBBBB',
            target_version=22,
        )
        assert verdict.ok
        assert len(verdict.checks) == 4
        assert all(passed for _f, _e, _found, passed in verdict.checks)

    def test_missing_identity_is_refused(self, ri):
        verdict = ri.verify_target(None, target_lineage_urn=LINEAGE)
        assert not verdict.ok
        assert 'no identity' in verdict.reason
