from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from server.errors import UnsupportedForm
from server.types.form import FormField, FormFieldKind, FormFieldOption
from server.utils.pdf import count_pages, field_lineage, pdf_problems

if TYPE_CHECKING:
    from pikepdf import Object, Pdf

_OFF = 'Off'


@dataclass
class _Field:
    """One form field and the widgets that show it, itself when it has only one"""

    node: 'Object'
    kind: FormFieldKind
    widgets: 'list[Object]'


def read_form_fields(source: str) -> tuple[list[FormField], int]:
    """Pool worker: the form fields of a PDF in form order, and its page count"""
    import pikepdf

    with pdf_problems('reading the form'), pikepdf.open(source) as document:
        count = count_pages(document)
        fields = [
            FormField(name=name, kind=field.kind, value=_value(field), options=_options(field))
            for name, field in _form(document).items()
        ]
        return fields, count


def _form(document: 'Pdf') -> dict[str, _Field]:
    """The form fields by full name; refuses a form that cannot be filled"""
    from pikepdf import Dictionary

    form = document.Root.get('/AcroForm')
    if not isinstance(form, Dictionary):
        form = Dictionary()
    # first: a dynamic XFA form can have no fields
    if '/XFA' in form:
        raise UnsupportedForm('the PDF is an XFA form, only AcroForm forms are supported')
    fields = _walk(form)
    if not fields:
        raise UnsupportedForm('the PDF has no form fields')
    if any(field.kind == FormFieldKind.SIGNATURE and _get(field.node, '/V') is not None for field in fields.values()):
        raise UnsupportedForm('the PDF is signed, filling it would invalidate the signature')
    return fields


def _walk(form: 'Object') -> dict[str, _Field]:
    """Walks the tree: `Pdf.acroform` sorts by object number and leaves out the fields without a widget"""
    from pikepdf import Array, Dictionary

    fields: dict[str, _Field] = {}
    seen: set[tuple[int, int]] = set()

    def dictionaries(items: Any) -> 'list[Object]':
        return [item for item in items if isinstance(item, Dictionary)] if isinstance(items, Array) else []

    pending = [(node, '') for node in reversed(dictionaries(form.get('/Fields')))]
    while pending:
        node, parent = pending.pop()
        if node.is_indirect:
            if node.objgen in seen:
                continue
            seen.add(node.objgen)
        name = '.'.join(filter(None, (parent, _text(node.get('/T', '')))))
        kids = dictionaries(node.get('/Kids'))
        if any('/T' in kid or '/Kids' in kid for kid in kids):
            pending.extend((kid, name) for kid in reversed(kids))
            continue
        kind = _kind(node)
        if not name or kind is None:
            continue
        # some writers repeat a field instead of giving it several widgets
        fields.setdefault(name, _Field(node, kind, [])).widgets.extend(kids or [node])
    return fields


def _get(node: 'Object', key: str) -> Any:
    """An entry of the field, or the one it inherits"""
    return next((item[key] for item in field_lineage(node) if key in item), None)


def _kind(node: 'Object') -> FormFieldKind | None:
    """None for what holds no value: a push button, or a node that only groups fields"""
    from pikepdf import FormFieldFlag, Name

    flags = int(_get(node, '/Ff') or 0)
    match _get(node, '/FT'):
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

    stored = _get(field.node, '/V')
    values = [_text(item) for item in (stored if isinstance(stored, Array) else [stored]) if item is not None]
    value = values[0] if values else ''
    match field.kind:
        case FormFieldKind.CHECKBOX:
            return value not in ('', _OFF)
        case FormFieldKind.MULTI_CHOICE:
            return values
        case FormFieldKind.RADIO if value == _OFF:
            return None
    return value or None


def _options(field: _Field) -> list[FormFieldOption]:
    from pikepdf import Array

    if field.kind == FormFieldKind.RADIO:
        states = dict.fromkeys(state for widget in field.widgets for state in _states(widget) if state != _OFF)
        return [FormFieldOption(value=state, label=state) for state in states]
    if field.kind not in (FormFieldKind.CHOICE, FormFieldKind.EDITABLE_CHOICE, FormFieldKind.MULTI_CHOICE):
        return []
    # an option is its value, or a pair of value and label
    pairs = [item if isinstance(item, Array) else [item, item] for item in _get(field.node, '/Opt') or []]
    return [FormFieldOption(value=_text(value), label=_text(label)) for value, label in pairs]


def _states(widget: 'Object') -> list[str]:
    """The names a button can take, one per appearance"""
    from pikepdf import Dictionary

    looks = widget.get('/AP', {}).get('/N')
    if not isinstance(looks, Dictionary):
        return []
    return [_decode(key.encode(errors='surrogateescape')).removeprefix('/') for key in looks.keys()]


def _text(value: Any) -> str:
    """A text, a stream holding a long one, or a name without its slash"""
    from pikepdf import Name, Stream, String

    if isinstance(value, Name):
        return _decode(bytes(value)).removeprefix('/')
    if isinstance(value, Stream):
        value = String(value.read_bytes())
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
