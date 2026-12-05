"""The check every service document passes before anything parses it.

Capabilities documents come from addresses users type in, or through a browser
that fetched them, so a document can be large or declare what a parser would
expand or fetch. ``check_document`` refuses a document over the size cap, any
entity declaration and any DOCTYPE whose internal subset holds anything but
element, attribute list and notation declarations, comments, processing
instructions, whitespace and parameter entity references, all on the raw
bytes. A DOCTYPE that passes is cut out whole, external identifier and subset
alike: WMS 1.1.1 documents carry an external one by specification, and
GeoServer and MapServer add a subset declaring their vendor elements. Keywords
match in any case (a lower-case one is cut like the rest).

The byte search reads markup only in encodings that write it in ASCII bytes
(UTF-8, Latin-1 and the like). In any other (UTF-16, for one) it finds no
DOCTYPE and cuts nothing, so the parser refuses any internal subset that
reaches it, before a declaration in it is read. Either way nothing a subset
declares reaches what a parse reads, in any encoding: the default attribute
values of an ``ATTLIST`` are lost with the cut. defusedxml refuses entities
and external references once more.

Every parse here runs ``check_document`` and then the one parser
``_xml_parser`` builds, for a tree (``parse_xml``) and a stream of events
(``declared_namespaces``) alike, so none depends on another running first.
JSON documents (OGC API) pass the same size cap and nothing else of it
(``parse_json``): a JSON text may hold ``<!ENTITY`` as plain text, and
``json`` expands nothing. Other modules parse documents only through these
three.

defusedxml belongs to goatlib's ``connections`` extra, which core does not
install, so it is imported inside the functions that parse only.
"""

import io
import json
import re
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from typing import Any, Literal
from xml.etree.ElementTree import Element, ParseError, TreeBuilder, XMLParser

from goatlib.connections.model import FailureReason, FetchedDocument, ServiceRefused

DOCUMENT_MAX_BYTES = 20 * 2**20

_Reason = Literal["too_large", "dtd_subset", "entity"]

_ENTITY = re.compile(rb"<!entity", re.IGNORECASE)
_DOCTYPE_OPEN = re.compile(rb"<!doctype", re.IGNORECASE)
# A DOCTYPE: its external part, then either ">" (group 1) or an internal subset
# of harmless markup closed by "]" and ">" (group 2). Neither group matching
# means a subset with anything else in it, or a DOCTYPE that never closes.
# Quoted literals are skipped whole, so a ">", "[" or "]>" inside one counts
# for nothing. No literal may hold a "<" (XML attribute values cannot), so a
# scan crosses a "<" only where a declaration, comment or processing
# instruction starts; the possessive quantifiers never backtrack, so the check
# stays linear in the size of the document.
_LITERALS = rb"""(?:[^"'<>]++|"[^"<]*+"|'[^'<]*+')*+"""
_SUBSET_PART = (
    rb"\s++"
    rb"|%[\w.:-]++;"
    rb"|<!(?:element|attlist|notation)(?![\w.:-])" + _LITERALS + rb">"
    rb"|<!--(?:[^-]++|-(?!-))*+-->"
    rb"|<\?(?:[^?]++|\?(?!>))*+\?>"
)
_DOCTYPE = re.compile(
    rb"""<!doctype(?:[^"'<>\[]++|"[^"<]*+"|'[^'<]*+')*+"""
    rb"(?:(>)|\[(?:" + _SUBSET_PART + rb")*+\]\s*+(>))?",
    re.IGNORECASE | re.DOTALL,
)


class DocumentRefused(ValueError):  # noqa: N818
    """A document refused: over the size cap, with an entity declaration, or
    with a DOCTYPE whose internal subset holds more than harmless markup, all
    before parsing, as far as the raw bytes can be read. In an encoding they
    cannot (UTF-16), the parser refuses any internal subset as
    ``dtd_subset``. An adapter also raises ``too_large`` for a parsed document
    that describes more than it reads (the WMS layer and size caps)."""

    def __init__(self, reason: _Reason) -> None:
        super().__init__(reason)
        self.reason: _Reason = reason


def _cut_doctype(match: re.Match[bytes]) -> bytes:
    if match.group(1) is None and match.group(2) is None:
        raise DocumentRefused("dtd_subset")
    return b""


def check_document(body: bytes, *, max_bytes: int = DOCUMENT_MAX_BYTES) -> bytes:
    """The document without its DOCTYPE, or ``DocumentRefused``.

    The size is checked first, then ``<!ENTITY`` anywhere, then every
    ``<!DOCTYPE``, all case-insensitive. A cut that joins the text around it
    into a new declaration is refused too. A document whose encoding writes
    markup in other than ASCII bytes (UTF-16) passes the search unchanged;
    the parser every parse here uses (``_xml_parser``) refuses its internal
    subset.
    """
    if len(body) > max_bytes:
        raise DocumentRefused("too_large")
    if _ENTITY.search(body):
        raise DocumentRefused("entity")
    if not _DOCTYPE_OPEN.search(body):
        return body
    body = _DOCTYPE.sub(_cut_doctype, body)
    if _ENTITY.search(body):
        raise DocumentRefused("entity")
    if _DOCTYPE_OPEN.search(body):
        raise DocumentRefused("dtd_subset")
    return body


