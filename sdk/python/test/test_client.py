"""Requests, configuration, errors and retries of the sync client over a mock transport"""

import base64
import io
import json
import os
from email import message_from_bytes
from email.policy import HTTP
from pathlib import Path
from typing import Any

import httpx
import pytest
from papyrus_sdk import (
    APIError,
    ChunkingOptions,
    ConnectionFailed,
    CutRange,
    Encoding,
    InvalidResponse,
    MergeSource,
    OcrOptions,
    Papyrus,
    ReadMode,
    S3Locator,
    S3PresignedLocator,
    TimedOut,
    WaitUntil,
    __version__,
)
from support import PNG, Server, problem

INSPECTED = {'source': {'uri': 'file://file'}, 'options': {}, 'checks': {}}
URL = 'https://axelered.com'


def _papyrus(handler: Server, **options: Any) -> Papyrus:
    options = {'base_url': 'http://papyrus', 'api_key': 'dev', **options}
    return Papyrus(**options, http_client=httpx.Client(transport=httpx.MockTransport(handler)))


OK = httpx.Response(200, json=INSPECTED)


# - - - requests


def test_request_headers_and_url():
    server = Server(OK)

    _papyrus(server, base_url='http://papyrus/prefix/').inspect(URL)

    request = server.requests[0]
    assert str(request.url) == 'http://papyrus/prefix/v1/inspect'
    assert request.headers['authorization'] == 'Bearer dev'
    assert request.headers['user-agent'] == f'papyrus-sdk/{__version__}'


def test_only_set_options_are_sent():
    server = Server(httpx.Response(500))

    for call in (
        lambda c: c.inspect(URL),
        lambda c: c.markdown(URL, chunking=ChunkingOptions(max_tokens=99)),
        lambda c: c.markdown(URL, read_mode='ocr', page_range='1-2', blocks=True, images='embed'),
        lambda c: c.screenshot(URL, full_page=False, destination='s3://prod/a.png'),
    ):
        with pytest.raises(APIError):
            call(_papyrus(server))

    assert [json.loads(request.content) for request in server.requests] == [
        {'source': URL, 'options': {}},
        {'source': URL, 'options': {'chunking': {'maxTokens': 99}}, 'output': 'json'},
        {
            'source': URL,
            'options': {'readMode': 'ocr', 'pageRange': '1-2', 'blocks': True, 'images': 'embed'},
            'output': 'json',
        },
        {'source': URL, 'options': {'fullPage': False}, 'output': 'json', 'destination': 's3://prod/a.png'},
    ]


def test_cut_sends_ranges_outside_the_options():
    server = Server(httpx.Response(500))

    with pytest.raises(APIError):
        _papyrus(server, max_retries=0).cut(URL, ranges=['1-3', '4'])

    assert json.loads(server.requests[0].content) == {
        'source': URL,
        'ranges': [{'pageRange': '1-3'}, {'pageRange': '4'}],
        'options': {},
        'output': 'json',
    }


def test_cut_sends_the_destination_of_each_range():
    server = Server(problem(422, 'validation_error'))
    inline = S3Locator(type='s3', bucket='docs', key='b.pdf', access_key_id='id', secret_access_key='secret')
    ranges = [
        CutRange('1', destination='s3://prod/docs/a.pdf'),
        CutRange('2', destination=inline),
        CutRange('3'),
        '4',
    ]

    with pytest.raises(APIError):
        _papyrus(server).cut(URL, ranges=ranges)

    assert json.loads(server.requests[0].content)['ranges'] == [
        {'pageRange': '1', 'destination': 's3://prod/docs/a.pdf'},
        {
            'pageRange': '2',
            'destination': {
                'type': 's3',
                'bucket': 'docs',
                'key': 'b.pdf',
                'accessKeyId': 'id',
                'secretAccessKey': 'secret',
            },
        },
        {'pageRange': '3'},
        {'pageRange': '4'},
    ]
    assert 'secret' not in repr(ranges)


