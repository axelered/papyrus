from collections.abc import Container, Iterator
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from server.blocks.bbox import BoundingBox
from server.errors import InvalidFormValues, UnsupportedForm
from server.types.form import FormField, FormFieldBox, FormFieldKind, FormFieldOption, FormValue
from server.utils.pdf import count_pages, field_lineage, is_widget, page_widgets, pdf_problems

if TYPE_CHECKING:
    from pikepdf import Object, Page, Pdf

_OFF = 'Off'
_INHERITED = ('/FT', '/Ff', '/V', '/Opt', '/MaxLen')
_CHOICES = (FormFieldKind.CHOICE, FormFieldKind.EDITABLE_CHOICE, FormFieldKind.MULTI_CHOICE)
# annotation flags of a widget that is not shown on screen: Hidden and NoView
_NOT_SHOWN = 1 << 1 | 1 << 5


@dataclass
class _Field:
    """One form field, with the entries it holds or inherits, the widgets that show it and the nodes with its value"""

    kind: FormFieldKind
    entries: 'dict[str, Object]'
    widgets: 'list[Object]'
    nodes: 'list[Object]'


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


def fill_pdf_form(source: str, values: dict[str, FormValue], target: str, flatten: bool) -> int:
    """Pool worker: writes the PDF with `values` in its form fields to `target` and returns its page count

    With `flatten` the form fields become page content.
    """
    import pikepdf

    with pdf_problems('filling the form'), pikepdf.open(source) as document:
        count = count_pages(document)
        form = _fillable_fields(document)
        refused = [
            f'`{name}` {reason}' for name, value in values.items() if (reason := _refusal(form.get(name), value))
        ]
        if refused:
            # a name can hold half a surrogate pair, which no response can carry
            raise InvalidFormValues('; '.join(refused).encode(errors='replace').decode())
        for name, value in values.items():
            _write(form[name], value)
            _draw(document, form[name], value)
        if flatten:
            _draw_missing(document, form, values)
            _flatten(document)
        else:
            document.Root.AcroForm.NeedAppearances = True
        document.save(target)
        return count


def _refusal(field: _Field | None, value: FormValue) -> str | None:
    """Why the field does not take the value, without repeating it: it can be personal data"""
    if field is None:
        return 'is not a form field'
    options = [option.value for option in _options(field)]
    match field.kind:
        case FormFieldKind.TEXT:
            return _text_refusal(field, value)
        case FormFieldKind.CHECKBOX if not isinstance(value, bool):
            return 'takes a boolean'
        case FormFieldKind.CHECKBOX if value and not _on_states(field):
            return 'has no appearance to show it ticked'
        case FormFieldKind.RADIO if value not in options:
            return 'takes the name of one of its buttons'
        case FormFieldKind.CHOICE if value not in options:
            return 'takes one of its options'
        case FormFieldKind.EDITABLE_CHOICE if not isinstance(value, str):
            return 'takes a string'
        case FormFieldKind.MULTI_CHOICE if not isinstance(value, list) or not set(value) <= set(options):
            return 'takes a list of its options'
        case FormFieldKind.SIGNATURE:
            return 'is a signature and takes no value'
    return None


def _text_refusal(field: _Field, value: FormValue) -> str | None:
    from pikepdf import FormFieldFlag

    if not isinstance(value, str):
        return 'takes a string'
    limit = field.entries.get('/MaxLen')
    if isinstance(limit, int | Decimal) and len(value) > limit:
        return f'takes at most {limit} characters'
    if ('\n' in value or '\r' in value) and not _flags(field.entries.get('/Ff')) & FormFieldFlag.tx_multiline:
        return 'takes a single line'
    return None


def _write(field: _Field, value: FormValue) -> None:
    from pikepdf import Array, String

    # a value left on a widget would hide the new one
    for widget in field.widgets:
        if '/V' in widget:
            del widget['/V']
    if field.kind in (FormFieldKind.CHECKBOX, FormFieldKind.RADIO):
        _press(field, value)
        return
    for node in field.nodes:
        node.V = Array([String(item) for item in value]) if isinstance(value, list) else String(value)
        # the same value again, as rich text and as positions in the options
        for key in ('/RV', '/I'):
            if key in node:
                del node[key]


def _draw(document: 'Pdf', field: _Field, value: FormValue) -> None:
    """Draws a text or a single choice where the field shows; buttons have their own appearances"""
    match field.kind:
        case FormFieldKind.TEXT:
            _draw_text(document, field)
        case FormFieldKind.CHOICE | FormFieldKind.EDITABLE_CHOICE:
            _draw_choice(field, value)
    # todo: draw a `multi_choice`, qpdf draws one pick only and the old look stays until a viewer redraws it


def _draw_text(document: 'Pdf', field: _Field) -> None:
    from pikepdf import AcroFormField, Annotation
    from pikepdf.form import ExtendedAppearanceStreamGenerator

    # draws multiline and comb text too, which qpdf draws as one plain line
    # todo: wrap long lines when the font has no widths, pikepdf breaks only at line breaks then
    generator = ExtendedAppearanceStreamGenerator(document, document.acroform)
    for widget in field.widgets:
        try:
            generator.generate_text(AcroFormField(widget))
        except (AttributeError, LookupError, RuntimeError, TypeError, ValueError):
            # no usable font, text outside its encoding, or a comb without its number of cells
            AcroFormField(widget).generate_appearance(Annotation(widget))


