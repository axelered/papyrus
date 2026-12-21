from enum import StrEnum
from typing import Annotated

from pydantic import Field, StrictBool, StringConstraints

from server.types.common import (
    OPTIONS,
    OUTPUT,
    RESOLVED,
    ApiModel,
    OpRequest,
    OpResponse,
    OptionsModel,
    OutputMode,
    Source,
    SourceRequest,
)

MAX_VALUES = 1000
MAX_TEXT = 10_000

type FormText = Annotated[str, StringConstraints(strict=True, max_length=MAX_TEXT)]
type FormValue = FormText | StrictBool | list[FormText]


class FormFieldKind(StrEnum):
    TEXT = 'text'
    CHECKBOX = 'checkbox'
    RADIO = 'radio'
    CHOICE = 'choice'
    EDITABLE_CHOICE = 'editable_choice'
    MULTI_CHOICE = 'multi_choice'
    SIGNATURE = 'signature'


class FormFieldOption(ApiModel):
    value: str = Field(description='The value a form filling takes')
    label: str = Field(description='The text the form displays')


class FormFieldBox(ApiModel):
    page_index: int = Field(description='Position of the page in the document, from 0')
    bbox: tuple[float, float, float, float] = Field(
        description='`[x1, y1, x2, y2]` as fractions of the page as shown (cropped, rotated), from its top left'
    )


class FormField(ApiModel):
    name: str = Field(
        description='Full name, the names of its parents and its own joined by dots, e.g. `applicant.address.zip`'
    )
    kind: FormFieldKind = Field(
        description=(
            'What the field takes: a string for `text`, a boolean for `checkbox`, the name of one button for `radio`, '
            'one of `options` for `choice`, any string for `editable_choice`, a list of `options` for `multi_choice`, '
            'nothing for `signature`'
        )
    )
    value: str | bool | list[str] | None = Field(
        default=None,
        description=(
            'The current value, as a form filling takes it; omitted when the field holds none. A `checkbox` always '
            'has a boolean and a `multi_choice` always a list'
        ),
    )
    options: list[FormFieldOption] = Field(
        description='The buttons of a `radio` or the options of a choice, empty for the other kinds'
    )
    boxes: list[FormFieldBox] = Field(
        description='One per place the field shows, or per button of a `radio`; hidden ones have none'
    )


class FormFieldsOptions(OptionsModel):
    """No options yet; kept so later ones do not change the shape"""


class FormFieldsRequest(SourceRequest):
    options: FormFieldsOptions = Field(default_factory=FormFieldsOptions, description=OPTIONS)


class FormFieldsResponse(ApiModel):
    """No artifact is produced, so there is no `result` (specs/form.md)"""

    source: Source = Field(description='The input document')
    options: FormFieldsOptions = Field(description=RESOLVED)
    form_fields: list[FormField] = Field(description='The fields of the form, in form order')


class FillOptions(OptionsModel):
    """`values` is not one of them: options are echoed, and it is often personal data (specs/form.md)"""

    flatten: bool = Field(
        default=False,
        description='Turn the form fields into page content: they keep their appearance and can no longer be filled',
    )


class FillRequest(OpRequest):
    values: dict[str, FormValue] = Field(
        max_length=MAX_VALUES,
        description=(
            'The value of each form field to fill, by the full name `/v1/form-fields` lists; fields left out keep '
            'theirs. Nothing is written unless every value fits its field'
        ),
    )
    output: OutputMode = Field(default=OutputMode.FILE, description=OUTPUT)
    options: FillOptions = Field(default_factory=FillOptions, description=OPTIONS)


class FillResponse(OpResponse):
    options: FillOptions = Field(description=RESOLVED)
