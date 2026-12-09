"""The check every service document passes before anything parses it."""

import codecs
import time

import pytest
from goatlib.connections.documents import (
    DOCUMENT_MAX_BYTES,
    DocumentRefused,
    check_document,
    declared_namespaces,
    parse_xml,
)
from goatlib.connections.model import ServiceRefused

from .timing import within

pytestmark = pytest.mark.unit

WMS_111 = (
    b'<?xml version="1.0"?>'
    b'<!DOCTYPE WMT_MS_Capabilities SYSTEM "https://schemas.example.org/wms/1.1.1/capabilities_1_1_1.dtd">'
    b'<WMT_MS_Capabilities version="1.1.1"/>'
)


def test_document_cap() -> None:
    assert DOCUMENT_MAX_BYTES == 20 * 2**20


def test_plain_document_unchanged() -> None:
    body = b'<?xml version="1.0"?><x a="1"><y>&amp;</y></x>'
    assert check_document(body) == body


def test_dtd_subset_refused() -> None:
    with pytest.raises(DocumentRefused, match="dtd_subset"):
        check_document(b'<?xml version="1.0"?><!DOCTYPE x [<x/>]><x/>')


def test_entity_refused() -> None:
    with pytest.raises(DocumentRefused, match="entity"):
        check_document(b'<!DOCTYPE x [<!ENTITY e SYSTEM "local.txt">]><x>&e;</x>')


def test_refusal_carries_its_reason() -> None:
    with pytest.raises(DocumentRefused) as caught:
        check_document(b"<!DOCTYPE x [<x/>]><x/>")
    assert caught.value.reason == "dtd_subset"
    assert isinstance(caught.value, ValueError)


def test_any_case_refused() -> None:
    with pytest.raises(DocumentRefused, match="entity"):
        check_document(b'<x><!-- <!entity e "v"> --></x>')
    with pytest.raises(DocumentRefused, match="dtd_subset"):
        check_document(b"<!doctype x [<x>]><x/>")


def test_external_doctype_removed() -> None:
    out = check_document(WMS_111)
    assert b"DOCTYPE" not in out and b"WMT_MS_Capabilities" in out


def test_external_doctype_with_public_id_removed() -> None:
    body = b"<!DOCTYPE x PUBLIC \"-//Example//DTD X//EN\" 'https://schemas.example.org/x.dtd'>\n<x/>"
    assert check_document(body) == b"\n<x/>"


def test_quoted_bracket_or_angle_does_not_end_the_declaration() -> None:
    # A literal holding "[" is no internal subset, one holding ">" does not end it.
    body = b'<!DOCTYPE x SYSTEM "https://schemas.example.org/a[1]>b.dtd"><x/>'
    assert check_document(body) == b"<x/>"


def test_unclosed_doctype_refused() -> None:
    with pytest.raises(DocumentRefused, match="dtd_subset"):
        check_document(b'<!DOCTYPE x SYSTEM "a.dtd" <x/>')
    with pytest.raises(DocumentRefused, match="dtd_subset"):
        check_document(b'<!DOCTYPE x SYSTEM "a.dtd')


def test_declaration_formed_by_the_cut_refused() -> None:
    # Cutting the inner DOCTYPE joins the text around it into a new declaration.
    with pytest.raises(DocumentRefused, match="dtd_subset"):
        check_document(
            b'<!DOC<!DOCTYPE a SYSTEM "a.dtd">TYPE x [<!ELEMENT x ANY>]><x/>'
        )
    with pytest.raises(DocumentRefused, match="entity"):
        check_document(b'<x><!EN<!DOCTYPE a SYSTEM "a.dtd">TITY e "v"></x>')


def test_many_unclosed_doctypes_answer_quickly() -> None:
    # Each scan stops at the next "<", so the check stays linear in the size;
    # a pattern that backtracks grows with the square of the input or worse.
    started = time.perf_counter()
    with pytest.raises(DocumentRefused, match="dtd_subset"):
        check_document(b"<!DOCTYPE " * 200_000)
    with pytest.raises(DocumentRefused, match="dtd_subset"):
        check_document(b'<!DOCTYPE x SYSTEM "' * 200_000)
    assert time.perf_counter() - started < within(2)


