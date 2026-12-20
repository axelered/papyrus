import re
from collections.abc import Container, Iterable, Iterator
from contextlib import ExitStack, contextmanager
from itertools import count as count_from
from pathlib import Path
from typing import TYPE_CHECKING

from server.errors import PageOutOfRange, ProcessingFailed, ResultTooLarge, UnreadableFile
from server.services.base import Service, pool_errors
from server.utils.pages import PageRange
from server.utils.pool import ProcessPool
from server.utils.problem import ProblemError, located

if TYPE_CHECKING:
    from pikepdf import Object, Page, Pdf

TIMEOUT = 120
MAX_TASKS = 200
# private key on the fields of an open source, never saved
_MARK = '/PapyrusField'
# the font in a default appearance: `/F1 12 Tf 0 g`
_FONT = re.compile(rb'/[^\s/()<>\[\]{}%]+(?=\s+[-+.\d]+\s+Tf\b)')
# escapes in a PDF name, and the characters that need one
_ESCAPE = re.compile(rb'#([0-9A-Fa-f]{2})')
_IRREGULAR = re.compile(rb'[^!-~]|[#/()<>\[\]{}%]')


def init_worker() -> None:
    """Pool initializer: qpdf loaded before the first task"""
    import pikepdf  # noqa: F401


def split_pdf(source: str, cuts: list[tuple[PageRange, str]], max_total: int) -> int:
    """Pool worker: writes the pages of each range to its target and returns the page count of the source"""
    import pikepdf

    with _problems('splitting'), pikepdf.open(source) as document:
        count = _count_pages(document)
        form = _take_form(document)
        for pages, _ in cuts:
            _check_range(pages, count)
        total = 0
        for pages, target in cuts:
            _copy_pages(document, form, pages, target)
            total += Path(target).stat().st_size
            if total > max_total:
                raise ResultTooLarge(f'results exceed {max_total} bytes in total, ask for fewer or smaller ranges')
        return count


def merge_pdfs(sources: list[tuple[str, PageRange | None]], target: str) -> list[int]:
    """Pool worker: writes the pages of every source to `target` in order and returns the page count of each"""
    import pikepdf

    counts, versions, forms = [], [], []
    with _problems('merging'), ExitStack() as stack:
        result = stack.enter_context(pikepdf.new())
        for index, (source, pages) in enumerate(sources):
            with located(f'sources[{index}]'), _problems('merging'):
                # open until the result is saved: the copied streams are read then
                document = stack.enter_context(pikepdf.open(source))
                count = _count_pages(document)
                if pages is not None:
                    _check_range(pages, count)
                form = _take_form(document)
                start = len(result.pages)
                result.add_pages_from(document, _indices(pages, count))
            forms.append((form, range(start, len(result.pages))))
            counts.append(count)
            versions.append(document.pdf_version)
        _join_forms(result, forms)
        _save(result, target, max(versions))
    return counts


@contextmanager
def _problems(work: str) -> Iterator[None]:
    import pikepdf

    try:
        yield
    except ProblemError:
        raise
    except pikepdf.PikepdfError:
        raise UnreadableFile('PDF could not be read, it may be corrupted or encrypted') from None
    except Exception as e:
        raise ProcessingFailed(f'{work} failed ({type(e).__name__})') from None


def _count_pages(document: 'Pdf') -> int:
    count = len(document.pages)
    if not count:
        raise UnreadableFile('PDF has no pages')
    return count


def _check_range(pages: PageRange, count: int) -> None:
    if pages.last > count:
        raise PageOutOfRange(f'page {pages.last} is out of range, the document has {count}')


def _indices(pages: PageRange | None, count: int) -> list[int]:
    return list(range(count)) if pages is None else [number - 1 for number in pages.numbers(count)]


def _take_form(document: 'Pdf') -> 'Object | None':
    """Detaches the form so `add_pages_from` leaves it alone: it copies a field once per page that shows it

    Returns the form defaults only. XFA and the calculation order are left out, they cover every page of the source.
    """
    from pikepdf import Dictionary

    form = document.Root.get('/AcroForm')
    if not isinstance(form, Dictionary):
        form = None
    _mark_fields(document, form)
    if form is None:
        return None
    del document.Root.AcroForm
    defaults = {key: form[key] for key in ('/DA', '/DR', '/Q', '/NeedAppearances') if key in form}
    return document.make_indirect(Dictionary(defaults))


def _mark_fields(document: 'Pdf', form: 'Object | None') -> None:
    """Marks every field of the source to tell its copies from other objects: a field may carry no key of its own"""
    from pikepdf import Array, Dictionary

    fields = list(form.get('/Fields', [])) if form is not None else []
    for page in document.pages:
        for widget in _widgets(page):
            fields.extend(_lineage(widget))
    while fields:
        field = fields.pop()
        if not isinstance(field, Dictionary) or not field.is_indirect or _MARK in field:
            continue
        field[_MARK] = True
        if isinstance(kids := field.get('/Kids'), Array):
            fields.extend(kids)


