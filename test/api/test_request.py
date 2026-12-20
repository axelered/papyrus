import asyncio
import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from fsspec import AbstractFileSystem

from server.api.output import respond, result_of
from server.api.request import op_context, openapi_body
from server.config import Config, LimitsConfig, LocationsConfig
from server.types.common import Encoding, FormatLabel, OpRequest, OpResponse, OptionsModel, OutputMode, Source
from server.utils.body import MAX_JSON_BODY


class EchoOptions(OptionsModel):
    delay: float = 0
    fail: bool = False
    upper_case: bool = False


class EchoRequest(OpRequest):
    output: OutputMode = OutputMode.FILE
    options: EchoOptions = EchoOptions()


class EchoResponse(OpResponse):
    options: EchoOptions


@pytest.fixture
def locations() -> LocationsConfig:
    return LocationsConfig()


@pytest.fixture
def config(config: Config, locations: LocationsConfig) -> Config:
    return config.model_copy(update={'locations': locations})


OBJECTS = pytest.mark.parametrize('locations', [LocationsConfig(objects=True)])


@pytest.fixture
def calls() -> list[str]:
    return []


@pytest.fixture
def echo(app: FastAPI, calls: list[str]) -> Iterator[TestClient]:
    """Op that copies the source to the output, exercising the whole request lifecycle"""

    @app.post('/echo', openapi_extra=openapi_body(EchoRequest))
    async def echo_route(request: Request):
        async with op_context(request, EchoRequest) as op:
            calls.append(op.model.source)
            materialized = await op.source.get(op.workspace)
            source = materialized.path
            await asyncio.sleep(op.model.options.delay)
            if op.model.options.fail:
                raise RuntimeError('boom')
            target = op.workspace.new_file(f'{source.stem}.txt')
            content = source.read_bytes()
            target.write_bytes(content.upper() if op.model.options.upper_case else content)
            response = EchoResponse(
                source=Source(uri=materialized.uri, name=source.name),
                options=op.model.options,
                result=result_of(target, FormatLabel.TXT),
            )
            return await respond(op, response, target, Encoding.UTF8)

    with TestClient(app, raise_server_exceptions=False) as client:
        yield client


def _metadata(**fields: object) -> dict[str, str]:
    return {'metadata': json.dumps(fields)}


def _leftovers(work_dir: Path) -> list[Path]:
    return list(work_dir.iterdir()) if work_dir.exists() else []


def test_multipart_upload_defaults_source_and_returns_file(echo: TestClient, work_dir: Path):
    response = echo.post('/echo', files={'file': ('notes.md', b'hello')})

    assert response.status_code == 200
    assert response.content == b'hello'
    assert response.headers['content-type'].startswith('text/plain')
    assert 'filename="notes.txt"' in response.headers['content-disposition']
    assert _leftovers(work_dir) == []


def test_multipart_metadata_references_named_part(echo: TestClient):
    response = echo.post(
        '/echo',
        data=_metadata(source='file://doc', output='json'),
        files={'doc': ('a.txt', b'named'), 'file': ('b.txt', b'other')},
    )

    assert response.json()['source'] == {'uri': 'file://doc', 'name': 'a.txt'}
    assert response.json()['result']['content'] == 'named'


@pytest.mark.parametrize(('count', 'status'), [(8, 200), (9, 400)])
def test_file_parts_are_capped(echo: TestClient, count: int, status: int):
    response = echo.post('/echo', files={'file': b'x', **{f'part{number}': b'x' for number in range(1, count)}})

    assert response.status_code == status


def test_wire_keys_are_camel_case(echo: TestClient):
    response = echo.post('/echo', data=_metadata(output='json', options={'upperCase': True}), files={'file': b'ab'})

    assert response.json()['options'] == {'delay': 0, 'fail': False, 'upperCase': True}
    assert response.json()['result']['content'] == 'AB'


