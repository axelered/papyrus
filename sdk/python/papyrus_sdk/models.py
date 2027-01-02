import base64
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Discriminator, Field, Tag
from pydantic.alias_generators import to_camel

# mirrors server/types without bounds and validators, test/test_schema.py fails when they drift (specs/sdk-python.md)


class ImageFormat(StrEnum):
    PNG = 'png'
    JPEG = 'jpeg'
    WEBP = 'webp'


class Fit(StrEnum):
    """How a page fills the thumbnail box"""

    CONTAIN = 'contain'
    COVER = 'cover'


class WaitUntil(StrEnum):
    """Page event awaited before a screenshot"""

    LOAD = 'load'
    DOMCONTENTLOADED = 'domcontentloaded'
    NETWORKIDLE = 'networkidle'


class ConvertFormat(StrEnum):
    """Conversion targets: a format of the source family (document, spreadsheet, presentation) or `pdf`"""

    PDF = 'pdf'
    DOCX = 'docx'
    XLSX = 'xlsx'
    PPTX = 'pptx'
    ODT = 'odt'
    ODS = 'ods'
    ODP = 'odp'
    HTML = 'html'
    TXT = 'txt'
    CSV = 'csv'


class ReadMode(StrEnum):
    """Where the Markdown comes from: the text stored in the file, page images read by a vision model, or `auto`,
    which picks one per document"""

    TEXT = 'text'
    AUTO = 'auto'
    OCR = 'ocr'


class ImageMode(StrEnum):
    """Whether image blocks carry their bytes as a data URL"""

    OMIT = 'omit'
    EMBED = 'embed'


class Tokenizer(StrEnum):
    O200K_BASE = 'o200k_base'
    CL100K_BASE = 'cl100k_base'
    WORD = 'word'
    CHARACTER = 'character'


class Encoding(StrEnum):
    """How `result.content` carries the artifact"""

    UTF8 = 'utf-8'
    BASE64 = 'base64'


class FormatGroup(StrEnum):
    DOCUMENT = 'document'
    SPREADSHEET = 'spreadsheet'
    PRESENTATION = 'presentation'
    EMAIL = 'email'
    ARCHIVE = 'archive'
    MARKUP = 'markup'
    DATA = 'data'
    CODE = 'code'
    TEXT = 'text'
    IMAGE = 'image'
    UNKNOWN = 'unknown'


class FormFieldKind(StrEnum):
    """What a form field takes in a fill, `signature` takes nothing"""

    TEXT = 'text'
    CHECKBOX = 'checkbox'
    RADIO = 'radio'
    CHOICE = 'choice'
    EDITABLE_CHOICE = 'editable_choice'
    MULTI_CHOICE = 'multi_choice'
    SIGNATURE = 'signature'


class ChunkKind(StrEnum):
    TEXT = 'text'
    TABLE = 'table'
    CODE = 'code'


class CodeLanguage(StrEnum):
    PYTHON = 'python'
    JAVASCRIPT = 'javascript'
    TYPESCRIPT = 'typescript'
    TSX = 'tsx'
    JAVA = 'java'
    KOTLIN = 'kotlin'
    GO = 'go'
    RUST = 'rust'
    C = 'c'
    CPP = 'cpp'
    CSHARP = 'csharp'
    PHP = 'php'
    RUBY = 'ruby'
    SWIFT = 'swift'
    SCALA = 'scala'
    BASH = 'bash'
    POWERSHELL = 'powershell'
    SQL = 'sql'
    YAML = 'yaml'
    TOML = 'toml'
    JSON = 'json'
    HTML = 'html'
    CSS = 'css'
    DOCKERFILE = 'dockerfile'
    HCL = 'hcl'


class ApiModel(BaseModel):
    """Wire model: camelCase JSON keys, Python names in code"""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)


