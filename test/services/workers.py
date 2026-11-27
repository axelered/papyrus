import os
from pathlib import Path

from server.services import convert, lok

# the profile without the link keys of `convert.REGISTRY`
BARE_REGISTRY = '<?xml version="1.0" encoding="UTF-8"?><oor:items xmlns:oor="http://openoffice.org/2001/registry"/>'

_office: lok.Office | None = None


def convert_without_allowlist(source: str, target: str, profiles: str, registry: str) -> None:
    """The convert worker without `LOK_HOST_ALLOWLIST` and with `registry`, to test each other layer on its own"""
    global _office
    if _office is None:
        profile = convert._worker_profile(Path(profiles))
        (profile / 'user' / 'registrymodifications.xcu').write_text(registry, encoding='utf-8')
        os.environ['XDG_CACHE_HOME'] = str(profile / 'cache')
        _office = lok.Office(profile)
    _office.convert(Path(source), Path(target), 'pdf', convert.LOAD_OPTIONS, '')