def test_snake_case_keys_are_rejected(echo: TestClient):
    response = echo.post('/echo', data=_metadata(options={'upper_case': True}), files={'file': b'ab'})

    assert response.status_code == 422
    assert response.json()['errors'][0]['loc'] == ['options', 'upper_case']


def test_json_body_with_connector_source(echo: TestClient, s3_fs: AbstractFileSystem, work_dir: Path):
    s3_fs.pipe('bucket/in.html', b'<b>x</b>')

    response = echo.post('/echo', json={'source': 's3://store/bucket/in.html', 'output': 'json'})

    assert response.json()['result'] == {
        'name': 'in.txt',
        'size': 8,
        'mimeType': 'text/plain',
        'extension': 'txt',
        'label': 'txt',
        'group': 'text',
        'encoding': 'utf-8',
        'content': '<b>x</b>',
    }
    assert _leftovers(work_dir) == []


def test_destination_writes_result_and_returns_light_envelope(echo: TestClient, s3_fs: AbstractFileSystem):
    response = echo.post('/echo', data=_metadata(destination='s3://store/out/r.txt'), files={'file': b'stored'})

    assert response.json() == {
        'source': {'uri': 'file://file', 'name': 'upload'},
        'options': {'delay': 0, 'fail': False, 'upperCase': False},
        'result': {
            'uri': 's3://store/out/r.txt',
            'name': 'upload.txt',
            'size': 6,
            'mimeType': 'text/plain',
            'extension': 'txt',
            'label': 'txt',
            'group': 'text',
        },
    }
    assert s3_fs.cat('out/r.txt') == b'stored'


