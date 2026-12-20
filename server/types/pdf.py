from typing import Annotated

from pydantic import ConfigDict, Field, field_validator

from server.types.base import ApiModel
from server.types.common import OPTIONS, RESOLVED, OptionsModel, OutputMode, Result, Source, SourceRequest
from server.utils.pages import PageRange

MAX_RANGES = 100


class SplitOptions(OptionsModel):
    """No options: `ranges` stays out of the echoed `options` (specs/pdf.md, Split)"""


class SplitRange(ApiModel):
    model_config = ConfigDict(extra='forbid')

    page_range: str = Field(description='Pages of this result, from 1, such as `1-3,7`; always taken in document order')

    @field_validator('page_range')
    @classmethod
    def _normalize(cls, value: str) -> str:
        return str(PageRange.parse(value))

    @property
    def pages(self) -> PageRange:
        return PageRange.parse(self.page_range)


class SplitRequest(SourceRequest):
    ranges: Annotated[list[SplitRange], Field(min_length=1, max_length=MAX_RANGES)] = Field(
        description='One result per item, in order; ranges may overlap, repeat and leave pages out'
    )
    output: OutputMode = Field(
        default=OutputMode.FILE,
        description='`file` returns a zip with every result, `json` returns the envelope with the results inline',
    )
    options: SplitOptions = Field(default_factory=SplitOptions, description=OPTIONS)


class SplitResult(Result):
    page_range: str = Field(description='Pages of the source in this result, normalized')


class SplitResponse(ApiModel):
    """Several equal artifacts, so `results` instead of `result` (specs/pdf.md)"""

    source: Source = Field(description='The input document')
    options: SplitOptions = Field(description=RESOLVED)
    results: list[SplitResult] = Field(description='One PDF per range, in request order')