def _draw_choice(field: _Field, value: str) -> None:
    from pikepdf import AcroFormField, Annotation, Array, String

    labels = {option.value: option.label for option in _options(field)}
    # qpdf draws the stored value and only plain options: the widget holds the labels while it draws
    shown = {'/V': String(labels.get(value, value)), '/Opt': Array([String(label) for label in labels.values()])}
    for widget in field.widgets:
        original = {key: widget.get(key) for key in shown}
        for key, entry in shown.items():
            widget[key] = entry
        AcroFormField(widget).generate_appearance(Annotation(widget))
        for key, entry in original.items():
            if entry is None:
                del widget[key]
            else:
                widget[key] = entry


def _draw_missing(document: 'Pdf', form: dict[str, _Field], filled: Container[str]) -> None:
    """Draws the fields not in `filled` as a viewer would: without an appearance, or all when the form asks for it

    Not left to qpdf: it draws the stored value of a choice, not its label, and multiline text as one line.
    """
    from pikepdf import String

    redraw = document.Root.AcroForm.get('/NeedAppearances') is True
    done = {widget.objgen for name, field in form.items() if name in filled for widget in field.widgets}
    for field in _shown_fields(document, form):
        widgets = [widget for widget in field.widgets if widget.objgen not in done]
        if not widgets:
            continue
        done.update(widget.objgen for widget in widgets)
        value = _value(field)
        if field.kind in (FormFieldKind.CHECKBOX, FormFieldKind.RADIO):
            # a ticked box without an appearance for it has nothing to show
            if redraw and '/V' in field.entries and (value is not True or _on_states(field)):
                _press(replace(field, widgets=widgets), value)
            continue
        widgets = [widget for widget in widgets if redraw or '/AP' not in widget]
        if field.kind == FormFieldKind.TEXT:
            for widget in widgets:
                # pikepdf draws no text kept in a stream
                widget.V = String(value or '')
        _draw(document, replace(field, widgets=widgets), value or '')


def _shown_fields(document: 'Pdf', form: dict[str, _Field]) -> Iterator[_Field]:
    """The fields of `form`, then the ones it leaves out: without a name, with a name taken, or only on a page"""
    yield from form.values()
    yield from (field for _, field in _walk(document.Root.AcroForm))
    for page in document.pages:
        for index, widget in enumerate(page.obj.get('/Annots', [])):
            if not is_widget(widget):
                continue
            if not widget.is_indirect:
                # qpdf draws no widget stored inside the page
                widget = page.obj.Annots[index] = document.make_indirect(widget)
            lineage = reversed(field_lineage(widget))
            entries = {key: node[key] for node in lineage for key in _INHERITED if node.get(key) is not None}
            if kind := _kind(entries):
                yield _Field(kind, entries, [widget], [widget])


def _flatten(document: 'Pdf') -> None:
    """Turns the printed widgets into page content and drops the form; comments and links stay as they are"""
    from pikepdf import Array

    nodes = _nodes(document)
    others = []
    for page in document.pages:
        items = page.obj.get('/Annots')
        others.append([item for item in items if not is_widget(item)] if isinstance(items, Array) else [])
        # qpdf flattens every annotation, and deletes the comments that do not print
        page.obj.Annots = Array(page_widgets(page))
    # qpdf flattens nothing while the form asks to be drawn
    document.Root.AcroForm.NeedAppearances = False
    document.flatten_annotations('print')
    for page, items in zip(document.pages, others, strict=True):
        # replaced also when empty: qpdf leaves the widgets without an appearance
        page.obj.Annots = Array(items)
    # the tags of a page can still point to a field, and keep its value in the file
    for node in nodes:
        for key in list(node.keys()):
            del node[key]


def _nodes(document: 'Pdf') -> 'list[Object]':
    """Every field, group and widget of the document"""
    pending = _dictionaries(document.Root.AcroForm.get('/Fields'))
    pending += [node for page in document.pages for widget in page_widgets(page) for node in field_lineage(widget)]
    nodes = {}
    while pending:
        node = pending.pop()
        if node.is_indirect and node.objgen not in nodes:
            nodes[node.objgen] = node
            pending += _dictionaries(node.get('/Kids'))
    return list(nodes.values())


def _press(field: _Field, value: str | bool) -> None:
    """Selects a button of a radio group, or ticks and clears a checkbox"""
    from pikepdf import Name

    state = value
    if isinstance(value, bool):
        on = _on_states(field)
        current = _text(field.entries.get('/V'))
        # a checkbox can have several boxes, each with its own state: a ticked one stays
        state = (current if current in on else on[0]) if value else _OFF
    pressed = Name.Off
    for widget in field.widgets:
        key = _states(widget).get(state) if state != _OFF else None
        widget.AS = Name.Off if key is None else _name(key)
        if key is not None:
            pressed = widget.AS
    for node in field.nodes:
        node.V = pressed


def _name(key: str) -> 'Object':
    """`Name` takes only valid UTF-8, the names of older writers are Latin-1"""
    from pikepdf import Object

    return Object.parse(b'/' + b''.join(b'#%02X' % byte for byte in key[1:].encode(errors='surrogateescape')))


def _on_states(field: _Field) -> list[str]:
    return list(dict.fromkeys(state for widget in field.widgets for state in _states(widget) if state != _OFF))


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
        if first is not field and field.kind == first.kind:
            first.widgets.extend(field.widgets)
            first.nodes.extend(field.nodes)
            if '/V' in field.entries:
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
            yield name, _Field(kind, entries, kids or [node], [node])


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
        return [FormFieldOption(value=state, label=state) for state in _on_states(field)]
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


def _states(widget: 'Object') -> dict[str, str]:
    """The names a button can take, one per appearance, with the key of each in the PDF"""
    from pikepdf import Dictionary

    appearances = widget.get('/AP')
    looks = appearances.get('/N') if isinstance(appearances, Dictionary) else None
    if not isinstance(looks, Dictionary):
        return {}
    return {_decode(key.encode(errors='surrogateescape')).removeprefix('/'): key for key in looks.keys()}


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