def test_cut_results_at_their_destinations():
    uri = 's3://prod/docs/a.pdf'
    body = {
        'source': {'uri': URL, 'pageCount': 2},
        'options': {},
        'results': [{'uri': uri, 'pageRange': '1', **_result('in-1.pdf', 'application/pdf', group='document')}],
    }

    response = _papyrus(Server(httpx.Response(200, json=body))).cut(URL, ranges=[CutRange('1', destination=uri)])

    assert [(result.uri, result.page_range) for result in response.results] == [(uri, '1')]
    with pytest.raises(ValueError, match=uri):
        _ = response.results[0].data


def test_cut_takes_a_list_of_ranges():
    server = Server(OK)

    with pytest.raises(TypeError, match='list of page ranges'):
        _papyrus(server).cut(URL, ranges='1-3')

    assert server.requests == []


def test_fill_sends_the_values_as_they_are():
    server = Server(problem(422, 'validation_error'))
    values = {'name': '', 'privacy': False, 'languages': [], 'applicant.home_city': 'Rome'}

    with pytest.raises(APIError):
        _papyrus(server).fill(URL, values=values, destination='s3://prod/ada.pdf')
    with pytest.raises(APIError):
        _papyrus(server).fill(b'%PDF', values={}, flatten=False)

    assert json.loads(server.requests[0].content) == {
        'source': URL,
        'values': values,
        'options': {},
        'output': 'json',
        'destination': 's3://prod/ada.pdf',
    }
    metadata, files = _multipart(server.requests[1])
    assert metadata == {'values': {}, 'options': {'flatten': False}, 'output': 'json'}
    assert files == {'file': ('file', b'%PDF')}


def test_form_fields_sends_no_output():
    server = Server(problem(422, 'unsupported_form'))

    with pytest.raises(APIError):
        _papyrus(server).form_fields(URL)

    [request] = server.requests
    assert request.url.path == '/v1/form-fields'
    assert json.loads(request.content) == {'source': URL, 'options': {}}


def _multipart(request: httpx.Request) -> tuple[dict[str, Any], dict[str, tuple[str, bytes]]]:
    """The metadata and the file parts, by name, of a multipart request"""
    raw = b'Content-Type: ' + request.headers['content-type'].encode() + b'\r\n\r\n' + request.content
    parts = {}
    for part in message_from_bytes(raw, policy=HTTP).iter_parts():
        name = part.get_param('name', header='content-disposition')
        parts[name] = (part.get_filename(), part.get_payload(decode=True))
    _, metadata = parts.pop('metadata')
    return json.loads(metadata), parts


def test_merge_sends_every_input_form_in_order(tmp_path: Path):
    path = tmp_path / 'b.pdf'
    path.write_bytes(b'from disk')
    server = Server(problem(422, 'validation_error'))
    located = S3Locator(type='s3', connector='prod', bucket='docs', key='d.pdf')

    with pytest.raises(APIError):
        _papyrus(server).merge(
            [
                URL,
                str(path),
                MergeSource(path, page_range='2-5'),
                MergeSource(source=located, page_range='1'),
                b'bytes',
                MergeSource(file=io.BytesIO(b'stream'), filename='e.pdf'),
            ],
            destination='s3://prod/docs/all.pdf',
        )

    metadata, parts = _multipart(server.requests[0])
    assert metadata == {
        'sources': [
            {'source': URL},
            {'source': 'file://file1'},
            {'source': 'file://file2', 'pageRange': '2-5'},
            {'source': {'type': 's3', 'connector': 'prod', 'bucket': 'docs', 'key': 'd.pdf'}, 'pageRange': '1'},
            {'source': 'file://file4'},
            {'source': 'file://file5'},
        ],
        'options': {},
        'output': 'json',
        'destination': 's3://prod/docs/all.pdf',
    }
    assert parts == {
        'file1': ('b.pdf', b'from disk'),
        'file2': ('b.pdf', b'from disk'),
        'file4': ('file', b'bytes'),
        'file5': ('e.pdf', b'stream'),
    }


def test_merge_without_uploads_is_json():
    server = Server(problem(422, 'validation_error'))

    with pytest.raises(APIError):
        _papyrus(server).merge([URL, MergeSource(source='s3://prod/docs/b.pdf')])

    assert json.loads(server.requests[0].content) == {
        'sources': [{'source': URL}, {'source': 's3://prod/docs/b.pdf'}],
        'options': {},
        'output': 'json',
    }


