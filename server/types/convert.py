from enum import StrEnum


class ConvertFormat(StrEnum):
    """Conversion targets; values are the LibreOfficeKit saveAs format names"""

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
