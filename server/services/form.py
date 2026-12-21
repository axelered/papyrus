from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from server.blocks.bbox import BoundingBox
from server.errors import UnsupportedForm
from server.types.form import FormField, FormFieldBox, FormFieldKind, FormFieldOption
from server.utils.pdf import count_pages, field_lineage, page_widgets, pdf_problems

if TYPE_CHECKING:
    from pikepdf import Object, Page, Pdf

_OFF = 'Off'
_INHERITED = ('/FT', '/Ff', '/V', '/Opt')
_CHOICES = (FormFieldKind.CHOICE, FormFieldKind.EDITABLE_CHOICE, FormFieldKind.MULTI_CHOICE)
# annotation flags of a widget that is not shown on screen: Hidden and NoView
_NOT_SHOWN = 1 << 1 | 1 << 5


@dataclass
class _Field:
    """One form field, with the entries it holds or inherits and the widgets that show it"""

    kind: FormFieldKind
    entries: 'dict[str, Object]'
    widgets: 'list[Object]'


def read_form_fields(source: str) -> tuple[list[FormField], int]:
    """Pool worker: the form fields of a PDF in form order, and its page count

    A malformed entry is skipped, never a reason to refuse the rest of the form.
    """
    import pikepdf

    with pdf_problems('reading the form'), pikepdf.open(source) as document:
        count = count_pages(document)
        form = _fillable_fields(document)
        boxes = _boxes(document)
        fields = []
        for name, field in form.items():
            keys = [*(widget.objgen for widget in field.widgets), name]
            fields.append(
                FormField(
                    name=name,
                    kind=field.kind,
                    value=_value(field),
                    options=_options(field),
                    boxes=[box for key in keys for box in boxes.get(key, [])],
                )
            )
        return fields, count


def _fillable_fields(document: 'Pdf') -> dict[str, _Field]:
    """The form fields by full name; refuses a form that cannot be filled"""
    from pikepdf import Dictionary

    form = document.Root.get('/AcroForm')
    if not isinstance(form, Dictionary):
        form = Dictionary()
    # first: a dynamic XFA form can have no fields
    if '/XFA' in form:
        raise UnsupportedForm('the PDF is an XFA form, only AcroForm forms are supported')
    fields: dict[str, _Field] = {}
    for name, field in _walk(form):
        if field.kind == FormFieldKind.SIGNATURE and any('/V' in item for item in (field.entries, *field.widgets)):
            raise UnsupportedForm('the PDF is signed, filling it would invalidate the signature')
        if not name:
            continue
        # some writers repeat a field instead of giving it several widgets
        first = fields.setdefault(name, field)
        if first is not field:
            first.widgets.extend(field.widgets)
            if '/V' in field.entries and field.kind == first.kind:
                first.entries.setdefault('/V', field.entries['/V'])
    if not fields:
        raise UnsupportedForm('the PDF has no form fields')
    return fields


def _walk(form: 'Object') -> Iterator[tuple[str, _Field]]:
    """Every field with its full name, empty when it has none

    `Pdf.acroform` sorts by object number and leaves out the fields without a widget.
    """
    seen: set[tuple[int, int]] = set()
    pending = [(node, '', {}) for node in reversed(_dictionaries(form.get('/Fields')))]
    while pending:
        node, parent, inherited = pending.pop()
        if node.is_indirect:
            if node.objgen in seen:
                continue
            seen.add(node.objgen)
        name = _join(parent, _text(node.get('/T')))
        # passed down and not looked up through `/Parent`, which some writers leave out
        entries = {**inherited, **{key: node[key] for key in _INHERITED if node.get(key) is not None}}
        kids = _dictionaries(node.get('/Kids'))
        if any('/T' in kid or '/Kids' in kid for kid in kids):
            pending.extend((kid, name, entries) for kid in reversed(kids))
        elif kind := _kind(entries):
            yield name, _Field(kind, entries, kids or [node])


def _dictionaries(items: Any) -> 'list[Object]':
    from pikepdf import Array, Dictionary

    return [item for item in items if isinstance(item, Dictionary)] if isinstance(items, Array) else []


def _join(*names: str) -> str:
    return '.'.join(filter(None, names))


def _flags(value: Any) -> int:
    return int(value) if isinstance(value, int | Decimal) else 0


def _kind(entries: 'dict[str, Object]') -> FormFieldKind | None:
    """None for what holds no value: a push button, or a node that only groups fields"""
    from pikepdf import FormFieldFlag, Name

    flags = _flags(entries.get('/Ff'))
    match entries.get('/FT'):
        case Name.Tx:
            return FormFieldKind.TEXT
        case Name.Sig:
            return FormFieldKind.SIGNATURE
        case Name.Btn if flags & FormFieldFlag.btn_pushbutton:
            return None
        case Name.Btn:
            return FormFieldKind.RADIO if flags & FormFieldFlag.btn_radio else FormFieldKind.CHECKBOX
        case Name.Ch if flags & FormFieldFlag.ch_multi_select:
            return FormFieldKind.MULTI_CHOICE
        case Name.Ch if flags & FormFieldFlag.ch_combo and flags & FormFieldFlag.ch_edit:
            return FormFieldKind.EDITABLE_CHOICE
        case Name.Ch:
            return FormFieldKind.CHOICE
    return None


