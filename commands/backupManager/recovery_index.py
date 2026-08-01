# Copyright (c) Fusion-Essentials contributors
# Dual-licensed under the MIT and Apache-2.0 licenses; see LICENSE-MIT and LICENSE-APACHE.

"""Read Fusion's crash-recovery manifest and resolve each entry to the cloud document it came from.

Pure: parsing and matching only. No filesystem writes, no adsk, no network. Every function takes
bytes or text, so the whole identity chain is testable against fixture strings.

THE CHAIN (this is the whole point of the module)
    Fusion's API exposes nothing about recovery files, so identity has to be reconstructed from
    disk. Three files link a .backup blob to a cloud lineage:

        CrashRecovery/AutoSavedFileList.xml
            one element per live recovery, named ID_<32-hex>. Carries the document's DISPLAY NAME,
            the hub, a timestamp, a <RecoveryPath> to the .backup blob, and - the load-bearing
            attribute - SourceFile, an absolute path into the local cloud-document cache.
        W.login/F/_<Name>.<guid>.f3d
            the cached design SourceFile points at. Interesting only as an anchor for:
        W.login/F/_<Name>.<guid>.f3d._xx
            the identity sidecar: LineageUri, VersionUri, parentFolderUrn, ProjectName, FileVersion.

    Manifest -> SourceFile -> sidecar -> lineage URN. That URN is the only thing that identifies a
    Fusion document; names are NOT unique (Fusion permits two documents with the same name in the
    same folder, and this machine has several). Everything downstream keys off the URN.

WHY THE MATCH IS PARANOID
    Restoring an autosave means putting one document's content where another document's content
    lives. Getting it wrong destroys work. So verify_target() refuses on any mismatch and reports
    every field it compared, rather than returning a bare bool - the caller shows that evidence to
    the user before anything is written.

ENCODING
    Both XML files are UTF-16 with an encoding declaration. ElementTree rejects a str that carries
    an encoding declaration, so parsing goes through bytes wherever possible; decode_xml_bytes()
    handles the BOM sniffing for callers that already read the file.
"""

import re
import xml.etree.ElementTree as ET
from collections import namedtuple
from datetime import datetime

#: Manifest entries are elements named ID_<32 hex chars>; the element NAME is the recovery id.
_ID_ELEMENT = re.compile(r'^ID_([0-9a-fA-F]{8,})$')

#: Fusion writes SavedTime as a compact basic-format timestamp, local time, no zone.
_SAVED_TIME_FORMAT = '%Y%m%dT%H%M%S'

_XML_DECLARATION = re.compile(r'^\s*<\?xml[^>]*\?>')


RecoveryEntry = namedtuple(
    'RecoveryEntry',
    'recovery_id name saved_time source_file recovery_path hub_id hub_name doc_type',
)
RecoveryEntry.__doc__ = """One live entry in Fusion's crash-recovery manifest.

recovery_id    the 32-hex id, taken from the element NAME (ID_<hex>)
name           the document's display name at the time of the autosave
saved_time     datetime parsed from SavedTime, or None if it was missing/unparseable
source_file    absolute path to the cached design this autosave belongs to (the identity anchor)
recovery_path  absolute path to the .backup blob holding the autosaved content
hub_id         e.g. 'examplehub'
hub_name       e.g. 'Example Hub'
doc_type       DocIdentifier, e.g. 'FusionDocType'
"""


DocumentIdentity = namedtuple(
    'DocumentIdentity',
    'name file_name lineage_urn version_urn storage_urn parent_folder_urn '
    'project_name project_id hub_id hub_url file_version local_version design_file_path',
)
DocumentIdentity.__doc__ = """Cloud identity of a cached design, read from its ._xx sidecar.

lineage_urn is THE identifier - stable across versions, and what doc_open / data_get key off.
version_urn names one specific version. Any field may be None when the sidecar omitted it.
"""


MatchVerdict = namedtuple('MatchVerdict', 'ok reason checks')
MatchVerdict.__doc__ = """Result of confirming a recovery file really belongs to an intended target.

ok      whether every check that could be made passed
reason  one line naming the first failure, or why the verdict is trustworthy
checks  list of (field, expected, found, passed) - shown to the user as the evidence
"""


def decode_xml_bytes(data: bytes) -> str:
    """Decode Fusion Options/sidecar XML to text, honoring the UTF-16 BOM these files carry.

    Fusion writes UTF-16 with a BOM. Falls back to UTF-8 (then latin-1) so a file that turns out to
    be something else is still readable rather than raising mid-snapshot.
    """
    if data[:2] in (b'\xff\xfe', b'\xfe\xff'):
        return data.decode('utf-16')
    if data[:3] == b'\xef\xbb\xbf':
        return data.decode('utf-8-sig')
    for encoding in ('utf-8', 'utf-16', 'latin-1'):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode('utf-8', errors='replace')


def _to_element(data):
    """Parse bytes or text into an Element, tolerating an encoding declaration on a str.

    ElementTree raises on a str whose XML declaration names an encoding, which is exactly the shape
    Fusion writes; stripping the declaration is safe because the str is already decoded.
    """
    if isinstance(data, bytes):
        return ET.fromstring(data)
    return ET.fromstring(_XML_DECLARATION.sub('', data, count=1).lstrip())