@OBJECTS
def test_location_objects_as_source_and_destination(echo: TestClient, s3_fs: AbstractFileSystem, s3_endpoint: str):
    s3_fs.pipe('bucket/in.txt', b'object')
    inline = {'type': 's3', 'endpoint': s3_endpoint, 'bucket': 'out', 'key': 'r.txt'}
    inline |= {'accessKeyId': 'test', 'secretAccessKey': 'test', 'region': 'eu-central-1'}

    response = echo.post(
        '/echo',
        json={
            'source': {'type': 's3', 'connector': 'store', 'bucket': 'bucket', 'key': 'in.txt'},
            'destination': inline,
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body['source']['uri'] == 's3://store/bucket/in.txt'
    assert body['result']['uri'] == f'{s3_endpoint}/out/r.txt'
    assert 'test' not in response.text.replace(s3_endpoint, '')
    assert s3_fs.cat('out/r.txt') == b'object'


@OBJECTS
def test_presigned_source_and_destination(echo: TestClient, s3_fs: AbstractFileSystem):
    s3_fs.pipe('bucket/in.txt', b'signed')
    source = s3_fs.url('bucket/in.txt', expires=60)
    destination = s3_fs.url('out/r.txt', expires=60, client_method='put_object')

    response = echo.post(
        '/echo',
        json={
            'source': {'type': 's3presigned', 'url': source},
            'destination': {'type': 's3presigned', 'url': destination},
        },
    )

    assert response.status_code == 200, response.text
    body = response.json()
    assert body['source']['uri'] == source.split('?')[0]
    assert 'fetch' not in body['source']
    assert body['result']['uri'] == destination.split('?')[0]
    assert 'Signature' not in response.text
    assert s3_fs.cat('out/r.txt') == b'signed'
    assert s3_fs.info('out/r.txt')['ContentType'] == 'text/plain'


@pytest.mark.parametrize(
    'source',
    [
        {'type': 's3', 'connector': 'store', 'bucket': 'bucket', 'key': 'in.txt'},
        {'type': 's3presigned', 'url': 'https://s3.test/bucket/in.txt?X-Amz-Signature=x'},
    ],
)
def test_location_objects_are_forbidden_by_default(echo: TestClient, calls: list[str], source: dict):
    response = echo.post('/echo', json={'source': source})

    assert (response.status_code, response.json()['code']) == (403, 'location_forbidden')
    assert calls == []


@OBJECTS
@pytest.mark.parametrize(
    ('source', 'loc'),
    [
        ({'type': 's3', 'connector': 'store', 'region': 'x', 'bucket': 'b', 'key': 'k'}, ['source', 's3']),
        ({'type': 's3', 'bucket': 'b', 'key': 'k', 'accessKeyId': 'id'}, ['source', 's3']),
        ({'type': 's3', 'bucket': 'b/c', 'key': 'k'}, ['source', 's3', 'bucket']),
        ({'type': 's3', 'bucket': 'b', 'key': 'k', 'access_key_id': 'id'}, ['source', 's3', 'access_key_id']),
        ({'type': 'gcs', 'bucket': 'b', 'key': 'k'}, ['source']),
        (5, ['source']),
    ],
)
def test_invalid_location_objects(echo: TestClient, source: object, loc: list[str]):
    response = echo.post('/echo', json={'source': source})

    assert (response.status_code, response.json()['code']) == (422, 'validation_error')
    assert loc in [error['loc'] for error in response.json()['errors']]
    assert 'id' not in json.dumps([error['msg'] for error in response.json()['errors']])


@pytest.mark.parametrize(
    ('destination', 'status', 'code'),
    [
        ('https://example.com/r.txt', 403, 'location_forbidden'),
        ('s3://unknown/out/r.txt', 422, 'unknown_connector'),
        ('s3://store/out', 422, 'unsupported_uri'),
    ],
)
def test_invalid_destination_fails_before_processing(
    echo: TestClient, calls: list[str], destination: str, status: int, code: str
):
    response = echo.post('/echo', data=_metadata(destination=destination), files={'file': b'x'})

    assert (response.status_code, response.json()['code']) == (status, code)
    assert calls == []


@pytest.mark.parametrize(
    ('kwargs', 'detail'),
    [
        ({'data': {'metadata': '{bad'}, 'files': {'file': b'x'}}, 'not valid JSON'),
        ({'data': {'metadata': '[1]'}, 'files': {'file': b'x'}}, 'JSON object'),
        ({'data': {'width': '10'}, 'files': {'file': b'x'}}, 'unexpected form field'),
        ({'content': b'[]', 'headers': {'content-type': 'application/json'}}, 'JSON object'),
        ({'data': _metadata(source='file://missing'), 'files': {'file': b'x'}}, 'missing file part'),
    ],
)
def test_rejects_malformed_requests(echo: TestClient, kwargs: dict, detail: str):
    response = echo.post('/echo', **kwargs)

    assert response.status_code == 422
    assert detail in response.json()['detail']


def test_model_validation_errors_are_listed(echo: TestClient):
    response = echo.post('/echo', json={'source': 's3://store/a', 'output': 'xml', 'extra': 1})

    body = response.json()
    assert response.status_code == 422
    assert body['code'] == 'validation_error'
    assert {tuple(error['loc']) for error in body['errors']} == {('output',), ('extra',)}


def test_missing_source_without_file_part(echo: TestClient):
    response = echo.post('/echo', data=_metadata(output='json'), files={'other': b'x'})

    assert response.json()['errors'][0]['loc'] == ['source']


def test_json_body_cannot_reference_parts(echo: TestClient):
    response = echo.post('/echo', json={'source': 'file://file'})

    assert response.json()['code'] == 'unsupported_uri'


def test_rejects_other_content_types(echo: TestClient):
    response = echo.post('/echo', content=b'raw', headers={'content-type': 'application/pdf'})

    assert response.status_code == 415
    assert response.json()['code'] == 'unsupported_media_type'


def test_rejects_oversized_upload(echo: TestClient, app: FastAPI, work_dir: Path):
    app.state.config = Config(limits=LimitsConfig(tmp_dir=work_dir, max_file_size=4))

    response = echo.post('/echo', files={'file': b'12345'})

    assert response.status_code == 413
    assert response.json()['code'] == 'payload_too_large'
    assert _leftovers(work_dir) == []


def test_rejects_oversized_json_body(echo: TestClient):
    response = echo.post('/echo', content=b' ' * (1024 * 1024 + 1), headers={'content-type': 'application/json'})

    assert response.status_code == 413
    assert response.json()['code'] == 'payload_too_large'


def test_body_limit_rejects_declared_oversized_multipart(echo: TestClient, app: FastAPI, work_dir: Path):
    app.state.config = Config(limits=LimitsConfig(tmp_dir=work_dir, max_file_size=4))

    response = echo.post('/echo', files={'file': b'x' * (MAX_JSON_BODY + 8)})

    assert response.status_code == 413
    assert response.json()['code'] == 'payload_too_large'
    assert response.json()['detail'] == f'request body exceeds {4 + MAX_JSON_BODY} bytes'
    assert _leftovers(work_dir) == []


def test_body_limit_counts_bodies_without_content_length(echo: TestClient, app: FastAPI, work_dir: Path):
    app.state.config = Config(limits=LimitsConfig(tmp_dir=work_dir, max_file_size=4))
    boundary = 'limit'
    head = f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="a"\r\n\r\n'.encode()

    def chunked() -> Iterator[bytes]:
        yield head
        for _ in range(4):
            yield b'x' * MAX_JSON_BODY
        yield f'\r\n--{boundary}--\r\n'.encode()

    response = echo.post(
        '/echo', content=chunked(), headers={'content-type': f'multipart/form-data; boundary={boundary}'}
    )

    assert response.status_code == 413
    assert response.json()['code'] == 'payload_too_large'
    assert response.json()['detail'] == 'Content Too Large'
    assert _leftovers(work_dir) == []


def test_upload_within_body_limit_still_has_the_file_limit(echo: TestClient, app: FastAPI, work_dir: Path):
    app.state.config = Config(limits=LimitsConfig(tmp_dir=work_dir, max_file_size=4))

    response = echo.post('/echo', data=_metadata(), files={'file': b'12345'})

    assert response.status_code == 413
    assert response.json()['detail'] == 'upload exceeds 4 bytes'


def test_rejects_oversized_metadata(echo: TestClient):
    response = echo.post('/echo', data={'metadata': ' ' * (MAX_JSON_BODY + 1)}, files={'file': b'x'})

    assert response.status_code == 400
    assert response.json()['code'] == 'bad_request'


def test_queue_full_rejects_without_processing(echo: TestClient, app: FastAPI, calls: list[str]):
    app.state.admission.in_flight = app.state.admission.limit

    response = echo.post('/echo', files={'file': b'x'})

    assert response.status_code == 503
    assert response.headers['retry-after'] == '2'
    assert calls == []


def test_deadline_exceeded(echo: TestClient, app: FastAPI, work_dir: Path):
    app.state.config = Config(limits=LimitsConfig(tmp_dir=work_dir, deadline=0.05))

    response = echo.post('/echo', data=_metadata(options={'delay': 1}), files={'file': b'x'})

    assert response.status_code == 504
    assert response.json()['code'] == 'deadline_exceeded'
    assert _leftovers(work_dir) == []
    assert app.state.admission.in_flight == 0


def test_failure_releases_slot_and_workspace(echo: TestClient, app: FastAPI, work_dir: Path):
    response = echo.post('/echo', data=_metadata(options={'fail': True}), files={'file': b'x'})

    assert response.status_code == 500
    assert _leftovers(work_dir) == []
    assert app.state.admission.in_flight == 0


def test_openapi_documents_both_transports(echo: TestClient):
    spec = echo.get('/openapi.json').json()
    body = spec['paths']['/echo']['post']['requestBody']['content']

    assert set(body) == {'application/json', 'multipart/form-data'}
    assert body['application/json']['schema'] == {'$ref': '#/components/schemas/EchoRequest'}
    assert spec['components']['schemas']['EchoOptions']['properties']['upperCase']