def _keep_fields(result: 'Pdf') -> 'list[Object]':
    """Cuts the form down to the fields shown on the pages of `result` and returns its top-level ones

    A copied widget brings its whole field group along, with the names and values of pages left out. Those fields are
    taken out of their group and emptied.
    """
    from pikepdf import Array

    kept: dict[tuple[int, int], Object] = {}
    roots: dict[tuple[int, int], Object] = {}
    shown: dict[tuple[int, int], list[Object]] = {}
    for page in result.pages:
        for index, widget in enumerate(page.obj.get('/Annots', [])):
            if not _is_widget(widget):
                continue
            if not widget.is_indirect:
                widget = page.obj.Annots[index] = result.make_indirect(widget)
            # the link to a page copied later is empty
            widget.P = page.obj
            lineage = _lineage(widget)
            for field in lineage:
                kept[field.objgen] = field
                shown.setdefault(field.objgen, []).append(widget)
            roots[lineage[-1].objgen] = lineage[-1]
    cut: dict[tuple[int, int], Object] = {}
    for field in kept.values():
        if isinstance(kids := field.get('/Kids'), Array):
            left = [kid for kid in kids if kid.is_indirect and kid.objgen in kept]
            if len(left) < len(kids):
                field.Kids = Array(left)
                cut.update((item.objgen, item) for item in _lineage(field))
    for key, field in cut.items():
        _forget_choice(field, shown[key])
    _empty_fields(result, kept)
    return list(roots.values())


def _join_forms(result: 'Pdf', forms: 'list[tuple[Object | None, range]]') -> None:
    """One form with the fields of every source: its form defaults and the pages it takes in `result`

    Names used by an earlier source are changed, and defaults move to the fields, since every source has its own.
    `add_pages_from` would do it too, but splits a field shown on several pages and loses the defaults.
    """
    from pikepdf import Array, Dictionary

    roots = _keep_fields(result)
    if not roots:
        return
    resources = Dictionary()
    draw = False
    taken: set[str] = set()
    for form, pages in forms:
        widgets = [widget for number in pages for widget in _widgets(result.pages[number])]
        lineages = [_lineage(widget) for widget in widgets]
        own = {lineage[-1].objgen: lineage[-1] for lineage in lineages}
        # a field without a name adds nothing to the names below it
        named = [next((field for field in reversed(lineage) if '/T' in field), None) for lineage in lineages]
        taken |= _rename_fields({field.objgen: field for field in named if field is not None}.values(), taken)
        if form is None or not own:
            continue
        defaults = result.copy_foreign(form)
        draw = draw or bool(defaults.get('/NeedAppearances', False))
        for key in ('/DA', '/Q'):
            if key in defaults:
                for field in own.values():
                    if key not in field:
                        field[key] = defaults[key]
        fonts = _add_resources(resources, defaults.get('/DR'))
        if fonts:
            for field in {field.objgen: field for lineage in lineages for field in lineage}.values():
                _rename_fonts(field, fonts)
    result.Root.AcroForm = result.make_indirect(Dictionary(Fields=Array(roots)))
    if len(resources):
        result.Root.AcroForm.DR = resources
    if draw:
        result.Root.AcroForm.NeedAppearances = True


def _rename_fields(fields: 'Iterable[Object]', taken: set[str]) -> set[str]:
    """Gives the top named fields of one source names not in `taken` and returns the names it uses"""
    names = {str(field.T) for field in fields}
    renamed: dict[str, str] = {}
    for name in sorted(names & taken):
        renamed[name] = _free_name(f'{name}+', taken | names)
        names.add(renamed[name])
    for field in fields:
        if (name := str(field.T)) in renamed:
            field.T = renamed[name]
    return names


def _free_name(prefix: str, used: Container[str]) -> str:
    return next(name for number in count_from(1) if (name := f'{prefix}{number}') not in used)


def _add_resources(resources: 'Object', added: 'Object | None') -> dict[str, str]:
    """Adds the form resources of one source and returns the fonts renamed because another source has the name"""
    from pikepdf import Dictionary

    renamed: dict[str, str] = {}
    if not isinstance(added, Dictionary):
        return renamed
    for kind, items in added.items():
        if not isinstance(items, Dictionary):
            continue
        if kind not in resources:
            resources[kind] = Dictionary()
        for name, item in items.items():
            if name not in resources[kind]:
                resources[kind][name] = item
            elif kind == '/Font':
                # the only resource a field calls by name
                free = _free_name(f'{name}_', resources[kind])
                resources[kind][free] = item
                renamed[name] = free
    return renamed