def test_merge_sends_every_upload_again_on_a_retry(sleeps: list[float]):
    server = Server(problem(503, 'queue_full'), problem(422, 'validation_error'))
    shared = io.BytesIO(b'one')

    with pytest.raises(APIError):
        _papyrus(server).merge([shared, b'two', shared])

    first, second = (_multipart(request) for request in server.requests)
    assert first == second
    assert [content for _, content in second[1].values()] == [b'one', b'two', b'one']


@pytest.mark.parametrize(
    ('documents', 'message'),
    [
        (URL, 'list of documents'),
        (b'x', 'list of documents'),
        (Path('a.pdf'), 'list of documents'),
        (MergeSource(URL), 'list of documents'),
        ([b'x', 42], 'cannot upload int'),
        ([b'x', MergeSource()], 'exactly one'),
        ([b'x', MergeSource(URL, source=URL)], 'exactly one'),
        ([b'x', MergeSource(URL, filename='a.pdf')], 'uploads only'),
    ],
)
def test_invalid_merge_sends_nothing(documents: Any, message: str):
    server = Server(OK)

    with pytest.raises(TypeError, match=message):
        _papyrus(server).merge(documents)
    assert server.requests == []


def test_read_timeout_outlasts_the_server_deadline():
    server = Server(OK)
    client = _papyrus(server)

    client.inspect(URL)
    client.inspect(URL, timeout=2)
    client.ready()

    timeouts = [request.extensions['timeout'] for request in server.requests]
    assert [(t['connect'], t['read']) for t in timeouts] == [(5, 310), (2, 2), (5, 5)]


# - - - responses a clean server cannot produce


def _result(name: str, mime_type: str, **fields: Any) -> dict[str, Any]:
    extension = name.rsplit('.', 1)[-1]
    return {'name': name, 'size': 4, 'mimeType': mime_type, 'extension': extension, 'label': extension, **fields}


def test_ocr_response():
    chunk = {'index': 0, 'kind': 'text', 'text': 'Page', 'headings': [], 'page': 2, 'start': 0, 'end': 4, 'tokens': 1}
    body = {
        'source': {'uri': 'file://file', 'name': 'scan.pdf', 'pageCount': 2},
        'options': {
            'readMode': 'ocr',
            'ocr': {'backend': 'mistral'},
            'chunking': {'maxTokens': 512, 'overlap': 0, 'tokenizer': 'o200k_base'},
        },
        'result': _result('scan.md', 'text/markdown', group='markup', encoding='utf-8', content='Page'),
        'chunks': [chunk],
    }
    response = _papyrus(Server(httpx.Response(200, json=body))).markdown(
        b'%PDF', filename='scan.pdf', read_mode='ocr', chunking=ChunkingOptions()
    )

    assert (response.options.read_mode, response.source.page_count) == (ReadMode.OCR, 2)
    assert response.options.ocr == OcrOptions(backend='mistral')
    assert response.chunks and response.chunks[0].page == 2


def test_screenshot_response():
    content = base64.b64encode(PNG).decode()
    body = {
        'source': {'uri': URL, 'fetch': {'url': f'{URL}/', 'status': 200}},
        'options': {'fullPage': True, 'waitUntil': 'networkidle', 'delay': 5},
        'result': _result('axelered.png', 'image/png', group='image', encoding='base64', content=content),
    }

    response = _papyrus(Server(httpx.Response(200, json=body))).screenshot(
        URL, full_page=True, wait_until='networkidle'
    )

    assert response.result.data == PNG and response.result.encoding is Encoding.BASE64
    assert response.source.fetch and response.source.fetch.status == 200
    assert (response.options.full_page, response.options.wait_until) == (True, WaitUntil.NETWORKIDLE)


@pytest.mark.parametrize('form', ['positional', 'source'])
def test_destination_upload(form: str):
    uri, destination = 's3://bucket/in.html', 's3://bucket/out.md'
    body = {
        'source': {'uri': uri},
        'options': {'readMode': 'text'},
        'result': {'uri': destination, **_result('out.md', 'text/markdown', group='markup')},
    }
    server = Server(httpx.Response(200, json=body))
    client = _papyrus(server)

    response = (
        client.markdown(uri, destination=destination)
        if form == 'positional'
        else client.markdown(source=uri, destination=destination)
    )

    sent = json.loads(server.requests[0].content)
    assert (sent['source'], sent['destination']) == (uri, destination)
    assert (response.source.uri, response.result.uri) == (uri, destination)
    with pytest.raises(ValueError, match=destination):
        _ = response.result.text


