"""Filling the gateway's upstream tile templates for one z/x/y tile."""

from goatlib.connections.address import one_subdomain

from geoapi.services.gateway_templates import HALF, fill_template, tile_bbox_3857


def test_bbox_z0() -> None:
    assert tile_bbox_3857(0, 0, 0) == (-HALF, -HALF, HALF, HALF)


def test_bbox_z1_top_right() -> None:
    assert tile_bbox_3857(1, 1, 0) == (0.0, 0.0, HALF, HALF)


def test_bbox_z1_bottom_left() -> None:
    assert tile_bbox_3857(1, 0, 1) == (-HALF, -HALF, 0.0, 0.0)


def test_fill_xyz() -> None:
    assert (
        fill_template("https://t.example.org/{z}/{x}/{y}.png", 5, 17, 11)
        == "https://t.example.org/5/17/11.png"
    )


def test_fill_tms() -> None:
    assert (
        fill_template("https://t.example.org/{z}/{x}/{-y}.png", 2, 1, 0)
        == "https://t.example.org/2/1/3.png"
    )


def test_fill_wms_bbox() -> None:
    url = fill_template(
        "https://geo.example.org/wms?bbox={bbox-epsg-3857}&WIDTH=256", 1, 1, 0
    )
    assert (
        url == f"https://geo.example.org/wms?bbox=0.0,0.0,{HALF!r},{HALF!r}&WIDTH=256"
    )


def test_fill_leaves_other_text() -> None:
    template = "https://geo.example.org/wmts/colour/default/GLOBAL/{z}/{y}/{x}.png"
    assert fill_template(template, 0, 0, 0) == (
        "https://geo.example.org/wmts/colour/default/GLOBAL/0/0/0.png"
    )


def test_fill_a_subdomain_list_template() -> None:
    # The template as the XYZ adapter builds it for the gateway: the list's
    # first entry in the host, the TMS row still to fill.
    template = one_subdomain("https://t{switch:0,1}.example.org/{z}/{x}/{-y}.png")
    assert fill_template(template, 2, 1, 0) == "https://t0.example.org/2/1/3.png"
