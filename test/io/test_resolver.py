from pathlib import Path

import httpx
import pytest

from server.config import LocationsConfig, S3Connector
from server.errors import LocationForbidden, UnknownConnector, UnsupportedUri
from server.io.locations import HttpLocation, PartLocation, S3Location
from server.io.resolver import Direction, Resolver
from server.utils.problem import ValidationFailed
from test.fixtures.http import FetcherFactory

SOURCE, DESTINATION = Direction.SOURCE, Direction.DESTINATION


@pytest.fixture
def make_resolver(s3_connectors: dict[str, S3Connector], make_fetcher: FetcherFactory):
    def make(**locations: bool) -> Resolver:
        fetcher = make_fetcher(lambda request: httpx.Response(200, content=b'remote'))
        return Resolver(s3_connectors, LocationsConfig(**locations), fetcher, max_file_size=10)

    return make


@pytest.fixture
def resolver(make_resolver) -> Resolver:
    return make_resolver()


def test_resolves_connector_uri_literally(resolver: Resolver):
    location = resolver.resolve('s3://store/bucket/dir/a b%20?#.pdf', {}, SOURCE)

    assert isinstance(location, S3Location)
    assert location.display == 's3://store/bucket/dir/a b%20?#.pdf'
    assert location._path == 'bucket/dir/a b%20?#.pdf'


def test_resolves_part(resolver: Resolver, tmp_path: Path):
    assert isinstance(resolver.resolve('file://file', {'file': tmp_path / 'a.pdf'}, SOURCE), PartLocation)


@pytest.mark.parametrize('raw', ['http://example.com', 'https://example.com/a.pdf?x=1'])
def test_resolves_http(resolver: Resolver, raw: str):
    location = resolver.resolve(raw, {}, SOURCE)

    assert isinstance(location, HttpLocation)
    assert location.url == raw


def test_caches_connector_filesystem(resolver: Resolver):
    first = resolver.resolve('s3://store/bucket/a', {}, SOURCE)
    second = resolver.resolve('s3://store/bucket/b', {}, SOURCE)

    assert first._filesystem is second._filesystem


@pytest.mark.parametrize(
    'raw',
    [
        'no-scheme',
        '/local/path.pdf',
        'S3://store/bucket/a',
        '1s3://store/bucket/a',
        'ftp://example.com/a',
        'memory://store/bucket/a',
        's3:///bucket/a',
        's3://store',
        's3://store/',
        's3://store/bucket',
        's3://store/bucket/',
        's3://store//a',
        'file://file/extra',
        'file://',
    ],
)
def test_rejects_invalid_uris(resolver: Resolver, raw: str):
    with pytest.raises(UnsupportedUri):
        resolver.resolve(raw, {'file': Path('a')}, SOURCE)


def test_missing_part_is_validation_error(resolver: Resolver):
    with pytest.raises(ValidationFailed):
        resolver.resolve('file://other', {}, SOURCE)


def test_rejects_unknown_connector(resolver: Resolver):
    with pytest.raises(UnknownConnector):
        resolver.resolve('s3://other/bucket/a', {}, SOURCE)


@pytest.mark.parametrize('destination', ['file://file', 'https://example.com/a'])
def test_destination_must_be_writable(resolver: Resolver, destination: str):
    with pytest.raises(LocationForbidden, match='cannot be a destination'):
        resolver.resolve(destination, {'file': Path('a')}, DESTINATION)


def test_connector_is_a_destination(resolver: Resolver):
    assert resolver.resolve('s3://store/out/a.md', {}, DESTINATION).writable


@pytest.mark.parametrize('direction', [SOURCE, DESTINATION])
def test_disabled_connector_uris_are_forbidden(make_resolver, direction: Direction):
    with pytest.raises(LocationForbidden, match='connector URIs are disabled'):
        make_resolver(connector_uris=False).resolve('s3://store/out/a.md', {}, direction)


def test_disabled_connector_uris_keep_http(make_resolver):
    assert isinstance(make_resolver(connector_uris=False).resolve('https://axelered.com/', {}, SOURCE), HttpLocation)


@pytest.mark.parametrize('url', ['https://axelered.com/', 'http://example.com/a'])
def test_page_accepts_http(resolver: Resolver, url: str):
    assert resolver.page(url).url == url


@pytest.mark.parametrize('url', ['s3://store/bucket/a.html', 'file://file', 'axelered.com'])
def test_page_rejects_other_schemes(resolver: Resolver, url: str):
    with pytest.raises(UnsupportedUri):
        resolver.page(url)
