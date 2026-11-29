"""Errors of reading an attached file, without the libraries that read it:
the service raises them from the sandbox's answer and loads neither PDFium
nor Pillow (``tests/test_production_imports.py``)."""


class PdfUnreadable(ValueError):  # noqa: N818
    """The file is no PDF PDFium can open, or it is encrypted."""


class ImageUnreadable(ValueError):  # noqa: N818
    """Not an image the sandbox reads, or broken."""


class ImageTooLarge(ImageUnreadable):
    """More pixels than are taken (``documents.images.MAX_PIXELS``): the
    user is told so, since a smaller export of the same image works."""