class Fetch(ApiModel):
    url: str
    """Final URL after redirects"""
    status: int | None = None
    """HTTP status of the document"""
    link: str | None = None
    """Share link provider the URL was resolved through, such as `google-drive`; None for other URLs"""


class S3Locator(ApiModel):
    """An S3 object through a configured `connector`, or an inline connection (anonymous without keys)

    Location objects are for internal services, never built from end-user input; the server enables them with
    `locations.objects`.
    """

    type: Literal['s3']
    connector: str | None = None
    """Connector configured on the server; excludes every connection field"""
    bucket: str
    key: str
    endpoint: str | None = None
    """Endpoint URL, AWS S3 when omitted"""
    region: str | None = None
    access_key_id: str | None = None
    secret_access_key: str | None = Field(default=None, repr=False)
    session_token: str | None = Field(default=None, repr=False)
    """Session token of STS credentials"""


class S3PresignedLocator(ApiModel):
    """A presigned S3 URL, signed for GET as a source or PUT as a destination"""

    type: Literal['s3presigned']
    url: str = Field(repr=False)


Locator = S3Locator | S3PresignedLocator


class CutRange(ApiModel):
    """One file of a cut and where the server writes it, set on every range or on none"""

    page_range: str
    """Pages from 1 (`1-3,7`), always taken in document order"""
    destination: str | Locator | None = None
    """Connector URI or location object"""

    def __init__(self, page_range: str, destination: str | Locator | None = None):
        # only fields that are set are sent
        fields = {} if destination is None else {'destination': destination}
        super().__init__(page_range=page_range, **fields)


class FileInfo(ApiModel):
    """File facts shared by `source` and `result`; unknown facts are None"""

    uri: str | None = None
    """Source URI, or the destination the result was written to"""
    name: str | None = None
    size: int | None = None
    """Bytes"""
    mime_type: str | None = None
    extension: str | None = None
    """Without the dot"""
    label: str | None = None
    """Papyrus format label or magika content type label; the language for code"""
    group: FormatGroup | None = None
    page_count: int | None = None
    """Pages or frames, when the operation knows it"""
    width: int | None = None
    """Pixels, raster images only"""
    height: int | None = None
    """Pixels, raster images only"""
    title: str | None = None
    """Document title, when extracted"""


class Source(FileInfo):
    """The input document; navigated pages have no file facts"""

    uri: str
    fetch: Fetch | None = None
    """Present for http(s) sources"""


class Result(FileInfo):
    """The primary artifact; without content when it was written to a destination"""

    name: str
    size: int
    mime_type: str
    extension: str
    label: str
    group: FormatGroup
    encoding: Encoding | None = None
    content: str | None = Field(default=None, repr=False)
    """As sent by the server, utf-8 text or base64: prefer `data` and `text`"""

    @property
    def data(self) -> bytes:
        """The artifact as bytes"""
        content = self._content()
        return base64.b64decode(content) if self.encoding == Encoding.BASE64 else content.encode()

    @property
    def text(self) -> str:
        """The artifact as text, ValueError when it is binary"""
        content = self._content()
        if self.encoding != Encoding.UTF8:
            raise ValueError(f'{self.name} is binary ({self.mime_type}), use data or save()')
        return content

    def save(self, path: str | Path) -> Path:
        """Writes the artifact to a local file, replacing it"""
        target = Path(path)
        target.write_bytes(self.data)
        return target

    def _content(self) -> str:
        if self.content is None:
            raise ValueError(f'the result was written to {self.uri}, the response has no content')
        return self.content


class CutResult(Result):
    """One file of a cut"""

    page_range: str
    """Pages of the source in this file, normalized by the server (`8, 1-3` is `1-3,8`)"""


class MergedSource(Source):
    """One source document of a merge"""

    page_range: str | None = None
    """Pages taken from it, normalized by the server; None when all of them were"""


