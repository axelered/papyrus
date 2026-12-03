from typing import Annotated, Any, Literal, Self

from pydantic import ConfigDict, Discriminator, Field, Tag, model_validator

from server.types.base import ApiModel

_CONNECTION_FIELDS = ('endpoint', 'region', 'access_key_id', 'secret_access_key', 'session_token')


class S3Connection(ApiModel):
    """How to reach S3 or an S3-compatible store; a connector in `config.yml`, an inline connection in a request

    Validated by name (snake_case) in YAML and by alias (camelCase) in JSON (specs/architecture.md, Locations).
    """

    model_config = ConfigDict(extra='forbid')

    endpoint: str | None = Field(
        default=None, pattern=r'^https?://\S+$', description='Endpoint URL, AWS S3 when omitted'
    )
    region: str | None = Field(default=None, min_length=1, description='Region, e.g. `eu-central-1`')
    access_key_id: str | None = Field(default=None, min_length=1, description='Access key id')
    secret_access_key: str | None = Field(default=None, min_length=1, description='Secret access key')
    session_token: str | None = Field(default=None, min_length=1, description='Session token of STS credentials')

    @model_validator(mode='after')
    def _key_pair(self) -> Self:
        if (self.access_key_id is None) != (self.secret_access_key is None):
            raise ValueError('accessKeyId and secretAccessKey must be set together')
        if self.session_token is not None and self.access_key_id is None:
            raise ValueError('sessionToken requires accessKeyId and secretAccessKey')
        return self

    @property
    def has_keys(self) -> bool:
        return self.access_key_id is not None


class S3Locator(S3Connection):
    """An S3 object through a configured connector, or an inline connection (anonymous without keys)"""

    type: Literal['s3'] = Field(description='`s3`')
    connector: str | None = Field(
        default=None, min_length=1, description='Configured connector; excludes every connection field'
    )
    bucket: str = Field(pattern=r'^[^/]+$', description='Bucket name')
    key: str = Field(min_length=1, description='Object key')

    @model_validator(mode='after')
    def _one_credential_source(self) -> Self:
        if self.connector is not None and any(getattr(self, name) is not None for name in _CONNECTION_FIELDS):
            raise ValueError('connector excludes endpoint, region and credentials')
        return self


class S3PresignedLocator(ApiModel):
    """A presigned S3 URL: GET for a source, PUT for a destination"""

    model_config = ConfigDict(extra='forbid')

    type: Literal['s3presigned'] = Field(description='`s3presigned`')
    url: str = Field(pattern=r'^https?://\S+$', description='Presigned URL, signed for GET or PUT')


def _locator_tag(value: Any) -> str | None:
    """Strings are URIs, objects dispatch on `type`, so errors name one branch: `source.s3.bucket`"""
    if isinstance(value, str):
        return 'uri'
    if isinstance(value, dict):
        return value.get('type')
    return getattr(value, 'type', None)


Locator = Annotated[
    Annotated[str, Tag('uri')] | Annotated[S3Locator, Tag('s3')] | Annotated[S3PresignedLocator, Tag('s3presigned')],
    Discriminator(
        _locator_tag,
        custom_error_type='locator',
        custom_error_message='expected a URI string or a location object of type s3 or s3presigned',
    ),
]
