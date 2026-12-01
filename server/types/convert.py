from enum import StrEnum

from pydantic import Field

from server.types.common import OPTIONS, OUTPUT, RESOLVED, OpRequest, OpResponse, OptionsModel, OutputMode


class ConvertFormat(StrEnum):
    """Conversion targets; values are the LibreOfficeKit saveAs format names and Papyrus format labels"""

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


class ConvertOptions(OptionsModel):
    format: ConvertFormat = Field(
        description='Target format: one of the source family (document, spreadsheet, presentation) or `pdf`'
    )


class ConvertRequest(OpRequest):
    output: OutputMode = Field(default=OutputMode.FILE, description=OUTPUT)
    options: ConvertOptions = Field(description=OPTIONS)


class ConvertResponse(OpResponse):
    options: ConvertOptions = Field(description=RESOLVED)
