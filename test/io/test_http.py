import httpx
import pytest

from server import version
from server.errors import SourceFetchFailed, SourceForbidden, SourceNotFound, SourceTooLarge
from server.io.workspace import Workspace
from test.fixtures.http import PUBLIC_IP, FakeNetwork, FetcherFactory, PinnedFactory

pytestmark = pytest.mark.anyio


def _ok(content: bytes = b'data', **headers: str) -> httpx.Response:
    return httpx.Response(200, content=content, headers=headers)


async def test_fetches_into_workspace(make_fetcher: FetcherFactory, workspace: Workspace):
    fetcher = make_fetcher(lambda request: _ok(b'%PDF-1.7'))

    path = (await fetcher.fetch('https://example.com/files/My%20Report.pdf?x=1', workspace)).path

    assert path.read_bytes() == b'%PDF-1.7'
    assert path.name == 'My Report.pdf'
    assert path.is_relative_to(workspace.path)


async def test_identifies_as_papyrus(
    make_fetcher: FetcherFactory, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(version, '__version__', '1.2.3')
    agents: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        agents.append(request.headers['user-agent'])
        return httpx.Response(302, headers={'location': '/final'}) if request.url.path == '/a' else _ok()

    await make_fetcher(handler).fetch('https://example.com/a', workspace)

    assert agents == ['Papyrus/1.2.3', 'Papyrus/1.2.3']


@pytest.mark.parametrize(
    ('config', 'header'),
    [
        ({}, 'en-US,en;q=0.9'),
        ({'locale': 'it-IT'}, 'it-IT,it;q=0.9'),
        ({'locale': 'de'}, 'de'),
        ({'locale': None}, None),
    ],
)
async def test_asks_for_the_configured_language(
    make_fetcher: FetcherFactory, workspace: Workspace, config: dict, header: str | None
):
    languages: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        languages.append(request.headers.get('accept-language'))
        return _ok()

    await make_fetcher(handler, **config).fetch('https://example.com/a', workspace)

    assert languages == [header]


async def test_guesses_extension_from_content_type(make_fetcher: FetcherFactory, workspace: Workspace):
    fetcher = make_fetcher(lambda request: _ok(**{'content-type': 'application/pdf; charset=binary'}))

    assert (await fetcher.fetch('https://example.com/download', workspace)).path.name == 'download.pdf'
    assert (await fetcher.fetch('https://example.com/', workspace)).path.name == 'source.pdf'


@pytest.mark.parametrize(
    ('disposition', 'name'),
    [
        ('attachment; filename="Q3 Report.pdf"', 'Q3 Report.pdf'),
        ('attachment; filename=plain.pdf', 'plain.pdf'),
        ('attachment; filename="fallback.pdf"; filename*=UTF-8\'\'R%C3%A9sum%C3%A9.pdf', 'Résumé.pdf'),
        ('attachment; filename*=UTF-8\'\'R%C3%A9sum%C3%A9.pdf; filename="fallback.pdf"', 'Résumé.pdf'),
        ('attachment; filename="../../etc/passwd.txt"', 'passwd.txt'),
        ('attachment; filename="report"', 'report.pdf'),
        ('inline', 'download.pdf'),
        ('attachment; filename=""', 'download.pdf'),
    ],
)
async def test_names_file_from_content_disposition(
    make_fetcher: FetcherFactory, workspace: Workspace, disposition: str, name: str
):
    headers = {'content-disposition': disposition, 'content-type': 'application/pdf'}
    fetcher = make_fetcher(lambda request: _ok(**headers))

    assert (await fetcher.fetch('https://example.com/download', workspace)).path.name == name


@pytest.mark.parametrize(
    'url', ['http://127.0.0.1/a', 'http://169.254.169.254/latest/meta-data', 'http://[::1]/a', 'http://10.0.0.1:8080/']
)
async def test_blocks_private_ip_literals(make_pinned: PinnedFactory, workspace: Workspace, url: str):
    fetcher, network = make_pinned()

    with pytest.raises(SourceForbidden):
        await fetcher.fetch(url, workspace)
    assert network.connects == []


async def test_blocks_host_resolving_to_any_private_address(make_pinned: PinnedFactory, workspace: Workspace):
    fetcher, network = make_pinned(dns={'internal.example.com': [PUBLIC_IP, '10.0.0.5']})

    with pytest.raises(SourceForbidden, match='non-public'):
        await fetcher.fetch('https://internal.example.com/a', workspace)
    assert network.connects == []


async def test_allow_private_connects_to_private_addresses(make_pinned: PinnedFactory, workspace: Workspace):
    fetcher, network = make_pinned(dns={}, allow_private=True)

    assert (await fetcher.fetch('http://127.0.0.1/a.txt', workspace)).path.read_bytes() == b'data'
    assert network.connects == [('127.0.0.1', 80)]


async def test_connects_to_the_validated_address_without_a_second_lookup(
    make_pinned: PinnedFactory, workspace: Workspace
):
    answers = [[PUBLIC_IP], ['127.0.0.1']]  # a rebinding DNS: public for the check, loopback afterwards

    async def rebinding(host: str, _: int) -> list[str]:
        return answers.pop(0)

    fetcher, network = make_pinned(resolver=rebinding)

    assert (await fetcher.fetch('https://rebind.example/a', workspace)).path.read_bytes() == b'data'
    assert network.connects == [(PUBLIC_IP, 443)]
    assert answers == [['127.0.0.1']]


async def test_falls_back_to_the_next_validated_address(make_pinned: PinnedFactory, workspace: Workspace):
    fetcher, network = make_pinned(
        dns={'dual.example': ['2606:4700::1111', PUBLIC_IP]}, network=FakeNetwork(refused=['2606:4700::1111'])
    )

    assert (await fetcher.fetch('https://dual.example/a', workspace)).path.read_bytes() == b'data'
    assert network.connects == [('2606:4700::1111', 443), (PUBLIC_IP, 443)]


async def test_fails_when_no_validated_address_accepts(make_pinned: PinnedFactory, workspace: Workspace):
    fetcher, _ = make_pinned(network=FakeNetwork(refused=[PUBLIC_IP]))

    with pytest.raises(SourceFetchFailed, match='ConnectError'):
        await fetcher.fetch('https://example.com/a', workspace)


async def test_redirect_to_a_private_address_is_refused_on_connect(make_pinned: PinnedFactory, workspace: Workspace):
    redirect = b'HTTP/1.1 302 Found\r\nLocation: http://internal.example/x\r\nContent-Length: 0\r\n\r\n'
    fetcher, network = make_pinned(
        dns={'example.com': [PUBLIC_IP], 'internal.example': ['10.0.0.5']},
        network=FakeNetwork({PUBLIC_IP: [redirect]}),
    )

    with pytest.raises(SourceForbidden, match='non-public'):
        await fetcher.fetch('https://example.com/a', workspace)
    assert network.connects == [(PUBLIC_IP, 443)]


async def test_ignores_environment_proxies(
    make_pinned: PinnedFactory, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
):
    for name in ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY'):
        monkeypatch.setenv(name, 'http://10.9.9.9:3128')
    fetcher, network = make_pinned()

    await fetcher.fetch('https://example.com/a', workspace)

    assert network.connects == [(PUBLIC_IP, 443)]


async def test_dns_failure_never_connects(make_pinned: PinnedFactory, workspace: Workspace):
    fetcher, network = make_pinned(dns={})

    with pytest.raises(SourceFetchFailed, match="cannot resolve host 'nowhere.example'"):
        await fetcher.fetch('https://nowhere.example/a', workspace)
    assert network.connects == []


async def test_allowed_hosts_restricts_targets(make_fetcher: FetcherFactory, workspace: Workspace):
    fetcher = make_fetcher(lambda request: _ok(), allowed_hosts=['Docs.Example.com'])

    assert await fetcher.fetch('https://docs.example.com/a', workspace)
    with pytest.raises(SourceForbidden, match='not allowed'):
        await fetcher.fetch('https://other.example.com/a', workspace)


async def test_disabled_http_is_forbidden(make_fetcher: FetcherFactory, workspace: Workspace):
    fetcher = make_fetcher(lambda request: _ok(), enabled=False)

    with pytest.raises(SourceForbidden, match='disabled'):
        await fetcher.fetch('https://example.com/a', workspace)


async def test_follows_relative_redirects(make_fetcher: FetcherFactory, workspace: Workspace):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == '/old':
            return httpx.Response(302, headers={'location': '/new/doc.txt'})
        return _ok(b'moved')

    fetched = await make_fetcher(handler).fetch('https://example.com/old', workspace)

    assert fetched.path.read_bytes() == b'moved'
    assert fetched.path.name == 'doc.txt'
    assert (fetched.url, fetched.status) == ('https://example.com/new/doc.txt', 200)


async def test_limits_redirects(make_fetcher: FetcherFactory, workspace: Workspace):
    fetcher = make_fetcher(lambda request: httpx.Response(302, headers={'location': '/loop'}), max_redirects=2)

    with pytest.raises(SourceFetchFailed, match='redirects'):
        await fetcher.fetch('https://example.com/loop', workspace)


async def test_redirect_without_location_fails(make_fetcher: FetcherFactory, workspace: Workspace):
    with pytest.raises(SourceFetchFailed, match='location'):
        await make_fetcher(lambda request: httpx.Response(302)).fetch('https://example.com/a', workspace)


@pytest.mark.parametrize(('status', 'error'), [(404, SourceNotFound), (410, SourceNotFound), (500, SourceFetchFailed)])
async def test_maps_error_status(make_fetcher: FetcherFactory, workspace: Workspace, status: int, error: type):
    with pytest.raises(error):
        await make_fetcher(lambda request: httpx.Response(status)).fetch('https://example.com/a', workspace)


async def test_rejects_declared_oversize(make_fetcher: FetcherFactory, workspace: Workspace):
    fetcher = make_fetcher(lambda request: _ok(b'x' * 4, **{'content-length': '5000'}), max_file_size=10)

    with pytest.raises(SourceTooLarge):
        await fetcher.fetch('https://example.com/a', workspace)


async def test_rejects_streamed_oversize(make_fetcher: FetcherFactory, workspace: Workspace):
    async def chunks():
        yield b'x' * 8
        yield b'x' * 8

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=chunks())

    with pytest.raises(SourceTooLarge):
        await make_fetcher(handler, max_file_size=10).fetch('https://example.com/a', workspace)


async def test_wraps_transport_errors(make_fetcher: FetcherFactory, workspace: Workspace):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError('refused')

    with pytest.raises(SourceFetchFailed, match='ConnectError'):
        await make_fetcher(handler).fetch('https://example.com/a', workspace)
