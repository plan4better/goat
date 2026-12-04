"""Saved connections to external map services (WMS, WMTS, WFS, XYZ, COG,
OGC API Tiles, vector tiles) and OGC services entries, which group the
services of one server.

This file imports nothing on purpose. Core runs on a slim image with plain
goatlib and may import only the modules here that need nothing beyond the
standard library and goatlib's base dependencies: ``address`` and ``guard``
(standard library), ``model``, ``resources``, ``base`` and ``schedule``
(pydantic), ``refresh`` (standard library at import). The modules that need
the ``connections`` extra (``httpx``, ``defusedxml``) import it inside their
functions (``documents.parse_xml``, ``refresh.classify_failure``) and must
never be loaded by a package import.
"""
