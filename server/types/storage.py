from typing import Self

from pydantic import ConfigDict, Field, model_validator

from server.types.common import ApiModel


class S3Connection(ApiModel):
    """How to reach S3 or an S3-compatible store; a connector in `config.yml`, an inline connection in a request

    Validated by name (snake_case) in YAML and by alias (camelCase) in JSON (adr/architecture.md, Locations).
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