def test_location_objects_are_sent_without_unset_fields():
    source = S3Locator(type='s3', connector='prod', bucket='docs', key='in.pdf')
    destination = S3PresignedLocator(type='s3presigned', url='https://s3.test/md/out.md?X-Amz-Signature=secret')
    body = {
        'source': {'uri': 's3://prod/docs/in.pdf'},
        'options': {},
        'result': {'uri': 'https://s3.test/md/out.md', **_result('out.md', 'text/markdown', group='markup')},
    }
    server = Server(httpx.Response(200, json=body))

    _papyrus(server).markdown(source=source, destination=destination)

    sent = json.loads(server.requests[0].content)
    assert sent['source'] == {'type': 's3', 'connector': 'prod', 'bucket': 'docs', 'key': 'in.pdf'}
    assert sent['destination'] == {'type': 's3presigned', 'url': destination.url}


def test_inline_connection_is_sent_in_camel_case():
    source = S3Locator(type='s3', bucket='docs', key='in.pdf', access_key_id='id', secret_access_key='secret')
    server = Server(problem(403, 'location_forbidden'))

    with pytest.raises(APIError) as raised:
        _papyrus(server).inspect(source=source)

    sent = json.loads(server.requests[0].content)['source']
    assert sent == {'type': 's3', 'bucket': 'docs', 'key': 'in.pdf', 'accessKeyId': 'id', 'secretAccessKey': 'secret'}
    assert raised.value.code == 'location_forbidden'


def test_secrets_stay_out_of_repr():
    inline = S3Locator(
        type='s3', bucket='b', key='k', access_key_id='id', secret_access_key='secret', session_token='t'
    )
    presigned = S3PresignedLocator(type='s3presigned', url='https://s3.test/a?X-Amz-Signature=secret')

    assert 'secret' not in repr(inline) + repr(presigned)


def test_positional_location_object_is_the_source():
    server = Server(problem(403, 'location_forbidden'))
    source = S3Locator(type='s3', connector='prod', bucket='b', key='k')

    with pytest.raises(APIError):
        _papyrus(server).inspect(source)

    assert json.loads(server.requests[0].content)['source'] == {
        'type': 's3',
        'connector': 'prod',
        'bucket': 'b',
        'key': 'k',
    }


def test_ready_is_false_at_capacity(sleeps: list[float]):
    server = Server(problem(503, 'not_ready'))

    assert _papyrus(server).ready() is False
    assert len(server.requests) == 1 and sleeps == []


# - - - input


@pytest.mark.parametrize(
    ('args', 'kwargs', 'message'),
    [
        ((), {}, 'exactly one'),
        ((URL,), {'source': URL}, 'exactly one'),
        ((), {'source': URL, 'file': b'x'}, 'exactly one'),
        ((), {'source': Path('a.pdf')}, 'URI string'),
        ((URL,), {'filename': 'a.pdf'}, 'uploads only'),
        ((), {'source': URL, 'filename': 'a.pdf'}, 'uploads only'),
        ((42,), {}, 'cannot upload int'),
    ],
)
def test_invalid_input_sends_nothing(args: tuple[Any, ...], kwargs: dict[str, Any], message: str):
    server = Server(OK)

    with pytest.raises(TypeError, match=message):
        _papyrus(server).markdown(*args, **kwargs)
    assert server.requests == []


def test_text_files_are_rejected(tmp_path: Path):
    path = tmp_path / 'a.txt'
    path.write_text('x')

    with path.open() as file, pytest.raises(TypeError, match='binary mode'):
        _papyrus(Server(OK)).markdown(file)


def test_string_without_scheme_is_a_local_path():
    with pytest.raises(FileNotFoundError):
        _papyrus(Server(OK)).markdown('axelered.com')


def test_file_from_a_descriptor_has_no_name(tmp_path: Path):
    path = tmp_path / 'a.txt'
    path.write_bytes(b'x')
    server = Server(OK)

    with open(os.open(path, os.O_RDONLY), 'rb') as file:
        _papyrus(server).inspect(file)

    assert b'filename="file"' in server.requests[0].content


