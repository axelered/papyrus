from pathlib import Path

import httpx
import pytest
from fsspec import AbstractFileSystem

from server.config import ConfigError, ConnectorConfig
from server.errors import UnknownConnector, UnsupportedUri
from server.io.locations import HttpLocation, PartLocation, S3Location
from server.io.resolver import Direction, Resolver
from server.utils.problem import ValidationFailed
from test.fixtures.http import FetcherFactory
from test.fixtures.storage import MEMORY_CONNECTORS

SOURCE, DESTINATION = Direction.SOURCE, Direction.DESTINATION


@pytest.fixture
def resolver(memory_fs: AbstractFileSystem, make_fetcher: FetcherFactory) -> Resolver:
    fetcher = make_fetcher(lambda request: httpx.Response(200, content=b'remote'), max_file_size=10)
    return Resolver(MEMORY_CONNECTORS, fetcher, max_file_size=10)


def test_resolves_connector_uri_literally(resolver: Resolver):
    location = resolver.resolve('memory://mem/bucket/dir/a b%20?#.pdf', {}, SOURCE)

    assert isinstance(location, S3Location)
    assert location.display == 'memory://mem/bucket/dir/a b%20?#.pdf'


def test_resolves_part(resolver: Resolver, tmp_path: Path):
    location = resolver.resolve('file://file', {'file': tmp_path / 'a.pdf'}, SOURCE)

    assert isinstance(location, PartLocation)


@pytest.mark.parametrize('raw', ['http://example.com', 'https://example.com/a.pdf?x=1'])
def test_resolves_http(resolver: Resolver, raw: str):
    location = resolver.resolve(raw, {}, SOURCE)

    assert isinstance(location, HttpLocation)
    assert location.url == raw


def test_caches_connector_filesystem(resolver: Resolver):
    resolver.resolve('memory://mem/a', {}, SOURCE)
    resolver.resolve('memory://mem/b', {}, SOURCE)

    assert list(resolver._filesystems) == ['mem']


@pytest.mark.parametrize(
    'raw',
    [
        'no-scheme',
        '/local/path.pdf',
        'S3://prod/a',
        '1s3://prod/a',
        's3:///bucket/a',
        'memory://mem',
        'memory://mem/',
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
        resolver.resolve('memory://other/a', {}, SOURCE)


def test_rejects_scheme_protocol_mismatch(resolver: Resolver):
    with pytest.raises(UnsupportedUri, match='memory://'):
        resolver.resolve('s3://mem/a', {}, SOURCE)


@pytest.mark.parametrize('destination', ['file://file', 'https://example.com/a'])
def test_destination_must_be_writable(resolver: Resolver, destination: str):
    with pytest.raises(UnsupportedUri, match='cannot be a destination'):
        resolver.resolve(destination, {'file': Path('a')}, DESTINATION)


def test_connector_is_a_destination(resolver: Resolver):
    assert resolver.resolve('memory://mem/out/a.md', {}, DESTINATION).writable


def test_unavailable_protocol_fails_at_startup(make_fetcher: FetcherFactory):
    with pytest.raises(ConfigError, match='nope'):
        Resolver({'x': ConnectorConfig(protocol='nope')}, make_fetcher(lambda request: httpx.Response(200)), 10)
