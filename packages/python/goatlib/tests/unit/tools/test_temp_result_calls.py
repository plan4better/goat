"""Every tool's workflow preview passes the metadata the temporary result needs.

``BaseToolRunner._write_temp_result`` takes the dataset's metadata; the travel
cost matrix left it out and its preview in a workflow failed with a missing
argument (December 2026)."""

import ast
from pathlib import Path

TOOLS = Path(__file__).parents[3] / "src" / "goatlib" / "tools"


def test_every_temp_result_call_passes_its_metadata() -> None:
    calls = []
    for path in sorted(TOOLS.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "_write_temp_result"
            ):
                keywords = {k.arg for k in node.keywords}
                calls.append(
                    (
                        path.name,
                        node.lineno,
                        "metadata" in keywords or len(node.args) >= 5,
                    )
                )
    assert calls, "no _write_temp_result calls found"
    missing = [f"{name}:{line}" for name, line, ok in calls if not ok]
    assert not missing, missing
