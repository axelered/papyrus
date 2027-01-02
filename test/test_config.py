from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from server.config import Config, ConfigError, MistralConfig, QwenConfig, Settings
from server.utils.cpu import available_cpus


def _parse(content: str) -> Config:
    return Config.model_validate(yaml.safe_load(content))


def test_parses_sections():
    content = """
workers: { processes: 3, max_queue: 8 }
limits: { max_file_size: 2MiB, deadline: 10 }
http: { allowed_hosts: [Example.COM] }
cors: { allow_origins: ['https://docs.axelered.com', 'http://localhost:3000'] }
locations: { connector_uris: false, objects: true }
connectors:
  prod: { type: s3, endpoint: 'http://minio:9000', access_key_id: key, secret_access_key: secret }
"""

    config = _parse(content)

    assert config.workers.processes == 3
    assert config.workers.max_queue == 8
    assert config.limits.max_file_size == 2 * 1024 * 1024
    assert config.limits.deadline == 10
    assert config.http.allowed_hosts == ('example.com',)
    assert config.cors.allow_origins == ('https://docs.axelered.com', 'http://localhost:3000')
    assert config.connectors['prod'].endpoint == 'http://minio:9000'
    assert (config.connectors['prod'].access_key_id, config.connectors['prod'].secret_access_key) == ('key', 'secret')
    assert (config.locations.connector_uris, config.locations.objects) == (False, True)


def test_locations_default_to_backward_compatible():
    locations = Config().locations

    assert (locations.connector_uris, locations.objects) == (True, False)


def test_auto_processes_resolves_to_available_cpus():
    config = _parse('workers: { processes: auto }')

    assert config.workers.processes == available_cpus()


@pytest.mark.parametrize('locale', ['en-US', 'de', 'pt-BR', 'zh-Hant-TW', 'es-419', None])
def test_accepts_bcp47_locales(locale: str | None):
    assert Config.model_validate({'http': {'locale': locale}}).http.locale == locale


@pytest.mark.parametrize(
    'content',
    [
        'unknown: 1',
        'workers: { processes: 0 }',
        'connectors: { Bad.Name: { type: s3 } }',
        'connectors: { prod: { endpoint: http://minio:9000 } }',
        'connectors: { prod: { type: gcs } }',
        'connectors: { prod: { type: s3, protocol: s3 } }',
        'connectors: { prod: { type: s3, accessKeyId: key, secretAccessKey: secret } }',
        'connectors: { prod: { type: s3, access_key_id: key } }',
        'connectors: { prod: { type: s3, session_token: token } }',
        'connectors: { prod: { type: s3, endpoint: minio:9000 } }',
        'locations: { objects: maybe }',
        "cors: { allow_origins: ['*', 'https://axelered.com'] }",
        'cors: { allow_origins: [https://axelered.com/] }',
        'cors: { allow_origins: [axelered.com] }',
        'http: { locale: it_IT }',
        'http: { locale: italian }',
        "http: { locale: '' }",
        'ocr: {}',
        'ocr: { type: mistral, api_key: k }',
        'ocr: { default: a, backends: {} }',
        'ocr: { backends: { a: { type: mistral, api_key: k } } }',
        'ocr: { default: b, backends: { a: { type: mistral, api_key: k } } }',
        'ocr: { default: Bad.Name, backends: { Bad.Name: { type: mistral, api_key: k } } }',
    ],
)
def test_rejects_invalid_config(content: str):
    with pytest.raises(ValidationError):
        _parse(content)


@pytest.mark.parametrize(
    'backend',
    [
        '{ type: dots, model: m, url: "http://vllm/v1" }',
        '{ type: qwen, model: m }',
        '{ type: qwen, url: "http://vllm/v1" }',
        '{ type: qwen, model: m, url: vllm }',
        '{ type: qwen, model: m, url: "http://vllm/v1", api_key: "" }',
        '{ type: qwen, model: m, url: "http://vllm/v1", concurrency: 0 }',
        '{ type: mistral }',
        '{ type: mistral, api_key: k, extra_body: {} }',
    ],
)
def test_rejects_invalid_ocr_backend(backend: str):
    with pytest.raises(ValidationError):
        _parse(f'ocr: {{ default: a, backends: {{ a: {backend} }} }}')


@pytest.mark.parametrize(
    'content',
    [
        # the layout before named backends
        'ocr: { type: mistral, api_key: secret-key }',
        'ocr: { default: a, backends: { a: { type: mistral, apikey: secret-key } } }',
        'connectors: { prod: { type: s3, access_key_id: id, secret_key: secret-key } }',
    ],
)
def test_config_errors_never_print_secrets(content: str):
    with pytest.raises(ValidationError) as error:
        _parse(content)

    assert 'secret-key' not in str(error.value)


def test_ocr_is_off_by_default():
    assert Config().ocr is None


def test_parses_ocr_backends():
    ocr = _parse(
        'ocr: { default: fast, backends: {'
        ' fast: { type: qwen, model: qwen-vl, url: "http://vllm:8000/v1", extra_body: { top_k: 1 } },'
        ' accurate: { type: mistral, api_key: secret, max_pages: 5 } } }'
    ).ocr

    assert ocr is not None and ocr.default == 'fast'
    qwen, mistral = ocr.backends['fast'], ocr.backends['accurate']
    assert isinstance(qwen, QwenConfig) and isinstance(mistral, MistralConfig)
    assert (qwen.api_key, qwen.extra_body, qwen.concurrency, qwen.max_pages) == (None, {'top_k': 1}, 8, 100)
    assert (mistral.model, mistral.url, mistral.max_pages) == ('mistral-ocr-latest', None, 5)
    assert 'secret' not in repr(mistral)


def test_settings_reads_prefixed_env(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv('PAPYRUS_API_KEY', ' k1, ,k2 ')
    monkeypatch.setenv('PAPYRUS_CONFIG', '/tmp/x.yml')

    settings = Settings(_env_file=None)

    assert settings.api_keys == ('k1', 'k2')
    assert settings.config == Path('/tmp/x.yml')


def test_settings_check_fails_closed():
    with pytest.raises(ConfigError, match='PAPYRUS_API_KEY'):
        Settings(api_key=' , ', _env_file=None).check()


def test_settings_check_allows_disabled_auth():
    Settings(auth_disabled=True).check()


def test_settings_reads_dotenv_file(tmp_path: Path):
    env_file = tmp_path / '.env'
    env_file.write_text('PAPYRUS_AUTH_DISABLED=true\nOTHER_TOOL=1\n')

    assert Settings(_env_file=env_file).auth_disabled
