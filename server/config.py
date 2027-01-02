import re
import tempfile
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ByteSize,
    ConfigDict,
    Field,
    PositiveFloat,
    PositiveInt,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from server.types.storage import S3Connection
from server.utils.cpu import available_cpus
from server.utils.logs import LogFormat

DEFAULT_CONFIG_PATH = Path('/etc/papyrus/config.yml')

# of connectors and OCR backends
Name = Annotated[str, Field(pattern=r'^[a-z0-9][a-z0-9_-]*$')]
# browsers send Origin as scheme://host[:port], a trailing slash or path never matches
_ORIGIN = r'^https?://[^/\s]+$'
_URL = r'^https?://\S+$'


class ConfigError(Exception):
    pass


class _Section(BaseModel):
    # inputs hidden: a startup error is logged, and a misplaced key would be printed with it
    model_config = ConfigDict(extra='forbid', frozen=True, hide_input_in_errors=True)


class WorkersConfig(_Section):
    processes: PositiveInt = Field(default_factory=available_cpus)
    max_queue: PositiveInt = 64
    warmup: bool = True

    @field_validator('processes', mode='before')
    @classmethod
    def _resolve_auto(cls, value: Any) -> Any:
        return available_cpus() if value == 'auto' else value


class LimitsConfig(_Section):
    max_file_size: ByteSize = ByteSize(100 * 1024 * 1024)
    deadline: PositiveFloat = 300
    tmp_dir: Path = Field(default_factory=lambda: Path(tempfile.gettempdir()) / 'papyrus')


class HttpConfig(_Section):
    enabled: bool = True
    allow_private: bool = False
    allowed_hosts: tuple[str, ...] = ()
    timeout: PositiveFloat = 30
    max_redirects: int = Field(default=5, ge=0)
    shared_links: bool = True
    # BCP 47 language asked of remote sites by the fetcher and the browser, None lets the site decide
    locale: str | None = Field(default='en-US', pattern=r'^[a-zA-Z]{2,3}(-[a-zA-Z]{4})?(-([a-zA-Z]{2}|\d{3}))?$')

    @field_validator('allowed_hosts')
    @classmethod
    def _lower_hosts(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(host.lower() for host in value)


class BrowserConfig(_Section):
    # off by default: the Chromium sandbox needs user namespaces, blocked by default seccomp profiles (specs/browser.md)
    sandbox: bool = False
    # page scripts in every browser route; off gives static output and drops the V8 attack surface
    javascript: bool = True


class _OcrBackend(_Section):
    # per container, replicas multiply it
    concurrency: PositiveInt = 8
    max_pages: PositiveInt = 100


class QwenConfig(_OcrBackend):
    type: Literal['qwen']
    model: str = Field(min_length=1)
    url: str = Field(pattern=_URL)
    api_key: SecretStr | None = Field(default=None, min_length=1)
    extra_body: dict[str, Any] = Field(default_factory=dict)


class MistralConfig(_OcrBackend):
    type: Literal['mistral']
    model: str = Field(default='mistral-ocr-latest', min_length=1)
    url: str | None = Field(default=None, pattern=_URL)
    api_key: SecretStr = Field(min_length=1)


OcrBackendConfig = Annotated[QwenConfig | MistralConfig, Field(discriminator='type')]


class OcrConfig(_Section):
    # always explicit, so adding a backend never changes which one reads
    default: str
    # the name is public: requests pick it, and block ids derive from it (specs/blocks.md)
    backends: dict[Name, OcrBackendConfig]

    @model_validator(mode='after')
    def _check_default(self) -> Self:
        if self.default not in self.backends:
            raise ValueError(f'default {self.default!r} is not in backends')
        return self


class CorsConfig(_Section):
    # empty keeps the browser same-origin policy, ['*'] allows any web page that holds a key
    allow_origins: tuple[str, ...] = ()

    @field_validator('allow_origins')
    @classmethod
    def _check_origins(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if '*' in value and len(value) > 1:
            raise ValueError("'*' cannot be combined with other origins")
        invalid = [origin for origin in value if origin != '*' and not re.match(_ORIGIN, origin)]
        if invalid:
            raise ValueError(f'invalid origins {invalid}, expected scheme://host[:port] without a path')
        return value


class S3Connector(S3Connection):
    """A named S3 connection; without keys the container's ambient credentials are used (IAM role, env)"""

    # operator facing YAML is snake_case only; the API reads the same fields in camelCase
    model_config = ConfigDict(frozen=True, validate_by_alias=False, validate_by_name=True)

    type: Literal['s3']


class LocationsConfig(_Section):
    # s3://<connector>/<bucket>/<key> strings, kept for backward compatibility
    connector_uris: bool = True
    # JSON locators (s3 by connector or inline, s3presigned): trusted, for internal callers only
    objects: bool = False


class Config(_Section):
    workers: WorkersConfig = Field(default_factory=WorkersConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    http: HttpConfig = Field(default_factory=HttpConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    # None disables OCR: no document leaves the container
    ocr: OcrConfig | None = None
    cors: CorsConfig = Field(default_factory=CorsConfig)
    locations: LocationsConfig = Field(default_factory=LocationsConfig)
    # todo: a discriminated union on `type` when a second storage type arrives
    connectors: dict[Name, S3Connector] = Field(default_factory=dict)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix='PAPYRUS_', env_file='.env', extra='ignore', frozen=True)

    config: Path = DEFAULT_CONFIG_PATH
    api_key: str = ''
    auth_disabled: bool = False
    # Server-Timing header and a log line per request with stage durations, for profiling only
    timing: bool = False
    # papyrus loggers only: uvicorn keeps --log-level, libraries stay at warning
    log_level: Literal['debug', 'info', 'warning', 'error'] = 'info'
    # json for log pipelines that parse lines (OTEL collectors, Loki, Cloud Logging)
    log_format: LogFormat = 'text'

    @field_validator('log_level', 'log_format', mode='before')
    @classmethod
    def _lower(cls, value: Any) -> Any:
        return value.lower() if isinstance(value, str) else value

    @property
    def api_keys(self) -> tuple[str, ...]:
        return tuple(key.strip() for key in self.api_key.split(',') if key.strip())

    def check(self) -> None:
        if not self.auth_disabled and not self.api_keys:
            raise ConfigError('PAPYRUS_API_KEY is not set (set PAPYRUS_AUTH_DISABLED=true for local development)')