def _value(field: _Field) -> str | bool | list[str] | None:
    from pikepdf import Array

    stored = field.entries.get('/V')
    values = [text for item in (stored if isinstance(stored, Array) else [stored]) if (text := _text(item))]
    value = values[0] if values else None
    match field.kind:
        case FormFieldKind.CHECKBOX:
            return value not in (None, _OFF)
        case FormFieldKind.MULTI_CHOICE:
            return values
        case FormFieldKind.RADIO if value == _OFF:
            return None
    return value


def _options(field: _Field) -> list[FormFieldOption]:
    from pikepdf import Array, String

    if field.kind == FormFieldKind.RADIO:
        states = dict.fromkeys(state for widget in field.widgets for state in _states(widget) if state != _OFF)
        return [FormFieldOption(value=state, label=state) for state in states]
    items = field.entries.get('/Opt')
    if field.kind not in _CHOICES or not isinstance(items, Array):
        return []
    options = []
    for item in items:
        # an option is its value, or a pair of value and label
        pair = list(item) if isinstance(item, Array) else [item, item]
        if len(pair) == 2 and all(isinstance(text, String) for text in pair):
            options.append(FormFieldOption(value=_text(pair[0]), label=_text(pair[1])))
    return options


def _boxes(document: 'Pdf') -> dict[tuple[int, int] | str, list[FormFieldBox]]:
    """The boxes of the widgets shown on the pages, by object or, when stored inside the page, by field name"""
    boxes: dict[tuple[int, int] | str, list[FormFieldBox]] = {}
    for index, page in enumerate(document.pages):
        for widget in page_widgets(page):
            if _flags(widget.get('/F')) & _NOT_SHOWN or not (bbox := _bbox(widget, page)):
                continue
            names = (_text(field.get('/T')) for field in reversed(field_lineage(widget)))
            key = widget.objgen if widget.is_indirect else _join(*names)
            boxes.setdefault(key, []).append(FormFieldBox(page_index=index, bbox=bbox))
    return boxes


def _bbox(widget: 'Object', page: 'Page') -> BoundingBox | None:
    """The widget as fractions of the page as shown, None when no part of it is"""
    box, crop, media = (_from_top(rect) for rect in (widget.get('/Rect'), page.cropbox, page.mediabox))
    if box is None or crop is None or media is None:
        return None
    # a crop larger than the page shows only the page
    shown = BoundingBox(max(crop.x1, media.x1), max(crop.y1, media.y1), min(crop.x2, media.x2), min(crop.y2, media.y2))
    for _ in range(int(page.rotation) // 90 % 4):
        box, shown = _turn(box), _turn(shown)
    return box.normalize(shown)


def _from_top(rect: Any) -> BoundingBox | None:
    """A PDF rectangle, any two opposite corners with y going up, as a box with y going down"""
    from pikepdf import Array

    if not isinstance(rect, Array) or len(rect) != 4 or not all(isinstance(value, int | Decimal) for value in rect):
        return None
    x1, y1, x2, y2 = (float(value) for value in rect)
    return BoundingBox(min(x1, x2), -max(y1, y2), max(x1, x2), -min(y1, y2))


def _turn(box: BoundingBox) -> BoundingBox:
    """A quarter turn clockwise"""
    return BoundingBox(-box.y2, box.x1, -box.y1, box.x2)


def _states(widget: 'Object') -> list[str]:
    """The names a button can take, one per appearance"""
    from pikepdf import Dictionary

    appearances = widget.get('/AP')
    looks = appearances.get('/N') if isinstance(appearances, Dictionary) else None
    if not isinstance(looks, Dictionary):
        return []
    return [_decode(key.encode(errors='surrogateescape')).removeprefix('/') for key in looks.keys()]


def _text(value: Any) -> str:
    """A text, a stream holding a long one, or a name without its slash; empty for anything else"""
    from pikepdf import Name, Stream, String

    if isinstance(value, Name):
        return _decode(bytes(value)).removeprefix('/')
    if isinstance(value, Stream):
        value = String(value.read_bytes())
    if not isinstance(value, String):
        return ''
    try:
        return str(value)
    except UnicodeDecodeError:
        return _decode(bytes(value))


def _decode(value: bytes) -> str:
    """PDF sets no encoding for names: UTF-8 is the recommended one, older writers use Latin-1"""
    try:
        return value.decode()
    except UnicodeDecodeError:
        return value.decode('latin-1')
