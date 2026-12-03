from pathlib import Path

from server.services.browser import Capture, Printed
from server.types.screenshot import ScreenshotOptions
from server.utils.problem import ProblemError
from test.fixtures.samples import A4, image, pdf_pages


class FakeBrowser:
    """Writes a viewport sized PNG like the real screenshot would, and a three-page A4 PDF for prints"""

    def __init__(self, error: ProblemError | None = None):
        self.error = error
        self.calls: list[tuple[str, ScreenshotOptions, bytes | None]] = []
        self.prints: list[tuple[str, bytes | None]] = []

    async def screenshot(
        self, url: str, target: Path, options: ScreenshotOptions, document: Path | None = None
    ) -> Capture:
        self.calls.append((url, options, document.read_bytes() if document else None))
        if self.error:
            raise self.error
        target.write_bytes(image('PNG', size=(options.width, options.height)))
        return Capture(width=options.width, height=options.height, url=f'{url}final', status=200)

    async def pdf(self, url: str, target: Path, document: Path | None = None) -> Printed:
        self.prints.append((url, document.read_bytes() if document else None))
        if self.error:
            raise self.error
        target.write_bytes(pdf_pages(A4, A4, A4))
        return Printed(url=url, status=200)

    async def aclose(self) -> None:
        pass