# - - - configuration


def test_settings_come_from_the_environment(sdk_env: pytest.MonkeyPatch):
    sdk_env.setenv('PAPYRUS_BASE_URL', 'http://from-env')
    sdk_env.setenv('PAPYRUS_API_KEY', 'env-key')
    server = Server(OK)

    _papyrus(server, base_url=None, api_key=None).inspect(URL)

    assert server.requests[0].url.host == 'from-env'
    assert server.requests[0].headers['authorization'] == 'Bearer env-key'


@pytest.mark.usefixtures('sdk_env')
def test_no_key_sends_no_authorization():
    server = Server(OK)

    _papyrus(server, api_key=None).inspect(URL)

    assert 'authorization' not in server.requests[0].headers


@pytest.mark.usefixtures('sdk_env')
@pytest.mark.parametrize(
    ('options', 'message'),
    [
        ({'base_url': None}, 'PAPYRUS_BASE_URL'),
        ({'base_url': 'papyrus:8000'}, 'http://'),
        ({'max_retries': -1}, 'max_retries'),
        ({'api_key': 'secret-a,secret-b'}, 'comma'),
        ({'api_key': 'secret\n'}, 'whitespace'),
        ({'api_key': 'secrèt'}, 'characters'),
    ],
)
def test_invalid_settings(options: dict[str, Any], message: str):
    with pytest.raises(ValueError, match=message) as error:
        _papyrus(Server(OK), **options)

    assert 'secr' not in str(error.value)


def test_key_is_never_shown():
    client = _papyrus(Server(problem(401, 'unauthorized')), api_key='hidden')

    with pytest.raises(APIError) as error:
        client.inspect(URL)

    assert 'hidden' not in f'{client!r} {client._settings!r} {error.value!r}'


def test_only_its_own_http_client_is_closed():
    external = httpx.Client()
    with Papyrus('http://papyrus', http_client=external):
        pass
    with Papyrus('http://papyrus') as client:
        owned = client._http

    assert not external.is_closed
    assert owned.is_closed


# - - - errors


def test_redirects_are_not_followed():
    server = Server(httpx.Response(302, headers={'location': 'http://elsewhere/'}))
    client = Papyrus(
        'http://papyrus', 'dev', http_client=httpx.Client(transport=httpx.MockTransport(server), follow_redirects=True)
    )

    with pytest.raises(APIError) as error:
        client.inspect(URL)

    assert error.value.status == 302
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    'response',
    [
        httpx.Response(413, text='<html>nginx</html>'),
        httpx.Response(413, text='{', headers={'content-type': 'application/problem+json'}),
        httpx.Response(413, json={'title': 'x'}, headers={'content-type': 'application/problem+json'}),
    ],
)
def test_errors_that_are_not_papyrus_problems_have_no_code(response: httpx.Response):
    with pytest.raises(APIError) as error:
        _papyrus(Server(response)).inspect(URL)

    assert (error.value.status, error.value.code, error.value.errors) == (413, None, [])


@pytest.mark.parametrize(
    'response',
    [
        httpx.Response(200, text='<html>login</html>'),
        httpx.Response(200, json={'source': {'uri': 'x', 'group': 'hologram'}, 'options': {}, 'checks': {}}),
        httpx.Response(204),
    ],
)
def test_unexpected_success_is_invalid(response: httpx.Response):
    with pytest.raises(InvalidResponse, match='/v1/inspect'):
        _papyrus(Server(response)).inspect(URL)


@pytest.mark.parametrize('retry_after', ['Wed, 21 Oct 2026 07:28:00 GMT', '-1', ''])
def test_odd_retry_after_is_ignored(retry_after: str):
    response = problem(503, 'not_ready', **{'retry-after': retry_after})

    with pytest.raises(APIError) as error:
        _papyrus(Server(response)).inspect(URL)

    assert error.value.retry_after is None


# - - - retries