# Internal subsets: GeoServer and MapServer declare their vendor elements in
# one. Declarations other than ENTITY are harmless and cut with the DOCTYPE.

GEOSERVER_111 = (
    b'<?xml version="1.0" encoding="UTF-8"?>\n'
    b'<!DOCTYPE WMT_MS_Capabilities SYSTEM "https://geo.example.org/geoserver/schemas/wms/1.1.1/WMS_MS_Capabilities.dtd"[\n'
    b"<!ELEMENT VendorSpecificCapabilities (TileSet*) >\n"
    b"<!ELEMENT TileSet (SRS,BoundingBox?,Resolutions,Width,Height,Format,Layers*,Styles*) >\n"
    b"<!ELEMENT Resolutions (#PCDATA) >\n"
    b"<!ELEMENT Width (#PCDATA) >\n"
    b"<!ELEMENT Height (#PCDATA) >\n"
    b"<!ELEMENT Layers (#PCDATA) >\n"
    b"<!ELEMENT Styles (#PCDATA) >]>\n"
    b'<WMT_MS_Capabilities version="1.1.1" updateSequence="7"/>'
)

MAPSERVER_111 = (
    b'<?xml version="1.0" encoding="UTF-8" standalone="no" ?>\n'
    b'<!DOCTYPE WMT_MS_Capabilities SYSTEM "http://schemas.opengis.net/wms/1.1.1/WMS_MS_Capabilities.dtd"\n'
    b" [\n"
    b" <!ELEMENT VendorSpecificCapabilities EMPTY>\n"
    b" ]>  <!-- end of DOCTYPE declaration -->\n"
    b'<WMT_MS_Capabilities version="1.1.1"/>'
)


def test_geoserver_subset_cut() -> None:
    out = check_document(GEOSERVER_111)
    assert b"DOCTYPE" not in out and b"ELEMENT" not in out
    assert out.endswith(b'\n<WMT_MS_Capabilities version="1.1.1" updateSequence="7"/>')
    assert parse_xml(GEOSERVER_111).get("version") == "1.1.1"


def test_mapserver_subset_cut() -> None:
    out = check_document(MAPSERVER_111)
    # The comment after the declaration stays; it names the DOCTYPE in words.
    assert b"<!DOCTYPE" not in out and b"VendorSpecificCapabilities" not in out
    assert parse_xml(MAPSERVER_111).get("version") == "1.1.1"


def test_subset_markup_declarations_cut() -> None:
    # A quoted default may hold "]>" or ">"; comments, processing instructions
    # and parameter entity references are markup too.
    body = (
        b'<!DOCTYPE x SYSTEM "x.dtd" [\n'
        b"  <!ATTLIST x a CDATA \"]>\" b CDATA ']>' c (y|z) #IMPLIED>\n"
        b'  <!NOTATION n SYSTEM "n.txt">\n'
        b"  <!-- a > comment ]> -->\n"
        b"  <?pi data > ]> ?>\n"
        b"  %pe;\n"
        b"]><x/>"
    )
    assert check_document(body) == b"<x/>"
    assert parse_xml(body).tag == "x"
    assert check_document(b"<!DOCTYPE x [ ]><x/>") == b"<x/>"


def test_subset_with_entity_refused() -> None:
    for body in (
        b'<!DOCTYPE x [<!ELEMENT x ANY><!ENTITY e "v">]><x/>',
        b'<!DOCTYPE x [<!ENTITY % p "v"> %p;]><x/>',
    ):
        with pytest.raises(DocumentRefused, match="entity"):
            check_document(body)


def test_subset_with_other_content_refused() -> None:
    for body in (
        b"<!DOCTYPE x [<x/>]><x/>",
        b"<!DOCTYPE x [text]><x/>",
        b"<!DOCTYPE x [<!ELEMENT x ANY> junk]><x/>",
        b"<!DOCTYPE x [<!DOCTYPE y>]><x/>",
        b"<!DOCTYPE x [<!ELEMENTS x ANY>]><x/>",
        b'<!DOCTYPE x [<!ATTLIST x a CDATA "<">]><x/>',
    ):
        with pytest.raises(DocumentRefused, match="dtd_subset"):
            check_document(body)


