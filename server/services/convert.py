import asyncio
import functools
import json
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

from server.errors import PageOutOfRange, ProcessingFailed, UnreadableFile
from server.io.workspace import Workspace
from server.services import lok
from server.services.base import Service, pool_errors
from server.types.common import FormatLabel
from server.types.convert import ConvertFormat
from server.utils.pool import ProcessPool
from server.utils.timing import stage

if TYPE_CHECKING:
    from server.services.detect import Document

TIMEOUT = 120
MAX_TASKS = 50

# silent dialogs: password prompts fail the load instead of hanging the worker
LOAD_OPTIONS = 'Batch=true'
# LOK passes what follows its own options to the import filter as `FilterOptions`; Calc otherwise splits CSV on
# semicolons. Comma separated, `"` quoted, UTF-8, from line 1. Detection renames sources to their detected extension
CSV_LOAD_OPTIONS = f'{LOAD_OPTIONS},44,34,76,1'
# read by lok_init: remote hosts must fully match the reserved `invalid` name, file:// external references are blocked
ENVIRONMENT = {'LOK_HOST_ALLOWLIST': 'invalid', 'LOK_ALLOWED_EXTREF_PATHS': ''}


def _prop(path: str, name: str, value: str) -> str:
    return f'<item oor:path="{path}"><prop oor:name="{name}" oor:op="fuse"><value>{value}</value></prop></item>'


REGISTRY = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    '<oor:items xmlns:oor="http://openoffice.org/2001/registry">'
    # no lock files next to sources: a worker killed mid-load would leave one that makes the file unopenable
    + _prop('/org.openoffice.Office.Common/Misc', 'UseDocumentOOoLockFile', 'false')
    + _prop('/org.openoffice.Office.Common/Misc', 'UseDocumentSystemFileLocking', 'false')
    # links stay off where the host allowlist is not checked (specs/convert.md, Security); not DisableActiveContent,
    # which also drops embedded charts from the output. It also keeps images linked by local path in HTML, ODT or DOCX
    # out of the output
    + _prop('/org.openoffice.Office.Common/Security/Scripting', 'BlockUntrustedRefererLinks', 'true')
    # never: Calc ScLkUpdMode LM_NEVER, Writer linkenum NEVER; both defaults are "on request"
    + _prop('/org.openoffice.Office.Calc/Content/Update', 'Link', '1')
    + _prop('/org.openoffice.Office.Writer/Content/Update', 'Link', '0')
    + '</oor:items>'
)

# legacy formats to the OOXML format the readers know; OOXML keeps headings and tables for chunking
MODERN: dict[FormatLabel, ConvertFormat] = {
    FormatLabel.DOC: ConvertFormat.DOCX,
    FormatLabel.RTF: ConvertFormat.DOCX,
    FormatLabel.ODT: ConvertFormat.DOCX,
    FormatLabel.PPT: ConvertFormat.PPTX,
    FormatLabel.ODP: ConvertFormat.PPTX,
    FormatLabel.ODS: ConvertFormat.XLSX,
}

_office: lok.Office | None = None


def init_worker(profiles: str) -> None:
    """Pool initializer: LibreOffice started before the first task"""
    _ensure_office(Path(profiles))


def convert_document(
    source: str, target: str, format: str, profiles: str, save_options: str = '', page: int | None = None
) -> None:
    """Pool worker: LibreOffice is started on the first task and stays loaded until pebble recycles the worker

    `page` exports that single page of a PDF target.
    """
    _check_container(Path(source))
    if page is not None:
        save_options = page_range(page)
    office = _ensure_office(Path(profiles))
    # detection keeps an extension that matches in any case, `DATA.CSV` stays as it is
    load_options = CSV_LOAD_OPTIONS if Path(source).suffix.lower() == '.csv' else LOAD_OPTIONS
    try:
        office.convert(Path(source), Path(target), format, load_options, save_options)
    except lok.LoadError:
        raise UnreadableFile('file could not be opened, it may be corrupted, encrypted or mislabeled') from None
    except lok.SaveError:
        # a page range past the end fails the save without telling the page count; every document exports page 1
        if page is not None and page > 1:
            raise PageOutOfRange(f'page {page} is out of range') from None
        # routes only send pairs LibreOffice exports (api/convert.py checks them): a failed save is the content
        raise UnreadableFile(f'document could not be exported as {format}') from None
    except lok.LokError as e:
        raise ProcessingFailed(f'conversion failed ({e})') from None
    if not Path(target).is_file():
        raise ProcessingFailed('conversion produced no output')