@pytest.mark.parametrize(
    'failure',
    [
        problem(503, 'queue_full'),
        httpx.Response(502, text='bad gateway'),
        httpx.Response(503, text='unavailable'),
        httpx.ConnectError('refused'),
        httpx.ConnectTimeout('slow'),
    ],
)
def test_untouched_requests_are_retried(failure: httpx.Response | Exception, sleeps: list[float]):
    server = Server(failure, failure, OK)

    _papyrus(server).inspect(b'content', filename='a.txt')

    assert len(server.requests) == 3
    assert all(b'content' in request.content for request in server.requests)
    assert 0.5 <= sleeps[0] <= 0.75 and 1 <= sleeps[1] <= 1.5


@pytest.mark.parametrize(
    ('failure', 'kind'),
    [
        (problem(500, 'processing_failed'), APIError),
        (problem(502, 'source_fetch_failed'), APIError),
        (problem(502, 'destination_failed'), APIError),
        (problem(503, 'not_ready'), APIError),
        (problem(502, 'ocr_failed'), APIError),
        (problem(503, 'ocr_rate_limited', **{'retry-after': '30'}), APIError),
        (problem(504, 'deadline_exceeded'), APIError),
        (httpx.Response(504, text='gateway timeout'), APIError),
        (httpx.Response(500, text='oops'), APIError),
        (httpx.ReadTimeout('slow'), TimedOut),
        (httpx.RemoteProtocolError('disconnected'), ConnectionFailed),
        (httpx.ReadError('reset'), ConnectionFailed),
    ],
)
def test_work_is_never_repeated(failure: httpx.Response | Exception, kind: type[Exception], sleeps: list[float]):
    server = Server(failure, OK)

    with pytest.raises(kind) as error:
        _papyrus(server).inspect(URL)

    assert len(server.requests) == 1
    assert sleeps == []
    if isinstance(failure, Exception):
        assert error.value.__cause__ is failure


@pytest.mark.parametrize(
    ('response', 'retryable'),
    [
        (problem(422, 'unreadable_file'), False),
        (problem(502, 'ocr_failed'), True),
        (httpx.Response(502, text='bad gateway'), None),
    ],
)
def test_api_error_carries_retryable(response: httpx.Response, retryable: bool | None):
    with pytest.raises(APIError) as error:
        _papyrus(Server(response)).inspect(URL)

    assert error.value.retryable is retryable


def test_retries_give_up(sleeps: list[float]):
    server = Server(problem(503, 'queue_full'))

    with pytest.raises(APIError) as error:
        _papyrus(server, max_retries=1).inspect(URL)

    assert error.value.code == 'queue_full'
    assert len(server.requests) == 2 and len(sleeps) == 1


def test_retries_can_be_disabled(sleeps: list[float]):
    server = Server(httpx.ConnectError('refused'))

    with pytest.raises(ConnectionFailed):
        _papyrus(server, max_retries=0).inspect(URL)

    assert len(server.requests) == 1 and sleeps == []


@pytest.mark.parametrize(('asked', 'low', 'high'), [('4', 4, 6), ('3600', 30, 30)])
def test_retry_after_is_honored_up_to_a_cap(asked: str, low: float, high: float, sleeps: list[float]):
    _papyrus(Server(problem(503, 'queue_full', **{'retry-after': asked}), OK)).inspect(URL)

    assert low <= sleeps[0] <= high


def test_files_are_sent_again_from_the_beginning(tmp_path: Path, sleeps: list[float]):
    path = tmp_path / 'a.txt'
    path.write_bytes(b'content')
    server = Server(problem(503, 'queue_full'), OK, problem(503, 'queue_full'), OK)

    _papyrus(server).inspect(path)
    with path.open('rb') as file:
        _papyrus(server).inspect(file)

    assert len(server.requests) == 4
    assert all(b'content' in request.content and b'filename="a.txt"' in request.content for request in server.requests)


# - - - probes


@pytest.mark.parametrize('failure', [httpx.ConnectError('refused'), httpx.Response(502, text='bad gateway')])
def test_probes_raise_without_retrying(failure: httpx.Response | Exception, sleeps: list[float]):
    server = Server(failure)

    for probe in (_papyrus(server).health, _papyrus(server).ready):
        with pytest.raises((ConnectionFailed, APIError)):
            probe()

    assert [request.url.path for request in server.requests] == ['/health', '/ready']
    assert sleeps == []