def test_unclosed_subset_refused() -> None:
    for body in (
        b"<!DOCTYPE x [<!ELEMENT x ANY><x/>",
        b"<!DOCTYPE x [<!ELEMENT x ANY>]<x/>",
        b'<!DOCTYPE x [<!ATTLIST x a CDATA "]><x/>',
        b"<!DOCTYPE x [<!-- never closed ]><x/>",
        b"<!DOCTYPE x [<?pi never closed ]><x/>",
        b"<!DOCTYPE x [",
    ):
        with pytest.raises(DocumentRefused, match="dtd_subset"):
            check_document(body)


def test_declaration_formed_by_cutting_a_subset_refused() -> None:
    with pytest.raises(DocumentRefused, match="dtd_subset"):
        check_document(b"<!DOC<!DOCTYPE a [<!ELEMENT a ANY>]>TYPE x [<x/>]><x/>")
    with pytest.raises(DocumentRefused, match="entity"):
        check_document(b'<x><!EN<!DOCTYPE a [<!ELEMENT a ANY>]>TITY e "v"></x>')


def test_many_unclosed_subsets_answer_quickly() -> None:
    started = time.perf_counter()
    for body in (
        b"<!DOCTYPE x [<!ELEMENT a b>" * 200_000,
        b'<!DOCTYPE x [<!ATTLIST a b CDATA "' * 200_000,
        b"<!DOCTYPE x [<!--" * 200_000,
        b"<!DOCTYPE x [<?pi " * 200_000,
        b"<!DOCTYPE x [ %pe; " * 200_000,
    ):
        with pytest.raises(DocumentRefused, match="dtd_subset"):
            check_document(body)
    assert time.perf_counter() - started < within(2)


def test_size_cap() -> None:
    with pytest.raises(DocumentRefused, match="too_large"):
        check_document(b"<x>" + b" " * (50 * 2**20) + b"</x>")


def test_size_cap_checked_first() -> None:
    with pytest.raises(DocumentRefused, match="too_large"):
        check_document(b'<!DOCTYPE x [<!ENTITY e "v">]><x>&e;</x>', max_bytes=10)
    assert check_document(b"<x/>", max_bytes=4) == b"<x/>"


def test_parse_xml() -> None:
    root = parse_xml(
        b'<?xml version="1.0"?><a xmlns="http://www.opengis.net/wms"><b>1</b></a>'
    )
    assert root.tag == "{http://www.opengis.net/wms}a"
    assert root.findtext("{*}b") == "1"


def test_parse_xml_reads_wms_111() -> None:
    assert parse_xml(WMS_111).get("version") == "1.1.1"


def test_parse_xml_runs_the_check() -> None:
    with pytest.raises(DocumentRefused, match="dtd_subset"):
        parse_xml(b"<!DOCTYPE x [<x/>]><x/>")
    with pytest.raises(DocumentRefused, match="too_large"):
        parse_xml(b"<x>" + b" " * DOCUMENT_MAX_BYTES + b"</x>")


# UTF-16 writes no markup in ASCII bytes, so the byte search finds no DOCTYPE
# in it and cuts nothing: the parser refuses what reaches it.

UTF16_DECLARATION = '<?xml version="1.0" encoding="UTF-16"?>'
UTF16_FORMS = ["le-bom", "be-bom", "le"]


def utf16(text: str, form: str) -> bytes:
    """The text in UTF-16: little or big endian after its byte order mark, or
    little endian without one (the parser reads the order from the first
    ``<``)."""
    if form == "le-bom":
        return codecs.BOM_UTF16_LE + text.encode("utf-16-le")
    if form == "be-bom":
        return codecs.BOM_UTF16_BE + text.encode("utf-16-be")
    return text.encode("utf-16-le")


@pytest.mark.parametrize("form", UTF16_FORMS)
@pytest.mark.parametrize(
    "subset",
    ['<!ATTLIST x a CDATA "v">', "<!ELEMENT x ANY>"],
    ids=["attlist", "element"],
)
def test_parse_xml_refuses_subsets_the_byte_check_cannot_see(
    form: str, subset: str
) -> None:
    # Refused before anything declared in the subset is read: an ATTLIST
    # default would be copied into every element it names.
    body = utf16(f"{UTF16_DECLARATION}<!DOCTYPE r [{subset}]><r><x/></r>", form)
    assert check_document(body) == body
    with pytest.raises(DocumentRefused, match="dtd_subset"):
        parse_xml(body)


