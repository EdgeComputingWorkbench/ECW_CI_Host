"""ECW API calls of the MCP adapter: the host client's transport rules, with structured errors."""

from __future__ import annotations

import http.client
import json
import queue
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid

from ..client import validate_url
from ..ecw_client import JSON_LIMIT, USER_AGENT, NoRedirect
from ..errors import ECWError

ERROR_BODY_LIMIT = 4096
DETAIL_LIMIT = 500
FORM_TEXT_FORBIDDEN = re.compile(r'["\r\n]')
# Keys are URL-safe tokens; anything else would break the header (and show up in its error).
API_KEY_PATTERN = re.compile(r"[\x21-\x7e]+")
RETRY_AFTER_PATTERN = re.compile(r"[0-9]{1,6}")


def valid_api_key(value):
    return isinstance(value, str) and API_KEY_PATTERN.fullmatch(value) is not None


class ECWHTTPError(ECWError):
    """ECW answered with an error status; ``detail`` is its message with the key redacted."""

    def __init__(self, method, path, status, detail, retry_after=None):
        super().__init__(f"{method} {path}: HTTP {status}: {detail}")
        self.method, self.path, self.status, self.detail, self.retry_after = method, path, status, detail, retry_after


class ECWTimeout(ECWError):
    """No complete answer in time; a request that reached ECW may still finish there."""


class MCPBackend:
    """HTTPS only, no redirects, bounded responses, and the API key never in an error."""

    def __init__(self, base_url, api_key, *, opener=None):
        validate_url(base_url)
        if not valid_api_key(api_key):
            raise ValueError("ECW_API_KEY must be an ECW API key: printable ASCII without spaces")
        self.base_url, self._api_key = base_url.rstrip("/"), api_key
        self._opener = opener or urllib.request.build_opener(NoRedirect())

    def redact(self, value):
        return value.replace(self._api_key, "[redacted]")

    def get(self, path, params=None, *, timeout=30):
        request = urllib.request.Request(self._url(path, params), headers=self._headers(), method="GET")
        return self._send(request, path, timeout)[1]

    def post_form(self, path, fields, *, file_name, file_content, timeout):
        """POST multipart/form-data: text fields, then the file in a part named ``file``."""
        boundary = f"ecw-mcp-{uuid.uuid4().hex}"
        headers = {**self._headers(), "Content-Type": f"multipart/form-data; boundary={boundary}"}
        body = multipart_body(boundary, fields, file_name, file_content)
        request = urllib.request.Request(self._url(path), data=body, headers=headers, method="POST")
        return self._send(request, path, timeout)

    def _headers(self):
        return {"X-API-Key": self._api_key, "User-Agent": USER_AGENT, "Accept": "application/json"}

    def _url(self, path, params=None):
        if not path.startswith("/") or path.startswith("//") or "?" in path or "#" in path:
            raise ValueError("API paths must be absolute paths; pass query values through params")
        return self.base_url + path + (f"?{urllib.parse.urlencode(params)}" if params else "")

    def _send(self, request, path, timeout):
        """The status and decoded JSON, within ``timeout`` seconds in total.

        urllib's timeout bounds each socket operation, not the whole exchange (nor DNS), so the
        exchange runs in a daemon thread that is abandoned at the deadline. Its answer is then
        lost; callers only use this for reads and for requests a retry replays.
        """
        method, answer = request.get_method(), queue.SimpleQueue()

        def exchange():
            try:
                answer.put((True, self._exchange(request, method, path, timeout)))
            except BaseException as error:  # Handed to the caller below.
                answer.put((False, error))

        threading.Thread(target=exchange, name=f"ecw-mcp {method} {path}", daemon=True).start()
        try:
            completed, value = answer.get(timeout=timeout)
        except queue.Empty:
            raise ECWTimeout(f"{method} {path}: no answer from ECW within {timeout:g} seconds") from None
        if not completed:
            raise value
        return value

    def _exchange(self, request, method, path, timeout):
        try:
            with self._opener.open(request, timeout=timeout) as response:
                status, data = response.status, response.read(JSON_LIMIT + 1)
        except urllib.error.HTTPError as error:
            raise self._http_error(method, path, error) from None
        except urllib.error.URLError as error:
            if isinstance(error.reason, TimeoutError):
                raise ECWTimeout(f"{method} {path}: no answer from ECW in time") from None
            raise ECWError(self.redact(f"{method} {path}: cannot reach ECW: {error.reason}")) from None
        except TimeoutError:
            raise ECWTimeout(f"{method} {path}: no answer from ECW in time") from None
        except (OSError, http.client.HTTPException) as error:
            raise ECWError(self.redact(f"{method} {path}: connection to ECW failed: {error}")) from None
        except ValueError:
            # http.client refuses a header value it cannot send; its message would quote the value.
            raise ECWError(f"{method} {path}: the request could not be sent") from None
        if len(data) > JSON_LIMIT:
            raise ECWError(f"{method} {path}: the response exceeds the size limit")
        try:
            return status, json.loads(data.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise ECWError(f"{method} {path}: ECW returned invalid JSON") from None

    def _http_error(self, method, path, error):
        try:
            # Read past the limit by a key's length, so a key cut at the limit is still redacted whole.
            body = error.read(ERROR_BODY_LIMIT + len(self._api_key))
        except (OSError, http.client.HTTPException):
            body = b""
        finally:
            error.close()
        text = self.redact(body.decode("utf-8", errors="replace"))[:ERROR_BODY_LIMIT]
        detail = error_detail(text) or str(error.reason or "")
        retry_after = (error.headers or {}).get("Retry-After", "").strip()
        seconds = int(retry_after) if RETRY_AFTER_PATTERN.fullmatch(retry_after) else None
        return ECWHTTPError(method, path, error.code, detail, seconds)


def multipart_body(boundary, fields, file_name, file_content):
    for text in (boundary, file_name, *fields, *fields.values()):
        if not isinstance(text, str) or FORM_TEXT_FORBIDDEN.search(text):
            raise ValueError("Form names and values must be text without quotes or line breaks")
    parts = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode("utf-8")
        for name, value in fields.items()
    ]
    parts.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file_name}"\r\n'
        "Content-Type: application/octet-stream\r\n\r\n".encode("utf-8") + file_content + b"\r\n"
    )
    parts.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(parts)


def error_detail(text):
    """The API's error message: FastAPI's ``detail`` (text, object or list), or short plain text."""
    text = text.strip()
    try:
        detail = json.loads(text)["detail"]
    except (ValueError, TypeError, KeyError):
        # An HTML page (proxy or firewall) says nothing useful; the status reason does.
        return "" if text.startswith("<") else _clip(text)
    if isinstance(detail, dict):
        message = detail.get("message")
        extras = ", ".join(f"{key}={value}" for key, value in detail.items() if key != "message")
        return _clip(" ".join(part for part in (str(message or ""), f"[{extras}]" if extras else "") if part))
    if isinstance(detail, list):
        return _clip("; ".join(str(item.get("msg", item)) if isinstance(item, dict) else str(item) for item in detail))
    return _clip(str(detail))


def _clip(text):
    text = " ".join(text.split())
    return text if len(text) <= DETAIL_LIMIT else text[:DETAIL_LIMIT - 1] + "\u2026"