class ChunkingOptions(ApiModel):
    """Only the fields set here are sent, the server applies its own defaults"""

    max_tokens: int = 512
    """Token budget of every chunk"""
    overlap: int = 0
    """Tokens of the next prose chunk appended to each prose chunk"""
    tokenizer: Tokenizer = Tokenizer.O200K_BASE


class OcrOptions(ApiModel):
    backend: str | None = None
    """Name of an OCR backend of the server, its default when None; in a response the one used"""


class MarkdownOptions(ApiModel):
    read_mode: ReadMode = ReadMode.AUTO
    """ In a response the mode used, `text` or `ocr`; formats without pages fall back to `text` """
    page_range: str | None = None
    """ Pages read, from 1, normalized by the server (`8, 1-3` is `1-3,8`) """
    ocr: OcrOptions | None = None
    """ In a response only when the document was read with `ocr` """
    chunking: ChunkingOptions | None = None
    blocks: bool = False
    """ Adds `document`: the pages as typed blocks with offsets into `result.text` """
    images: ImageMode = ImageMode.OMIT
    """ `embed` fills `image_url` of image blocks where the reader has the bytes; only with `blocks` """


class ThumbnailOptions(ApiModel):
    page: int = 1
    width: int = 256
    height: int = 256
    fit: Fit = Fit.CONTAIN
    format: ImageFormat = ImageFormat.WEBP


class RenderOptions(ApiModel):
    page: int = 1
    width: int | None = None
    height: int | None = None
    dpi: int | None = None
    format: ImageFormat = ImageFormat.PNG


class ScreenshotOptions(ApiModel):
    width: int = 1280
    height: int = 800
    full_page: bool = False
    scale: int = 1
    wait_until: WaitUntil = WaitUntil.LOAD
    delay: int = 0
    format: ImageFormat = ImageFormat.PNG


class ConvertOptions(ApiModel):
    format: ConvertFormat


class CutOptions(ApiModel):
    pass


class MergeOptions(ApiModel):
    pass


class InspectOptions(ApiModel):
    pass


class FormFieldsOptions(ApiModel):
    pass


class FillOptions(ApiModel):
    flatten: bool = False
    """The form fields became page content, the result has no form left"""


class FormFieldOption(ApiModel):
    value: str
    """What a fill takes"""
    label: str
    """What the form displays"""


class FormFieldBox(ApiModel):
    page_index: int
    """Position of the page in the document, from 0"""
    bbox: tuple[float, float, float, float]
    """`(x1, y1, x2, y2)` as fractions of the page as shown, from its top left"""


class FormField(ApiModel):
    name: str
    """Full name (`applicant.address.zip`), the key of its value in a fill"""
    kind: FormFieldKind
    value: str | bool | list[str] | None = None
    """As a fill takes it, None when the field holds none"""
    options: list[FormFieldOption]
    """Buttons of a radio group or options of a choice, empty for the other kinds"""
    boxes: list[FormFieldBox]
    """One per place the field shows, or per button of a radio group"""


class InspectChecks(ApiModel):
    """Every check is True when passed, False when failed and None when it does not apply"""

    extension_match: bool | None = None


class Chunk(ApiModel):
    index: int
    kind: ChunkKind
    text: str
    """Markdown of the chunk, with the overlap appended for prose"""
    language: CodeLanguage | None = None
    """Code chunks only, None if not curated"""
    headings: list[str]
    """Headings the chunk sits under, outermost first"""
    slide: int | None = None
    """ pptx, and every presentation read with `ocr` """
    page: int | None = None
    """ Page the chunk starts on, read with `ocr`, not presentations """
    start: int
    """Offset of the chunk span in `result.text` (overlap not included)"""
    end: int
    """End offset of the chunk span in `result.text`, exclusive"""
    tokens: int


