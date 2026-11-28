import re
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path

import fsspec
from fsspec import AbstractFileSystem

from server.config import ConfigError, ConnectorConfig
from server.errors import UnknownConnector, UnsupportedUri
from server.io.http import HTTP_SCHEMES, HttpFetcher
from server.io.locations import HttpLocation, Location, PartLocation, S3Location
from server.utils.problem import ValidationFailed

PART_SCHEME = 'file'

_SCHEME = re.compile(r'^[a-z][a-z0-9+.-]*$')


class Direction(StrEnum):
    SOURCE = 'source'
    DESTINATION = 'destination'


class Resolver:
    """Turns request locators into locations (adr/architecture.md, Locations)"""

    def __init__(self, connectors: Mapping[str, ConnectorConfig], http: HttpFetcher, max_file_size: int):
        self._connectors = dict(connectors)
        self._http = http
        self._max_file_size = max_file_size
        self._filesystems: dict[str, AbstractFileSystem] = {}
        for name, config in self._connectors.items():
            try:
                fsspec.get_filesystem_class(config.protocol)
            except (ImportError, ValueError) as e:
                raise ConfigError(f'connector {name!r}: protocol {config.protocol!r} is not available: {e}') from e

    def resolve(self, locator: str, parts: Mapping[str, Path], direction: Direction) -> Location:
        location = self._parse(locator, parts)
        if not (location.readable if direction == Direction.SOURCE else location.writable):
            raise UnsupportedUri(f'{location.display!r} cannot be a {direction}, use a connector URI')
        return location

    def page(self, url: str) -> HttpLocation:
        """A page the browser navigates; its egress policy checks the host"""
        scheme, separator, _ = url.partition('://')
        if not separator or scheme not in HTTP_SCHEMES:
            raise UnsupportedUri(f'{url!r} is not an http(s) URL')
        return HttpLocation(url, self._http)

    def _parse(self, raw: str, parts: Mapping[str, Path]) -> Location:
        """`<scheme>://<authority>/<path>` split literally (no percent-decoding) so object keys round-trip"""
        scheme, separator, rest = raw.partition('://')
        if not separator or not _SCHEME.match(scheme):
            raise UnsupportedUri(f'invalid URI {raw!r}, expected <scheme>://<authority>/<path>')
        authority, _, path = rest.partition('/')
        if not authority:
            raise UnsupportedUri(f'URI {raw!r} has no authority')
        if scheme in HTTP_SCHEMES:
            return HttpLocation(raw, self._http)
        if scheme == PART_SCHEME:
            if path:
                raise UnsupportedUri(f'file URI {raw!r} must reference a part name only, as file://<part>')
            if authority not in parts:
                raise ValidationFailed(f'{raw!r} references a missing file part')
            return PartLocation(raw, parts[authority])
        if not path.strip('/'):
            raise UnsupportedUri(f'connector URI {raw!r} has no path')
        return S3Location(raw, self._filesystem(scheme, authority), path, self._max_file_size)

    def _filesystem(self, scheme: str, name: str) -> AbstractFileSystem:
        config = self._connectors.get(name)
        if config is None:
            raise UnknownConnector(f'connector {name!r} is not configured')
        if config.protocol != scheme:
            raise UnsupportedUri(f'connector {name!r} uses {config.protocol}://, not {scheme}://')
        if name not in self._filesystems:
            self._filesystems[name] = fsspec.filesystem(config.protocol, **config.options)
        return self._filesystems[name]
