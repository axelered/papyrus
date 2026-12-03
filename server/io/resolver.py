import re
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path

import httpx
from fsspec import AbstractFileSystem

from server.config import LocationsConfig, S3Connector
from server.errors import LocationForbidden, UnknownConnector, UnsupportedUri
from server.io.http import HttpFetcher
from server.io.locations import (
    HttpLocation,
    Location,
    PartLocation,
    S3Location,
    S3PresignedLocation,
    s3_display,
    s3_filesystem,
)
from server.types.storage import Locator, S3Locator, S3PresignedLocator
from server.utils.net import HTTP_SCHEMES
from server.utils.problem import ValidationFailed

PART_SCHEME = 'file'
S3_SCHEME = 's3'

_SCHEME = re.compile(r'^[a-z][a-z0-9+.-]*$')


class Direction(StrEnum):
    SOURCE = 'source'
    DESTINATION = 'destination'


class Resolver:
    """Turns request locators into locations (specs/architecture.md, Locations)"""

    def __init__(
        self,
        connectors: Mapping[str, S3Connector],
        locations: LocationsConfig,
        http: HttpFetcher,
        presigned: httpx.AsyncClient,
        max_file_size: int,
    ):
        self._connectors = dict(connectors)
        self._locations = locations
        self._http = http
        self._presigned = presigned
        self._max_file_size = max_file_size
        self._filesystems: dict[str, AbstractFileSystem] = {}

    def resolve(self, locator: Locator, parts: Mapping[str, Path], direction: Direction) -> Location:
        location = self._parse(locator, parts) if isinstance(locator, str) else self._object(locator)
        if not (location.readable if direction == Direction.SOURCE else location.writable):
            raise LocationForbidden(f'{location.display!r} cannot be a {direction}')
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
        if scheme == S3_SCHEME:
            return self._connector_uri(raw, authority, path)
        raise UnsupportedUri(f'unsupported URI {raw!r}, expected file://, http(s):// or s3://')

    def _object(self, locator: S3Locator | S3PresignedLocator) -> Location:
        if not self._locations.objects:
            raise LocationForbidden(f'location objects are disabled on this server, {locator.type!r} is not allowed')
        if isinstance(locator, S3PresignedLocator):
            return S3PresignedLocation(locator.url, self._presigned, self._max_file_size)
        path = f'{locator.bucket}/{locator.key}'
        if locator.connector is not None:
            display = f'{S3_SCHEME}://{locator.connector}/{path}'
            return S3Location(display, self._filesystem(locator.connector), path, self._max_file_size)
        filesystem = s3_filesystem(locator, inline=True)
        display = s3_display(locator, locator.bucket, locator.key)
        return S3Location(display, filesystem, path, self._max_file_size, owned=True)

    def _connector_uri(self, raw: str, connector: str, path: str) -> S3Location:
        if not self._locations.connector_uris:
            raise LocationForbidden(f'connector URIs are disabled on this server, {raw!r} is not allowed')
        bucket, _, key = path.partition('/')
        if not bucket or not key.strip('/'):
            raise UnsupportedUri(f'connector URI {raw!r} must be s3://<connector>/<bucket>/<key>')
        return S3Location(raw, self._filesystem(connector), f'{bucket}/{key}', self._max_file_size)

    def _filesystem(self, name: str) -> AbstractFileSystem:
        config = self._connectors.get(name)
        if config is None:
            raise UnknownConnector(f'connector {name!r} is not configured')
        if name not in self._filesystems:
            self._filesystems[name] = s3_filesystem(config)
        return self._filesystems[name]