def _refuse_internal_subset(
    name: str | None,
    system_id: str | None,
    public_id: str | None,
    has_internal_subset: bool,
) -> None:
    """The parser's DOCTYPE handler: every subset ``check_document`` can read
    is cut before parsing, so one that reaches the parser is in an encoding
    the byte search cannot read. expat calls this at the subset's ``[``,
    before any declaration in it."""
    if has_internal_subset:
        raise DocumentRefused("dtd_subset")


def _xml_parser() -> XMLParser:
    """The parser every document is read with: defusedxml's, refusing entity
    declarations and external references, with ``_refuse_internal_subset``
    as its DOCTYPE handler. Its target builds the tree ``parse_xml`` returns;
    an ``iterparse`` given it reports its events.

    Fed only ``check_document``'s output, inside ``_refusals``.
    """
    from defusedxml.ElementTree import DefusedXMLParser

    # What defusedxml's fromstring and iterparse build, plus the DOCTYPE
    # handler.
    parser: XMLParser = DefusedXMLParser(
        target=TreeBuilder(),
        forbid_dtd=False,
        forbid_entities=True,
        forbid_external=True,
    )
    parser.parser.StartDoctypeDeclHandler = _refuse_internal_subset
    return parser


@contextmanager
def _refusals() -> Iterator[None]:
    """What a parse raises, as every parse here refuses it: ``DocumentRefused``
    as it is, defusedxml's refusals as ``DocumentRefused("entity")``, and
    anything that says the document is no XML as
    ``ServiceRefused("unrecognised")``."""
    from defusedxml import EntitiesForbidden, ExternalReferenceForbidden

    try:
        yield
    except DocumentRefused:
        raise
    except (EntitiesForbidden, ExternalReferenceForbidden) as exc:
        raise DocumentRefused("entity") from exc
    # After the clauses above: DocumentRefused and defusedxml's refusals are
    # ValueErrors too. An unknown declared encoding raises LookupError, a
    # multi-byte one ValueError.
    except (ParseError, ValueError, LookupError) as exc:
        raise ServiceRefused("unrecognised") from exc


def parse_xml(body: bytes) -> Element:
    """The document's root element, after ``check_document``.

    ``DocumentRefused("dtd_subset")`` for an internal subset the byte check
    could not read (UTF-16), ``DocumentRefused("entity")`` for what defusedxml
    refuses, ``ServiceRefused("unrecognised")`` for a document that is not XML
    or declares an encoding the parser cannot read.
    """
    checked = check_document(body)
    parser = _xml_parser()
    with _refusals():
        parser.feed(checked)
        root: Element = parser.close()
    return root


def declared_namespaces(body: bytes, prefixes: Collection[str]) -> dict[str, str]:
    """Prefix to URI of the namespaces the document declares for these
    prefixes, the first declaration of a prefix winning.

    ElementTree drops the declarations from the tree it builds, so they are
    read from the parser's events, with the parser ``parse_xml`` uses,
    whether or not ``parse_xml`` read the same bytes before. Reading stops
    at the last declaration needed, so what may come after it (a broken end,
    an undefined entity reference) is not necessarily refused. Everything
    refused before the root element (the size, a DOCTYPE with an internal
    subset, an entity declaration) is refused as ``parse_xml`` refuses it,
    and so is anything up to that declaration.
    """
    checked = check_document(body)
    from defusedxml.ElementTree import iterparse

    found: dict[str, str] = {}
    with _refusals():
        # The events come while the document is read, refusals with them.
        events = iterparse(
            io.BytesIO(checked), events=("start-ns",), parser=_xml_parser()
        )
        for _event, (prefix, uri) in events:
            if prefix in prefixes:
                found.setdefault(prefix, uri)
                if len(found) == len(prefixes):
                    break
    return found


def parse_json(body: bytes) -> Any:
    """The JSON document's value, after ``check_document``'s size cap
    (``DocumentRefused("too_large")``). ``ServiceRefused("unrecognised")``
    for a document that is not JSON (an HTML page answering ``f=json``),
    nested deeper than the parser's recursion allows included.
    """
    if len(body) > DOCUMENT_MAX_BYTES:
        raise DocumentRefused("too_large")
    try:
        return json.loads(body)
    except (ValueError, RecursionError) as exc:
        raise ServiceRefused("unrecognised") from exc


def fetch_refusal(document: FetchedDocument | None) -> ServiceRefused | None:
    """The refusal a fetch ended in, before any body is read; None for a
    document answered with a body and a status below 400.
    ``refused_address`` for an address the guard refused, ``refused_sign_in``
    for 401 and 403, ``unreachable`` for a document not fetched, a network
    failure, a timeout, any other status of 400 or more or no body at all;
    with the status, if any. The one rule for every kind's first document
    (``inspect``'s capabilities path and the adapters that name their own
    documents), so the web asks for the sign-in again on the same answers."""
    if document is None:
        return ServiceRefused("unreachable")
    status = document.status
    if document.failure == "refused":
        return ServiceRefused("refused_address", upstream_status=status)
    if document.failure is not None:
        return ServiceRefused("unreachable", upstream_status=status)
    if status is not None and status >= 400:
        reason: FailureReason = (
            "refused_sign_in" if status in (401, 403) else "unreachable"
        )
        return ServiceRefused(reason, upstream_status=status)
    if document.body is None:
        return ServiceRefused("unreachable", upstream_status=status)
    return None