class BlockBase(ApiModel):
    """Fields of every block; null fields are omitted by the server and None here"""

    id: UUID
    """Deterministic: the same file read by the same reader gives the same ids"""
    offset: tuple[int, int] | None = None
    """`(lower, upper)` character offsets into `result.text`, `upper` exclusive"""
    bbox: tuple[float, float, float, float] | None = None
    """`(x1, y1, x2, y2)` as fractions of the page, None when the reader has no layout"""
    metadata: dict[str, bool | int | float | str] = {}


class TextBlock(BlockBase):
    """A run of text: paragraph, list, quote or raw HTML, inline markdown kept

    `HeaderBlock`, `TableBlock` and `CodeBlock` subclass it: check `type == 'text'` for this kind only.
    """

    type: Literal['text'] = 'text'
    content: str | None = None


class HeaderBlock(TextBlock):
    type: Literal['header'] = 'header'  # type: ignore[assignment]
    level: int = 0
    """Heading level, 0 when unknown"""


class TableBlock(TextBlock):
    """`content` is a pipe table"""

    type: Literal['table'] = 'table'  # type: ignore[assignment]


class CodeBlock(TextBlock):
    """`content` is the code without the fence"""

    type: Literal['code'] = 'code'  # type: ignore[assignment]
    language: str | None = None


class ImageBlock(BlockBase):
    type: Literal['img'] = 'img'
    image_url: str | None = Field(default=None, repr=False)
    """The image as a data URL, only with `images="embed"`"""
    annotation: str | None = None


DataBlock = Annotated[
    Annotated[TextBlock, Tag('text')]
    | Annotated[HeaderBlock, Tag('header')]
    | Annotated[TableBlock, Tag('table')]
    | Annotated[CodeBlock, Tag('code')]
    | Annotated[ImageBlock, Tag('img')],
    Discriminator('type'),
]


class PageBlock(BlockBase):
    type: Literal['page'] = 'page'
    index: int | None = None
    """Page in the document from 0 (page number - 1), None for formats without pages"""
    children: list[DataBlock] = []
    summary: str | None = None


class PagedDocument(BlockBase):
    """The document as pages of blocks; `result.text` is its markdown"""

    type: Literal['document'] = 'document'
    children: list[PageBlock] = []
    summary: str | None = None
    title: str | None = None


class TracedModel(ApiModel):
    request_id: str | None = Field(default=None, exclude=True)
    """`X-Request-ID` of the response, to find the request in the server logs"""


class OpModel(TracedModel):
    source: Source


class OpResponse(OpModel):
    result: Result


class MarkdownResponse(OpResponse):
    options: MarkdownOptions
    chunks: list[Chunk] | None = None
    """Present with `chunking`, None with a destination"""
    document: PagedDocument | None = None
    """Present with `blocks`, None with a destination"""


class ThumbnailResponse(OpResponse):
    options: ThumbnailOptions


class RenderResponse(OpResponse):
    options: RenderOptions


class ScreenshotResponse(OpResponse):
    options: ScreenshotOptions


class ConvertResponse(OpResponse):
    options: ConvertOptions


class CutResponse(OpModel):
    options: CutOptions
    results: list[CutResult]
    """One PDF per range, in request order"""


class MergeResponse(TracedModel):
    sources: list[MergedSource]
    """The source documents, in request order"""
    options: MergeOptions
    result: Result


class InspectResponse(OpModel):
    options: InspectOptions
    checks: InspectChecks


class FormFieldsResponse(OpModel):
    options: FormFieldsOptions
    form_fields: list[FormField]
    """In form order"""


class FillResponse(OpResponse):
    options: FillOptions


class StatusResponse(ApiModel):
    status: Literal['ok'] = 'ok'


class ProblemIssue(ApiModel):
    """One invalid field of a `validation_error`"""

    loc: list[str | int]
    msg: str
    type: str


class Problem(ApiModel):
    """RFC 9457 error body"""

    type: str = 'about:blank'
    title: str
    status: int
    detail: str | None = None
    code: str
    retryable: bool
    errors: list[ProblemIssue] | None = None
