"""The SDK mirrors the API contract: a change only on the server fails here (specs/sdk-python.md)"""

import inspect
from enum import StrEnum
from typing import Any, Literal, get_args, get_origin, get_type_hints

import pytest
from papyrus_sdk import AsyncPapyrus, MergeSource, Papyrus, models
from pydantic.alias_generators import to_camel, to_pascal

# facts of the schema the client does not mirror: bounds are the server's, texts are not part of the contract
_IGNORED = {'title', 'description', 'minimum', 'maximum', 'minLength', 'maxLength', 'pattern', 'additionalProperties'}
# request envelopes and the values in them (wire.py builds them, `MergeSource` from any input form) and `GET /`, which
# the SDK does not call
_NOT_MIRRORED = {'FormText', 'FormValue', 'HelloResponse', 'MergeSource', 'OutputMode'}

MODELS = {
    name: value
    for name, value in vars(models).items()
    if isinstance(value, type) and value.__module__ == models.__name__ and name not in {'ApiModel', 'FileInfo'}
}
BASES = {'TracedModel', 'OpModel', 'OpResponse', 'BlockBase'}


@pytest.fixture
def components(openapi: dict[str, Any]) -> dict[str, Any]:
    """Schemas reachable from the paths, from `GET /openapi.json` of the server under test"""
    schemas = openapi['components']['schemas']
    found: dict[str, Any] = {}
    pending = _refs(openapi['paths'])
    while pending:
        name = pending.pop()
        if name not in found:
            found[name] = schemas[name]
            pending |= _refs(schemas[name])
    return found


def _refs(value: Any) -> set[str]:
    if isinstance(value, list):
        return {name for item in value for name in _refs(item)}
    if not isinstance(value, dict):
        return set()
    own = {value['$ref'].rsplit('/', 1)[-1]} if isinstance(value.get('$ref'), str) else set()
    return own | {name for item in value.values() for name in _refs(item)}


def _normalize(value: Any) -> Any:
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    if not isinstance(value, dict):
        return value
    if '$ref' in value:
        value = {**value, '$ref': value['$ref'].rsplit('/', 1)[-1]}
    if isinstance(value.get('mapping'), dict):
        # discriminator targets, `#/$defs/` here and `#/components/schemas/` on the server
        value = {**value, 'mapping': {key: ref.rsplit('/', 1)[-1] for key, ref in value['mapping'].items()}}
    if 'anyOf' in value:
        # the server nests the locators, a `oneOf`, in the nullable union
        value = {**value, 'anyOf': [option for item in value['anyOf'] for option in item.get('oneOf', [item])]}
    return {
        key: _normalize(item)
        for key, item in value.items()
        if key not in _IGNORED and not (key == 'default' and item is None)
    }


def _fields(schema: dict[str, Any]) -> dict[str, Any]:
    return {name: _normalize(value) for name, value in schema.get('properties', {}).items()}


def _mirror(name: str) -> dict[str, Any]:
    return MODELS[name].model_json_schema(by_alias=True)


def test_every_component_is_mirrored(components: dict[str, Any]):
    expected = {name for name in components if not name.endswith('Request')} - _NOT_MIRRORED

    assert set(MODELS) - BASES == expected, 'update sdk/python/papyrus_sdk/models.py'


@pytest.mark.parametrize('name', sorted(n for n, m in MODELS.items() if issubclass(m, StrEnum)))
def test_enums_match(components: dict[str, Any], name: str):
    assert [member.value for member in MODELS[name]] == components[name]['enum']


@pytest.mark.parametrize('name', sorted(n for n, m in MODELS.items() if not issubclass(m, StrEnum) and n not in BASES))
def test_models_match(components: dict[str, Any], name: str):
    mine, theirs = _mirror(name), components[name]
    fields, expected = _fields(mine), _fields(theirs)
    # added by the SDK from a header; the codes of `Problem` stay open so new ones are not rejected
    fields.pop('requestId', None)
    if name == 'Problem':
        expected['code'].pop('enum')

    assert fields == expected, f'update {name} in sdk/python/papyrus_sdk/models.py'
    assert set(mine.get('required', [])) == set(theirs.get('required', []))


OPS = ['markdown', 'render', 'thumbnail', 'screenshot', 'convert', 'split', 'merge', 'inspect', 'form_fields', 'fill']
# how a document is passed and the call itself, not options of the operation
_INPUT = {'document', 'documents', 'source', 'file', 'filename', 'url', 'timeout'}


def _parameters(operation: str) -> set[str]:
    return set(inspect.signature(getattr(Papyrus, operation)).parameters) - {'self'} - _INPUT


def test_every_operation_has_a_method(openapi: dict[str, Any]):
    paths = openapi['paths']

    assert {path for path in paths if path.startswith('/v1/')} == {
        f'/v1/{operation.replace("_", "-")}' for operation in OPS
    }


@pytest.mark.parametrize('operation', OPS)
def test_parameters_match_the_request(components: dict[str, Any], operation: str):
    prefix = to_pascal(operation)
    request = components[f'{prefix}Request']['properties']
    options = components[f'{prefix}Options'].get('properties', {})
    expected = set(options) | ({'destination', 'ranges', 'values'} & set(request))

    assert {to_camel(name) for name in _parameters(operation)} == expected, 'update sdk/python/papyrus_sdk/client.py'
    # `output` is fixed to json, everything else of the envelope has a parameter
    assert set(request) <= {'source', 'sources', 'options', 'output', 'destination', 'ranges', 'values'}


def test_merge_sources_match(components: dict[str, Any]):
    forms = {'document', 'source', 'file', 'filename'}
    mine = {to_camel(name) for name in set(inspect.signature(MergeSource).parameters) - forms}

    assert mine == set(components['MergeSource']['properties']) - {'source'}, (
        'update MergeSource in papyrus_sdk/wire.py'
    )


@pytest.mark.parametrize('operation', OPS)
def test_literals_match_their_enum(operation: str):
    for annotation in get_type_hints(getattr(Papyrus, operation)).values():
        enums = [arg for arg in get_args(annotation) if isinstance(arg, type) and issubclass(arg, StrEnum)]
        literals = [arg for arg in get_args(annotation) if get_origin(arg) is Literal]
        assert [get_args(literal) for literal in literals] == [tuple(enum) for enum in enums]


def _public(client: type) -> dict[str, inspect.Signature]:
    methods = inspect.getmembers(client, inspect.isfunction)
    return {name: inspect.signature(method) for name, method in methods if not name.startswith('_')}


def test_both_clients_have_the_same_methods_and_parameters():
    mine, theirs = _public(Papyrus), _public(AsyncPapyrus)
    close, aclose = mine.pop('close'), theirs.pop('aclose')

    assert close.parameters == aclose.parameters
    assert set(mine) == set(theirs)
    for name, signature in mine.items():
        # uploads are typed narrower in the async client
        for ours, other in zip(signature.parameters.values(), theirs[name].parameters.values(), strict=True):
            narrowed = {'document', 'documents', 'file'}
            assert (ours.name, ours.kind, ours.default) == (other.name, other.kind, other.default)
            assert ours.name in narrowed or ours.annotation == other.annotation
        assert signature.return_annotation == theirs[name].return_annotation
        assert inspect.iscoroutinefunction(getattr(AsyncPapyrus, name))
