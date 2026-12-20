"""Reading back and editing the PDFs under test"""

import io
from collections.abc import Callable

import pikepdf
import pypdfium2 as pdfium


def page_texts(content: bytes) -> list[str]:
    document = pdfium.PdfDocument(content)
    return [page.get_textpage().get_text_range().strip() for page in document]


def everything(content: bytes) -> bytes:
    """Every object and decompressed stream of a PDF, to look for data no viewer shows"""
    with pikepdf.open(io.BytesIO(content)) as document:
        streams = [item.read_bytes() for item in document.objects if isinstance(item, pikepdf.Stream)]
        return b'\n'.join([*(repr(item).encode() for item in document.objects), *streams])


def edited(content: bytes, edit: Callable[[pikepdf.Pdf], None]) -> bytes:
    buffer = io.BytesIO()
    with pikepdf.open(io.BytesIO(content)) as document:
        edit(document)
        document.save(buffer)
    return buffer.getvalue()
