from enum import StrEnum

from pydantic import Field

from server.types.common import OPTIONS, RESOLVED, ApiModel, OptionsModel, Source, SourceRequest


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
