"""A protected WFS 2.0 for sandbox-check.sh: answers only a request with the
basic sign-in it is started with (WFS_USER, WFS_PASSWORD), 401 to every
other one. It offers one feature type, ``sb:points``, of two points as
GeoJSON, and counts the requests it answered and refused (``/counts``,
without a sign-in). Standard library only; it runs in the tools image.
"""

import base64
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

TYPE_NAME = "sb:points"
POINTS = [(11.575, 48.137), (11.58, 48.14)]
EXPECTED = (
    "Basic "
    + base64.b64encode(
        f"{os.environ['WFS_USER']}:{os.environ['WFS_PASSWORD']}".encode()
    ).decode()
)
COUNTS = {"answered": 0, "refused": 0}


def capabilities(address: str) -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<wfs:WFS_Capabilities version="2.0.0" xmlns:wfs="http://www.opengis.net/wfs/2.0" xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:sb="http://example.org/sb">
  <ows:ServiceIdentification><ows:Title>Sandbox WFS</ows:Title><ows:ServiceType>WFS</ows:ServiceType><ows:ServiceTypeVersion>2.0.0</ows:ServiceTypeVersion></ows:ServiceIdentification>
  <ows:OperationsMetadata>
    <ows:Operation name="GetFeature">
      <ows:DCP><ows:HTTP><ows:Get xlink:href="{address}?"/></ows:HTTP></ows:DCP>
      <ows:Parameter name="outputFormat"><ows:AllowedValues><ows:Value>application/json</ows:Value></ows:AllowedValues></ows:Parameter>
    </ows:Operation>
    <ows:Constraint name="ImplementsResultPaging"><ows:NoValues/><ows:DefaultValue>FALSE</ows:DefaultValue></ows:Constraint>
  </ows:OperationsMetadata>
  <wfs:FeatureTypeList>
    <wfs:FeatureType><wfs:Name>{TYPE_NAME}</wfs:Name><wfs:Title>Sandbox points</wfs:Title><wfs:DefaultCRS>urn:ogc:def:crs:OGC:1.3:CRS84</wfs:DefaultCRS>
      <ows:WGS84BoundingBox><ows:LowerCorner>11.5 48.1</ows:LowerCorner><ows:UpperCorner>11.6 48.2</ows:UpperCorner></ows:WGS84BoundingBox></wfs:FeatureType>
  </wfs:FeatureTypeList>
</wfs:WFS_Capabilities>
""".encode()


def features() -> bytes:
    return json.dumps(
        {
            "type": "FeatureCollection",
            "numberMatched": len(POINTS),
            "numberReturned": len(POINTS),
            "features": [
                {
                    "type": "Feature",
                    "id": f"points.{i}",
                    "geometry": {"type": "Point", "coordinates": [x, y]},
                    "properties": {"nr": i},
                }
                for i, (x, y) in enumerate(POINTS)
            ],
        }
    ).encode()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - http.server's name
        url = urlsplit(self.path)
        if url.path == "/counts":
            self._send(200, "application/json", json.dumps(COUNTS).encode())
            return
        if self.headers.get("Authorization") != EXPECTED:
            COUNTS["refused"] += 1
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="sandbox"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        COUNTS["answered"] += 1
        query = {k.upper(): v for k, v in parse_qsl(url.query)}
        request = query.get("REQUEST", "").lower()
        if request == "getcapabilities":
            address = f"http://{self.headers.get('Host')}{url.path}"
            self._send(200, "text/xml", capabilities(address))
        elif request == "getfeature":
            self._send(200, "application/json", features())
        else:
            self._send(400, "text/plain", b"unknown request")

    def _send(self, code: int, content_type: str, body: bytes) -> None:
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
