from dataclasses import dataclass
from enum import StrEnum
from typing import Self

from pydantic import Field, field_validator, model_validator

from server.blocks.block import PagedDocument
from server.types.common import OPTIONS, OUTPUT, RESOLVED, ApiModel, OpRequest, OpResponse, OptionsModel, OutputMode
from server.utils.pages import PageRange


class ReadMode(StrEnum):
    TEXT = 'text'
    AUTO = 'auto'
    OCR = 'ocr'


class ImageMode(StrEnum):
    OMIT = 'omit'
    EMBED = 'embed'


@dataclass(frozen=True)
class Extracted:
    """Source facts a reader learns while writing the markdown"""

    title: str | None = None
    page_count: int | None = None
    width: int | None = None
    height: int | None = None


class Tokenizer(StrEnum):
    O200K_BASE = 'o200k_base'
    CL100K_BASE = 'cl100k_base'
    WORD = 'word'
    CHARACTER = 'character'

    @property
    def is_tiktoken(self) -> bool:
        return self in {Tokenizer.O200K_BASE, Tokenizer.CL100K_BASE}


class ChunkKind(StrEnum):
    TEXT = 'text'
    TABLE = 'table'
    CODE = 'code'


class CodeLanguage(StrEnum):
    """Curated tree-sitter grammars baked into the image; values are tree-sitter language names"""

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


class ChunkingOptions(OptionsModel):
    max_tokens: int = Field(default=512, ge=64, le=8192, description='Token budget of every chunk')
    overlap: int = Field(default=0, ge=0, description='Tokens of the next prose chunk appended to each prose chunk')
    tokenizer: Tokenizer = Field(
        default=Tokenizer.O200K_BASE,
        description='Token counting: `o200k_base` (GPT-4o and later), `cl100k_base` (GPT-4), `word` or `character`',
    )

    @model_validator(mode='after')
    def _overlap_below_budget(self) -> Self:
        if self.overlap >= self.max_tokens:
            raise ValueError('overlap must be smaller than max_tokens')
        return self


class OcrOptions(OptionsModel):
    backend: str | None = Field(
        default=None,
        description='Name of an OCR backend of the server, its default when omitted; the response has the one used',
    )


class MarkdownOptions(OptionsModel):
    read_mode: ReadMode = Field(
        default=ReadMode.AUTO,
        description=(
            '`text` extracts the text stored in the file, `ocr` reads page images with a vision model, `auto` uses '
            '`ocr` for images, presentations and documents whose text cannot be extracted, `text` otherwise. Formats '
            'without pages fall back to `text`; the response reports the mode used'
        ),
    )
    ocr: OcrOptions | None = Field(
        default=None,
        description=(
            'Which OCR backend reads the pages; `readMode` still decides whether OCR runs. In the response only when '
            'the document was read with `ocr`'
        ),
    )
    chunking: ChunkingOptions | None = Field(
        default=None, description='Structure-aware chunks; the file and destination output become the JSON document'
    )
    page_range: str | None = Field(
        default=None,
        max_length=1000,
        description=(
            'Pages to read, from 1 to 100000, as `N` or `N-M` items separated by commas (`1-5,8,10-12`); echoed '
            'normalized. PDFs in every mode, images, presentations and Word documents with `ocr`; page markers keep '
            'the document page numbers'
        ),
    )
    blocks: bool = Field(
        default=False,
        description=(
            'Adds the `document` section: the pages as typed blocks with offsets into `result.content` and, for PDFs '
            'and Mistral OCR, bounding boxes; the file and destination output become the JSON document'
        ),
    )
    images: ImageMode = Field(
        default=ImageMode.OMIT,
        description=(
            '`embed` fills `imageUrl` of image blocks with a data URL where the reader has the bytes (PDFs, Mistral '
            'OCR); only with `blocks`. The markdown never carries image bytes'
        ),
    )

    @field_validator('page_range')
    @classmethod
    def _normalized_page_range(cls, value: str | None) -> str | None:
        return None if value is None else str(PageRange.parse(value))

    @property
    def pages(self) -> PageRange | None:
        return None if self.page_range is None else PageRange.parse(self.page_range)


class MarkdownRequest(OpRequest):
    output: OutputMode = Field(default=OutputMode.JSON, description=OUTPUT)
    options: MarkdownOptions = Field(default_factory=MarkdownOptions, description=OPTIONS)


class Chunk(ApiModel):
    index: int = Field(description='Position in the document, from 0')
    kind: ChunkKind = Field(description='`text` prose, `table` rows with the header repeated, `code` a fenced block')
    text: str = Field(description='Markdown of the chunk, with the overlap appended for prose')
    language: CodeLanguage | None = Field(default=None, description='Code chunks only, omitted if not curated')
    headings: list[str] = Field(description='Headings the chunk sits under, outermost first')
    slide: int | None = Field(default=None, description='pptx, and every presentation read with `ocr`')
    page: int | None = Field(
        default=None, description='Page the chunk starts on: PDFs, and every document read with `ocr` but presentations'
    )
    start: int = Field(description='Offset of the chunk span in `result.content` (overlap not included)')
    end: int = Field(description='End offset of the chunk span in `result.content`, exclusive')
    tokens: int = Field(description='Tokens in `text`, counted with the requested tokenizer')


class MarkdownResponse(OpResponse):
    options: MarkdownOptions = Field(description=RESOLVED)
    chunks: list[Chunk] | None = Field(
        default=None, description='Present when options.chunking is set, omitted with a destination'
    )
    document: PagedDocument | None = Field(
        default=None, description='Present when options.blocks is set, omitted with a destination'
    )
