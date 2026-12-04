"""A copied project's workflows point their area layers at the copy's entries."""

from core.crud.crud_project_copy import _remap_dataset_node_links


def _config(link: int, layer: str) -> dict:
    ref = {"layerId": layer, "projectLayerId": link, "name": "Districts"}
    return {
        "nodes": [
            {
                "id": "n",
                "type": "dataset",
                "data": {
                    "type": "dataset",
                    "layerId": "own",
                    "projectLayerId": 1,
                    "filter": {
                        "op": "and",
                        "expressions": [{"id": "area", "layers": [ref]}],
                    },
                },
            },
            {
                "id": "t",
                "type": "tool",
                "data": {"type": "tool", "config": {"area_layer_id": link}},
            },
        ]
    }


def _ref(config: dict) -> dict:
    return config["nodes"][0]["data"]["filter"]["expressions"][0]["layers"][0]


def test_an_area_layer_follows_the_copys_entry() -> None:
    out = _remap_dataset_node_links(_config(7, "area"), {1: 10, 7: 17})
    assert out is not None
    assert _ref(out)["projectLayerId"] == 17
    assert out["nodes"][0]["data"]["projectLayerId"] == 10
    assert out["nodes"][1]["data"]["config"] == {"area_layer_id": 17}


def test_an_area_layer_without_an_entry_gets_the_copys_unique_one() -> None:
    config = _config(7, "area")
    del _ref(config)["projectLayerId"]
    out = _remap_dataset_node_links(config, {1: 10}, {"area": 17})
    assert out is not None and _ref(out)["projectLayerId"] == 17
    assert "projectLayerId" not in _ref(config)
