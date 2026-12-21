from typing import Annotated, ClassVar

from pydantic import ConfigDict, Field, field_validator

from server.types.base import ApiModel
from server.types.common import (
    DESTINATION,
    OPTIONS,
    OUTPUT,
    RESOLVED,
    SOURCE,
    OptionsModel,
    OutputMode,
    OutputRequest,
    Result,
    Source,
    SourceRequest,
)
from server.types.storage import Locator
from server.utils.pages import PageRange

MAX_RANGES = 100
MAX_SOURCES = 50


class SplitOptions(OptionsModel):
    """No options: `ranges` stays out of the echoed `options` (specs/pdf.md, Split)"""


class SplitRange(ApiModel):
    model_config = ConfigDict(extra='forbid')

    page_range: str = Field(description='Pages of this result, from 1, such as `1-3,7`; always taken in document order')
    destination: Locator | None = Field(default=None, description=f'{DESTINATION}; set on every range or on none')

    @field_validator('page_range')
    @classmethod
    def _normalize(cls, value: str) -> str:
        return str(PageRange.parse(value))

    @property
    def pages(self) -> PageRange:
        return PageRange.parse(self.page_range)


class SplitRequest(SourceRequest):
    destination_list: ClassVar[str | None] = 'ranges'

    ranges: Annotated[list[SplitRange], Field(min_length=1, max_length=MAX_RANGES)] = Field(
        description='One result per item, in order; ranges may overlap, repeat and leave pages out'
    )
    output: OutputMode = Field(
        default=OutputMode.FILE,
        description='`file` returns a zip with every result, `json` returns the envelope with the results inline; '
        'with destinations the response is always the light JSON envelope',
    )
    options: SplitOptions = Field(default_factory=SplitOptions, description=OPTIONS)

    @field_validator('ranges')
    @classmethod
    def _all_or_none(cls, ranges: list[SplitRange]) -> list[SplitRange]:
        if len({item.destination is None for item in ranges}) > 1:
            raise ValueError('destination must be set on every range or on none')
        return ranges

    @property
    def destinations(self) -> list[Locator]:
        return [item.destination for item in self.ranges if item.destination is not None]


class SplitResult(Result):
    page_range: str = Field(description='Pages of the source in this result, normalized')


class SplitResponse(ApiModel):
    """Several equal artifacts, so `results` instead of `result` (specs/pdf.md)"""

    source: Source = Field(description='The input document')
    options: SplitOptions = Field(description=RESOLVED)
    results: list[SplitResult] = Field(description='One PDF per range, in request order')


class MergeOptions(OptionsModel):
    """No options: `sources` stays out of the echoed `options` (specs/pdf.md, Merge)"""


class MergeSource(ApiModel):
    model_config = ConfigDict(extra='forbid')

    source: Locator = Field(description=SOURCE)
    page_range: str | None = Field(
        default=None,
        description='Pages to take, from 1, such as `1-3,7`, always in document order; all of them when omitted',
    )

    @field_validator('page_range')
    @classmethod
    def _normalize(cls, value: str | None) -> str | None:
        return None if value is None else str(PageRange.parse(value))

    @property
    def pages(self) -> PageRange | None:
        return None if self.page_range is None else PageRange.parse(self.page_range)


class MergeRequest(OutputRequest):
    max_sources: ClassVar[int] = MAX_SOURCES

    sources: Annotated[list[MergeSource], Field(min_length=1, max_length=MAX_SOURCES)] = Field(
        description='PDFs to join, in order; list one more than once to reorder its pages'
    )
    output: OutputMode = Field(default=OutputMode.FILE, description=OUTPUT)
    options: MergeOptions = Field(default_factory=MergeOptions, description=OPTIONS)

    @property
    def locators(self) -> list[Locator]:
        return [item.source for item in self.sources]


class MergedSource(Source):
    page_range: str | None = Field(
        default=None, description='Pages taken from this source, normalized; omitted when the request did not set it'
    )


class MergeResponse(ApiModel):
    """Several equal sources, so `sources` instead of `source` (specs/pdf.md)"""

    sources: list[MergedSource] = Field(description='The source documents, in request order')
    options: MergeOptions = Field(description=RESOLVED)
    result: Result = Field(description='The merged PDF')
