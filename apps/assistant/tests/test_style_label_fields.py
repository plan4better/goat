"""A label text that is a field's bare name is refused for the assistant with
its fix, while goatlib keeps it a warning for a person in the style editor."""

from goatlib.style.check import check_document
from goatlib.style.context import DataContext, FieldInfo

from assistant.styles.edits import added_errors, field_names_as_errors, refusal

MUNICH = {
    "version": "1.0.0",
    "kind": "vector",
    "symbol": {
        "fill": {"color": "#2b6cb0", "opacity": 0.12},
        "label": {"text": "sb_name", "size": 11},
    },
}


def _issues(document: dict) -> list[dict]:
    ctx = DataContext(
        kind="vector",
        geometry="polygon",
        fields={"sb_name": FieldInfo(name="sb_name", type="string")},
    )
    return [
        issue.model_dump()
        for issue in check_document(document, None, "polygon", ctx=ctx)
    ]


def test_a_field_written_as_plain_label_text_is_refused_with_its_fix() -> None:
    """Live, 09.12.2026: "sb_name" saved, so every district of Munich showed the
    word; goatlib's warning was passed over."""
    issues = _issues(MUNICH)
    [warned] = [i for i in issues if i["code"] == "template_syntax"]
    assert warned["level"] == "warning"
    refused = added_errors(field_names_as_errors(issues), set(), ["/symbol/label/text"])
    assert [i["code"] for i in refused] == ["template_syntax"]
    assert 'Fix: set /symbol/label/text "{sb_name}"' in refusal(refused, "operations")
    # The template passes.
    fixed = {**MUNICH, "symbol": {**MUNICH["symbol"], "label": {"text": "{sb_name}"}}}
    assert not added_errors(
        field_names_as_errors(_issues(fixed)), set(), ["/symbol/label/text"]
    )