@pytest.mark.parametrize("form", UTF16_FORMS)
def test_parse_xml_refuses_entities_the_byte_check_cannot_see(form: str) -> None:
    # The parser meets the subset before the declaration in it.
    body = utf16(f'{UTF16_DECLARATION}<!DOCTYPE x [<!ENTITY e "v">]><x>&e;</x>', form)
    with pytest.raises(DocumentRefused, match="dtd_subset"):
        parse_xml(body)


@pytest.mark.parametrize("form", UTF16_FORMS)
def test_parse_xml_reads_utf16(form: str) -> None:
    external = utf16(
        f'{UTF16_DECLARATION}<!DOCTYPE r SYSTEM "https://schemas.example.org/r.dtd">'
        '<r><x a="1"/></r>',
        form,
    )
    root = parse_xml(external)
    assert (root.tag, root[0].attrib) == ("r", {"a": "1"})
    assert parse_xml(utf16(f"{UTF16_DECLARATION}<r>Köln</r>", form)).text == "Köln"


@pytest.mark.parametrize(
    "body",
    [
        b"<html><body>Not a capabilities document",
        b"plain text",
        b"",
        b"<x>&undefined;</x>",
        b'<?xml version="1.0" encoding="nonexistent-enc"?><x/>',
        b'<?xml version="1.0" encoding="shift_jis"?><x/>',
    ],
    ids=[
        "unclosed-html",
        "text",
        "empty",
        "undefined-entity",
        "unknown-encoding",
        "multi-byte-encoding",
    ],
)
def test_parse_error_is_unrecognised(body: bytes) -> None:
    with pytest.raises(ServiceRefused, match="unrecognised"):
        parse_xml(body)


# declared_namespaces: the declarations ElementTree drops from the tree, read
# from the parser's events with the parser parse_xml uses.

NAMESPACED = (
    b'<r xmlns:a="http://example.org/a">'
    b'<x xmlns:a="http://example.org/other" xmlns:b="http://example.org/b"/></r>'
)


def test_declared_namespaces_first_declaration_wins() -> None:
    assert declared_namespaces(NAMESPACED, {"a", "b"}) == {
        "a": "http://example.org/a",
        "b": "http://example.org/b",
    }
    assert declared_namespaces(NAMESPACED, {"a"}) == {"a": "http://example.org/a"}
    assert declared_namespaces(NAMESPACED, {"c"}) == {}


@pytest.mark.parametrize("form", UTF16_FORMS)
@pytest.mark.parametrize(
    "subset",
    ['<!ATTLIST r a CDATA "v">', "<!ELEMENT r ANY>"],
    ids=["attlist", "element"],
)
def test_declared_namespaces_refuse_subsets_on_their_own(
    form: str, subset: str
) -> None:
    # No parse_xml before: the reader's own parser refuses the subset the
    # byte check cannot see.
    body = utf16(
        f'{UTF16_DECLARATION}<!DOCTYPE r [{subset}]><r xmlns:a="http://example.org/a"/>',
        form,
    )
    assert check_document(body) == body
    with pytest.raises(DocumentRefused, match="dtd_subset"):
        declared_namespaces(body, {"a"})


def test_declared_namespaces_refused_and_unrecognised_as_parse_xml() -> None:
    with pytest.raises(DocumentRefused, match="entity"):
        declared_namespaces(b'<!DOCTYPE r [<!ENTITY e "v">]><r/>', {"a"})
    with pytest.raises(DocumentRefused, match="too_large"):
        declared_namespaces(b"<r>" + b" " * DOCUMENT_MAX_BYTES + b"</r>", {"a"})
    # The parser's own refusal of an entity the byte check cannot see.
    body = utf16(f'{UTF16_DECLARATION}<r xmlns:a="http://example.org/a">&e;</r>', "le")
    with pytest.raises(ServiceRefused, match="unrecognised"):
        declared_namespaces(body, {"b"})
    for broken in (b"<r xmlns:a='http://example.org/a'>", b"plain text"):
        with pytest.raises(ServiceRefused, match="unrecognised"):
            declared_namespaces(broken, {"b"})