def parse_manifest(data) -> list:
    """Parse AutoSavedFileList.xml into RecoveryEntry records, newest first.

    Accepts bytes or text. Skips any child element that is not an ID_<hex> record, and any record
    missing a RecoveryPath - an entry with nothing to restore is not a recovery. Fusion leaves the
    whitespace of deleted entries behind, so a mostly-blank file with one record is normal.
    """
    root = _to_element(data)
    entries = []
    for child in root:
        match = _ID_ELEMENT.match(child.tag or '')
        if not match:
            continue
        recovery_path = _child_text(child, 'RecoveryPath')
        if not recovery_path:
            continue
        entries.append(RecoveryEntry(
            recovery_id=match.group(1),
            name=child.get('Name') or '',
            saved_time=parse_saved_time(child.get('SavedTime')),
            source_file=child.get('SourceFile') or '',
            recovery_path=recovery_path,
            hub_id=child.get('DocHubId') or '',
            hub_name=child.get('DocHubName') or '',
            doc_type=child.get('DocIdentifier') or '',
        ))
    # Undated entries sort last rather than crashing the comparison.
    entries.sort(key=lambda e: (e.saved_time is not None, e.saved_time or datetime.min), reverse=True)
    return entries


def parse_saved_time(raw):
    """Parse a manifest SavedTime ('20260731T205622') to a datetime, or None if absent/malformed."""
    if not raw:
        return None
    try:
        return datetime.strptime(raw.strip(), _SAVED_TIME_FORMAT)
    except (ValueError, AttributeError):
        return None


def parse_sidecar(data):
    """Parse a ._xx identity sidecar into a DocumentIdentity, or None if it carries no lineage URN.

    A sidecar without a LineageUri cannot identify anything, and a recovery that cannot be
    identified must not be restorable - returning None here is what makes that refusal automatic
    instead of a judgement call at the call site.
    """
    root = _to_element(data)
    attributes, texts = {}, {}
    for element in root.iter():
        # Sidecars nest the interesting fields one or two levels down and never repeat a name with a
        # different meaning, so a flat name->value map is unambiguous here. Both spellings must be
        # read: FileVersion and LocalVersion are ATTRIBUTES of WIPFileMetaData, while LineageUri and
        # the rest are child ELEMENTS - collecting only one of the two silently loses half the file.
        for name, value in element.attrib.items():
            if value and value.strip():
                attributes.setdefault(name, value.strip())
        if element.tag and element.text and element.text.strip():
            texts.setdefault(element.tag, element.text.strip())

    # An element's text wins over a same-named attribute; the elements carry the identity fields.
    values = dict(attributes)
    values.update(texts)

    lineage = values.get('LineageUri')
    if not lineage:
        return None

    return DocumentIdentity(
        name=values.get('Name'),
        file_name=values.get('FileName'),
        lineage_urn=lineage,
        version_urn=values.get('VersionUri'),
        storage_urn=values.get('storageUri'),
        parent_folder_urn=values.get('parentFolderUrn'),
        project_name=values.get('ProjectName'),
        project_id=values.get('ProjectId'),
        hub_id=values.get('hubId'),
        hub_url=values.get('hubUrl'),
        file_version=_as_int(values.get('FileVersion')),
        local_version=_as_int(values.get('LocalVersion')),
        design_file_path=values.get('DesignFilePath'),
    )


def lineage_of(urn):
    """Reduce a version URN to its lineage id so the two forms compare equal.

    'urn:adsk.wipprod:fs.file:vf.ABC?version=22' and 'urn:adsk.wipprod:dm.lineage:ABC' both name
    lineage 'ABC'. Fusion hands back whichever form suits the call, so comparing raw strings would
    report a mismatch between two names for the same document.
    """
    if not urn:
        return None
    text = str(urn).split('?', 1)[0]
    tail = text.rsplit(':', 1)[-1]
    if '.' in tail:
        tail = tail.rsplit('.', 1)[-1]
    return tail or None


def verify_target(identity, target_lineage_urn=None, target_name=None,
                  target_folder_urn=None, target_version=None) -> MatchVerdict:
    """Confirm a recovery file's identity really is the document the user intends to restore onto.

    Every supplied target is compared and reported; targets left as None are simply not checked (and
    are not counted as passes). The verdict is REFUSED unless a lineage URN was supplied and matched
    - a name-only agreement is never sufficient, because Fusion permits duplicate document names and
    this is the check standing between a restore and destroying an unrelated file.
    """
    checks = []

    def record(field, expected, found):
        if expected is None:
            return None
        passed = lineage_of(expected) == lineage_of(found) if field == 'lineage' else expected == found
        checks.append((field, expected, found, passed))
        return passed

    lineage_ok = record('lineage', target_lineage_urn, identity.lineage_urn if identity else None)
    record('name', target_name, identity.name if identity else None)
    record('parent_folder', target_folder_urn, identity.parent_folder_urn if identity else None)
    record('version', target_version, identity.file_version if identity else None)

    if identity is None:
        return MatchVerdict(False, 'no identity could be read for this recovery file', checks)
    if lineage_ok is None:
        return MatchVerdict(
            False,
            'refused: no target lineage URN was given to compare against - a name match alone '
            'cannot identify a Fusion document',
            checks,
        )
    if not lineage_ok:
        return MatchVerdict(
            False,
            f'refused: lineage mismatch - recovery belongs to {identity.lineage_urn!r}, '
            f'target is {target_lineage_urn!r}',
            checks,
        )

    failed = [name for name, _e, _f, passed in checks if not passed]
    if failed:
        return MatchVerdict(
            False,
            'refused: lineage matches but ' + ', '.join(failed) + ' does not - '
            'confirm this is the intended document before restoring',
            checks,
        )
    return MatchVerdict(True, 'lineage URN matches and every supplied field agrees', checks)


def _child_text(element, tag):
    found = element.find(tag)
    if found is None or found.text is None:
        return ''
    return found.text.strip()


def _as_int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None
