"""The production assistant has no numpy or shapely, and DuckDB only for
writing the Parquet file of a layer GOAT AI creates (``tools.layers``, which
imports it when it writes one): the service's modules must import without
them, directly or through goatlib, so none of goatlib's DuckDB code comes in
by accident.

PDFium and Pillow are installed, but for the sandboxed child that reads
attached files (``documents.sandbox_worker``) alone: the service, which holds
the secrets, must never load the libraries that read what anyone uploads."""

import os
import subprocess
import sys
import textwrap

#: The modules the service runs from: the tools, the undo route, the run
#: manager and the app itself (``main`` builds it with the test settings).
SERVICE_MODULES = (
    "assistant.tools.registry",
    "assistant.undo",
    "assistant.runs.manager",
    "assistant.main",
)

_SCRIPT = textwrap.dedent(
    """
    import importlib
    import sys

    REFUSED = ("duckdb", "numpy", "shapely", "PIL", "pypdfium2", "pypdfium2_raw")


    class Refuse:
        def find_spec(self, name, path=None, target=None):
            if name.split(".")[0] in REFUSED:
                raise ImportError(f"{name} is not installed in production")
            return None


    sys.meta_path.insert(0, Refuse())
    for module in sys.argv[1:]:
        importlib.import_module(module)
    """
)


def test_the_service_imports_without_duckdb_numpy_shapely_pdfium_and_pillow() -> None:
    done = subprocess.run(
        [sys.executable, "-c", _SCRIPT, *SERVICE_MODULES],
        capture_output=True,
        text=True,
        env=os.environ.copy(),
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-4000:]