def _check_container(source: Path) -> None:
    """Rejects a damaged OLE file (doc, xls, ppt): LibreOffice would import its bytes as text and convert garbage"""
    import olefile

    with source.open('rb') as file:
        if file.read(len(olefile.MAGIC)) != olefile.MAGIC:
            return
        try:
            olefile.OleFileIO(file).close()
        # untrusted bytes: its parser fails in more ways than its own error
        except Exception:
            raise UnreadableFile('file could not be opened, it may be corrupted or truncated') from None


def page_range(page: int) -> str:
    """PDF export filter option, in the JSON form LibreOffice accepts as save options"""
    return json.dumps({'PageRange': {'type': 'string', 'value': str(page)}})


def _ensure_office(profiles: Path) -> lok.Office:
    global _office
    if _office is None:
        profile = _worker_profile(profiles)
        # dconf and fontconfig want a writable cache, the runtime user has no home
        os.environ.update(ENVIRONMENT, XDG_CACHE_HOME=str(profile / 'cache'))
        try:
            _office = lok.Office(profile)
        except lok.LokError as e:
            raise ProcessingFailed(f'converter is unavailable ({e})') from None
    return _office


def _worker_profile(profiles: Path) -> Path:
    """Profiles are locked by LibreOffice so each worker owns one; dirs of recycled workers are removed here"""
    profiles.mkdir(parents=True, exist_ok=True)
    for path in profiles.iterdir():
        if path.name.isdigit() and not _alive(int(path.name)):
            shutil.rmtree(path, ignore_errors=True)
    profile = profiles / str(os.getpid())
    (profile / 'user').mkdir(parents=True, exist_ok=True)
    (profile / 'user' / 'registrymodifications.xcu').write_text(REGISTRY, encoding='utf-8')
    return profile


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class ConvertService(Service):
    def __init__(self, processes: int, profiles: Path, timeout: float = TIMEOUT, max_tasks: int = MAX_TASKS):
        self._profiles = profiles
        self._pool = ProcessPool(
            'convert',
            processes,
            timeout=timeout,
            max_tasks=max_tasks,
            initializer=functools.partial(init_worker, str(profiles)),
        )

    async def warm(self) -> None:
        await self._pool.start()

    async def convert(self, source: Path, target: Path, format: ConvertFormat, page: int | None = None) -> None:
        """`page` exports only that page and is valid for PDF targets only"""
        if page is not None and format != ConvertFormat.PDF:
            raise ValueError('page requires a pdf target')
        with pool_errors():
            await self._pool.run(
                convert_document, str(source), str(target), format.value, str(self._profiles), '', page
            )

    async def modernize(self, document: 'Document', workspace: Workspace) -> 'Document':
        """Legacy office documents converted to OOXML, every other document as it is"""
        # imported here: detection loads magika, which convert workers must not import
        from server.services.detect import Document, lookup

        format = MODERN.get(document.format.label)
        if format is None:
            return document
        target = workspace.new_file(f'{document.path.stem}.{format}')
        with stage('convert'):
            await self.convert(document.path, target, format)
        return Document(target, lookup(format))

    async def aclose(self) -> None:
        await self._pool.aclose()
        await asyncio.to_thread(shutil.rmtree, self._profiles, ignore_errors=True)