def _rename_fonts(field: 'Object', fonts: dict[str, str]) -> None:
    from pikepdf import String

    def rename(match: re.Match[bytes]) -> bytes:
        # pikepdf gives resource names unescaped, a default appearance holds them as written: `/Arial#20Bold`
        name = _ESCAPE.sub(lambda code: bytes.fromhex(code[1].decode()), match[0]).decode(errors='surrogateescape')
        if name not in fonts:
            return match[0]
        renamed = fonts[name][1:].encode(errors='surrogateescape')
        return b'/' + _IRREGULAR.sub(lambda char: b'#%02X' % char[0][0], renamed)

    if isinstance(style := field.get('/DA'), String):
        field.DA = String(_FONT.sub(rename, bytes(style)))


def _forget_choice(field: 'Object', widgets: 'list[Object]') -> None:
    """Drops the value and default of a button group that name a choice of a page left out"""
    from pikepdf import Dictionary, Name

    if not any(item.get('/FT') == Name.Btn for widget in widgets for item in _lineage(widget)):
        return
    selected, offered = set(), set()
    for widget in widgets:
        appearances = widget.get('/AP', {}).get('/N')
        states = set(appearances.keys()) if isinstance(appearances, Dictionary) else set()
        state = str(widget.get('/AS', ''))
        offered |= states | {state}
        # without a state of its own a widget shows the value of its group
        selected |= {state} if state else states
    if '/V' in field and _state_name(field.V) not in selected:
        field.V = Name.Off
    if '/DV' in field and _state_name(field.DV) not in offered:
        del field.DV


def _state_name(value: 'Object') -> str:
    """Some writers store a choice as text instead of a name"""
    return '/' + str(value).removeprefix('/')


def _empty_fields(result: 'Pdf', kept: 'dict[tuple[int, int], Object]') -> None:
    """Empties the copied fields not in `kept`: actions point to them too, such as the ones a reset button clears"""
    from pikepdf import Dictionary

    for item in result.objects:
        if not isinstance(item, Dictionary) or _MARK not in item:
            continue
        if item.objgen not in kept:
            for key in list(item.keys()):
                del item[key]
            continue
        del item[_MARK]
        # a signature can point to the whole source document, and is not valid on the copy anyway
        if isinstance(value := item.get('/V'), Dictionary) and '/Reference' in value:
            del value['/Reference']


def _is_widget(annotation: 'Object') -> bool:
    from pikepdf import Dictionary, Name

    return isinstance(annotation, Dictionary) and annotation.get('/Subtype') == Name.Widget


def _widgets(page: 'Page') -> 'list[Object]':
    return [item for item in page.obj.get('/Annots', []) if _is_widget(item)]


def _lineage(field: 'Object') -> 'list[Object]':
    """The field and its parents, up to the top-level one"""
    from pikepdf import Dictionary

    lineage, seen = [field], {field.objgen}
    while isinstance(parent := lineage[-1].get('/Parent'), Dictionary) and parent.objgen not in seen:
        lineage.append(parent)
        seen.add(parent.objgen)
    return lineage


def _copy_pages(document: 'Pdf', form: 'Object | None', pages: PageRange, target: str) -> None:
    import pikepdf
    from pikepdf import Array

    with pikepdf.new() as result:
        result.add_pages_from(document, _indices(pages, len(document.pages)))
        fields = _keep_fields(result)
        if form is not None and fields:
            result.Root.AcroForm = result.copy_foreign(form)
            result.Root.AcroForm.Fields = Array(fields)
        _save(result, target, document.pdf_version)


def _save(result: 'Pdf', target: str, version: str) -> None:
    import pikepdf

    # a new PDF declares 1.3, older than what the copied pages may use
    result.save(target, min_version=version, object_stream_mode=pikepdf.ObjectStreamMode.generate)


class PdfService(Service):
    def __init__(self, processes: int, timeout: float = TIMEOUT, max_tasks: int = MAX_TASKS):
        self._pool = ProcessPool('pdf', processes, timeout=timeout, max_tasks=max_tasks, initializer=init_worker)

    async def warm(self) -> None:
        await self._pool.start()

    async def split(self, source: Path, cuts: list[tuple[PageRange, Path]], max_total: int) -> int:
        """Writes one PDF per cut, at most `max_total` bytes together; returns the page count of `source`"""
        with pool_errors():
            return await self._pool.run(
                split_pdf, str(source), [(pages, str(target)) for pages, target in cuts], max_total
            )

    async def merge(self, sources: list[tuple[Path, PageRange | None]], target: Path) -> list[int]:
        """Writes the pages of every source to `target`, all of them without a range; returns their page counts"""
        with pool_errors():
            return await self._pool.run(merge_pdfs, [(str(path), pages) for path, pages in sources], str(target))

    async def aclose(self) -> None:
        await self._pool.aclose()
