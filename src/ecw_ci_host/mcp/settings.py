"""MCP adapter settings from the environment: no default backend, and Production only on request."""

from __future__ import annotations

from dataclasses import dataclass, field
import os
import urllib.parse

from ..client import validate_url
from .backend import valid_api_key

PRODUCTION_DOMAIN = "edgebench.io"
# Every other host under PRODUCTION_DOMAIN counts as Production.
NON_PRODUCTION_HOSTS = frozenset({
    "api-dev.edgebench.io", "api-staging.edgebench.io", "dev.edgebench.io", "staging.edgebench.io",
    "dev1.plovdiv.edgebench.io", "staging1.plovdiv.edgebench.io",
})


def is_production(backend_url):
    host = (urllib.parse.urlsplit(backend_url).hostname or "").lower().rstrip(".")
    on_domain = host == PRODUCTION_DOMAIN or host.endswith("." + PRODUCTION_DOMAIN)
    return on_domain and host not in NON_PRODUCTION_HOSTS


@dataclass(frozen=True)
class MCPSettings:
    backend_url: str
    api_key: str = field(repr=False)
    build_dirs: tuple[str, ...] = ()

    @classmethod
    def from_environ(cls, environ=None):
        environ = os.environ if environ is None else environ
        api_key = environ.get("ECW_API_KEY", "").strip()
        if not api_key:
            raise ValueError("Set ECW_API_KEY to a key issued by the ECW deployment in ECW_BACKEND_URL")
        if not valid_api_key(api_key):
            raise ValueError("ECW_API_KEY is not an ECW API key: it must be printable ASCII without spaces")
        backend_url = environ.get("ECW_BACKEND_URL", "").strip()
        if not backend_url:
            raise ValueError("Set ECW_BACKEND_URL to the ECW API URL, for example https://api-dev.edgebench.io")
        try:
            validate_url(backend_url)
        except ValueError:
            raise ValueError("ECW_BACKEND_URL must be an HTTPS API URL without credentials, query, or fragment") from None
        if is_production(backend_url) and environ.get("ECW_MCP_ALLOW_PRODUCTION") != "1":
            raise ValueError("ECW_BACKEND_URL is a Production ECW host; set ECW_MCP_ALLOW_PRODUCTION=1 to use it")
        build_dirs = tuple(entry for entry in environ.get("ECW_MCP_BUILD_DIRS", "").split(os.pathsep) if entry)
        relative = [entry for entry in build_dirs if not os.path.isabs(entry)]
        if relative:
            raise ValueError("ECW_MCP_BUILD_DIRS must list absolute folders; relative: " + ", ".join(relative))
        return cls(backend_url.rstrip("/"), api_key, build_dirs)
