from typing import Annotated, Literal, NamedTuple
from uuid import UUID, uuid4

from pydantic import Discriminator, Field, PrivateAttr, Tag, TypeAdapter

from server.blocks.bbox import BoundingBox
from server.types.common import ApiModel

# the idp block model (idp/src/ai/blocks/block.py) on ApiModel, plus CodeBlock (adr/blocks.md, Model)

PageUnit = Literal['Page', 'Slide']


class TextOffset(NamedTuple):
    """Character offsets into `result.content`, `upper` exclusive like `chunks[].end`"""

    lower: int
    upper: int


_TYPE = 'Block kind, the discriminator of the union'
_ID = 'Deterministic per source: the same file gives the same ids'
_OFFSET = '`[lower, upper)` character offsets into `result.content`, `upper` exclusive'
_BBOX = '`[x1, y1, x2, y2]` as fractions of the page, null when the reader has no layout'


class _BlockBase(ApiModel):
    type: str
    id: UUID = Field(default_factory=uuid4, description=_ID)
    offset: TextOffset | None = Field(default=None, description=_OFFSET)
    bbox: BoundingBox | None = Field(default=None, description=_BBOX)
    metadata: dict[str, bool | int | float | str | bytes] = Field(default_factory=dict, description='Always empty')


class TextBlock(_BlockBase):
    """A run of text: paragraph, list, quote or raw HTML, inline markdown kept"""

    type: Literal['text'] = Field(default='text', description=_TYPE)
    content: str | None = Field(default=None, description='Markdown of the block')


class HeaderBlock(TextBlock):
    type: Literal['header'] = Field(default='header', description=_TYPE)
    level: int = Field(default=0, ge=0, le=6, description='Heading level, 0 when unknown (written as 1)')


class TableBlock(TextBlock):
    type: Literal['table'] = Field(default='table', description=_TYPE)


class CodeBlock(TextBlock):
    """Fenced code; `content` is the code without the fence"""

    type: Literal['code'] = Field(default='code', description=_TYPE)
    language: str | None = Field(default=None, description='Fence info string')


class ImageBlock(_BlockBase):
    type: Literal['img'] = Field(default='img', description=_TYPE)
    image_url: str | None = Field(default=None, description='The image as a data URL, only with `images: embed`')
    annotation: str | None = Field(default=None, description='Alternative text of the image')


DataBlock = Annotated[
    Annotated[TextBlock, Tag('text')]
    | Annotated[HeaderBlock, Tag('header')]
    | Annotated[TableBlock, Tag('table')]
    | Annotated[CodeBlock, Tag('code')]
    | Annotated[ImageBlock, Tag('img')],
    Discriminator('type'),
]

DataBlockAdapter = TypeAdapter(DataBlock)


class PageBlock(_BlockBase):
    """The blocks of one page in reading order"""

    type: Literal['page'] = Field(default='page', description=_TYPE)
    children: list[DataBlock] = Field(default_factory=list, description='Blocks in reading order')
    summary: str | None = Field(default=None, description='Always null')
    index: int | None = Field(
        default=None, description='Page in the document from 0 (page number - 1), null for formats without pages'
    )


class PagedDocument(_BlockBase):
    """The document as pages of blocks; `result.content` is its markdown"""

    type: Literal['document'] = Field(default='document', description=_TYPE)
    children: list[PageBlock] = Field(default_factory=list, description='Pages in document order')
    summary: str | None = Field(default=None, description='Always null')
    title: str | None = Field(default=None, description='Document title, when extracted')

    # page marker word written by the serializer; not part of the wire model
    _unit: PageUnit = PrivateAttr(default='Page')

    @property
    def unit(self) -> PageUnit:
        return self._unit

    @unit.setter
    def unit(self, value: PageUnit) -> None:
        self._unit = value
