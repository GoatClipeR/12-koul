"""Bounded provider boundary. Redirects are disabled for authenticated requests."""
import json
import io
import math
import os
import select
import socket
import ssl
import threading
import queue
import time
from copy import deepcopy
from http.client import HTTPException, HTTPSConnection
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, build_opener, getproxies, proxy_bypass, HTTPRedirectHandler
from ..json_guard import safe_loads


class ProviderError(RuntimeError):
    def __init__(self, code, details=None):
        self.code, self.details = code, details or {}
        super().__init__(code)


class Provider(Protocol):
    def complete(self, messages):
        ...


class MockProvider:
    def __init__(self, response=None):
        self.response = response if response is not None else {
            'message': 'Bienvenue chez 12-KOUL ! Que souhaitez-vous composer ?', 'actions': []}
        self.calls = []

    def complete(self, messages):
        self.calls.append(deepcopy(messages))
        return self.response if isinstance(self.response, str) else json.dumps(self.response, ensure_ascii=False)


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if fp is not None:
            fp.close()
        raise ProviderError('PROVIDER_REDIRECT_BLOCKED', {'http_status': code})


def http_transport(url, payload, headers, timeout):
    if urlparse(url).scheme != 'https':
        raise ProviderError('PROVIDER_CONFIGURATION')
    # Identify the application explicitly: Groq rejected urllib's default client with HTTP 403.
    request = Request(url, data=json.dumps(payload).encode(),
                      headers={'User-Agent': '12-KOUL/0.3', **headers}, method='POST')
    # No default opener: all redirects, including same-origin redirects, are rejected.
    with build_opener(NoRedirects()).open(request, timeout=timeout) as response:
        if response.status != 200:
            raise ProviderError('PROVIDER_HTTP_ERROR', {'http_status': response.status})
        return safe_loads(_read_body(response, timeout), max_bytes=1_000_000, max_depth=24)


def _read_body(response, timeout):
    deadline, body = time.monotonic() + timeout, bytearray()
    while len(body) <= 1_000_000:
        if time.monotonic() >= deadline:
            raise ProviderError('PROVIDER_TIMEOUT')
        chunk = response.read1(min(65536, 1_000_001 - len(body)))
        if not chunk:
            break
        body.extend(chunk)
    if len(body) > 1_000_000:
        raise ProviderError('PROVIDER_RESPONSE_TOO_LARGE')
    return bytes(body)


# Keep-alive: urllib opens a new TCP + TLS connection for every call (DNS, handshake
# and certificate store loading each time). Idle connections are kept per host and
# reused by one request at a time; any failure closes the connection instead.
_SSL_CONTEXT = None
_IDLE_CONNECTIONS = []  # (host, port, connection, idle_since)
_IDLE_LOCK = threading.Lock()
_MAX_IDLE_CONNECTIONS = 4
_MAX_IDLE_SECONDS = 120  # Groq kept idle connections open for at least 200 s when measured


def _ssl_context():
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        _SSL_CONTEXT = ssl.create_default_context()  # same verification as urllib
    return _SSL_CONTEXT


def _take_idle(host, port):
    now = time.monotonic()
    with _IDLE_LOCK:
        for index in range(len(_IDLE_CONNECTIONS) - 1, -1, -1):
            idle_host, idle_port, connection, since = _IDLE_CONNECTIONS[index]
            if idle_host == host and idle_port == port:
                del _IDLE_CONNECTIONS[index]
                break
        else:
            return None
    try:
        # A readable idle socket means the server closed it (or sent unexpected data).
        if now - since < _MAX_IDLE_SECONDS and connection.sock is not None \
                and not select.select([connection.sock], [], [], 0)[0]:
            return connection
    except (OSError, ValueError):
        pass
    connection.close()
    return None


def _put_idle(host, port, connection):
    with _IDLE_LOCK:
        _IDLE_CONNECTIONS.append((host, port, connection, time.monotonic()))
        if len(_IDLE_CONNECTIONS) <= _MAX_IDLE_CONNECTIONS:
            return
        oldest = _IDLE_CONNECTIONS.pop(0)[2]
    oldest.close()


def keepalive_transport(url, payload, headers, timeout):
    """Same contract as http_transport, over a reused HTTPS connection."""
    parsed = urlparse(url)
    if parsed.scheme != 'https':
        raise ProviderError('PROVIDER_CONFIGURATION')
    host, port = parsed.hostname, parsed.port or 443
    proxies = getproxies()
    if proxies.get('https') and not proxy_bypass(host):
        return http_transport(url, payload, headers, timeout)  # keep urllib proxy support
    data = json.dumps(payload).encode()
    request_headers = {'User-Agent': '12-KOUL/0.3', **headers}
    for _ in range(2):
        connection = _take_idle(host, port)
        reused = connection is not None
        if reused:
            connection.timeout = timeout
            connection.sock.settimeout(timeout)
        else:
            connection = HTTPSConnection(host, port, timeout=timeout, context=_ssl_context())
        try:
            # http.client never follows redirects; 3xx are mapped below.
            connection.request('POST', parsed.path or '/', body=data, headers=request_headers)
            response = connection.getresponse()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, ssl.SSLEOFError):
            connection.close()
            if reused:
                continue  # stale keep-alive connection: one fresh connection, nothing was answered
            raise
        except BaseException:
            connection.close()
            raise
        try:
            if response.status == 200:
                body = _read_body(response, timeout)
                if response.isclosed() and not response.will_close and connection.sock is not None:
                    _put_idle(host, port, connection)
                    connection = None
                return safe_loads(body, max_bytes=1_000_000, max_depth=24)
            # Same outcomes as the urllib opener with NoRedirects.
            if response.status in (301, 302, 303, 307, 308):
                raise ProviderError('PROVIDER_REDIRECT_BLOCKED', {'http_status': response.status})
            if 200 <= response.status < 300:
                raise ProviderError('PROVIDER_HTTP_ERROR', {'http_status': response.status})
            try:
                error_body = response.read(16384)
            except (OSError, HTTPException):
                error_body = b''  # as with urllib, an unreadable error body is optional
            raise HTTPError(url, response.status, response.reason, response.msg, io.BytesIO(error_body))
        finally:
            if connection is not None:
                connection.close()
    raise ProviderError('PROVIDER_UNAVAILABLE')


# A caller deadline also covers DNS, slow bodies and injected transports. Python
# cannot forcibly kill a blocked thread. At most four transport calls can remain
# outstanding; saturation fails closed and no unbounded work queue is created.
_TRANSPORT_SLOTS = threading.BoundedSemaphore(4)


def deadline_call(fn, args, timeout):
    slots = _TRANSPORT_SLOTS
    if not slots.acquire(blocking=False):
        raise ProviderError('PROVIDER_BUSY')
    result = queue.Queue(maxsize=1)
    def worker():
        try:
            result.put((True, fn(*args)))
        except Exception as exc:
            result.put((False, exc))
        finally:
            slots.release()
    try:
        threading.Thread(target=worker, daemon=True).start()
    except Exception:
        slots.release()
        raise ProviderError('PROVIDER_UNAVAILABLE') from None
    try:
        success, value = result.get(timeout=timeout)
    except queue.Empty:
        raise ProviderError('PROVIDER_TIMEOUT') from None
    if not success:
        raise value
    return value


class CompatibleProvider:
    def __init__(self, *, api_key, model, base_url, timeout=20, max_retries=1,
                 transport=keepalive_transport, overall_timeout=30,
                 reasoning_effort=None, max_completion_tokens=None, rate_limit_wait=0):
        try:
            parsed = urlparse(base_url)
            valid = (isinstance(api_key, str) and api_key.strip() and isinstance(model, str)
                     and model.strip() and parsed.scheme == 'https' and parsed.hostname
                     and not parsed.username and not parsed.password and not parsed.query
                     and not parsed.fragment and (parsed.port is None or 0 < parsed.port <= 65535))
        except (ValueError, TypeError, AttributeError):
            valid = False
        if not valid:
            raise ProviderError('PROVIDER_CONFIGURATION')
        if any(type(t) not in (int, float) or not math.isfinite(t) or not 0 < t <= 120
               for t in (timeout, overall_timeout)):
            raise ProviderError('PROVIDER_CONFIGURATION')
        if type(max_retries) is not int or not 0 <= max_retries <= 3:
            raise ProviderError('PROVIDER_CONFIGURATION')
        # Optional generation settings; None keeps the provider default (unchanged payload).
        if reasoning_effort not in (None, 'low', 'medium', 'high'):
            raise ProviderError('PROVIDER_CONFIGURATION')
        if max_completion_tokens is not None and (type(max_completion_tokens) is not int
                                                  or not 1 <= max_completion_tokens <= 65536):
            raise ProviderError('PROVIDER_CONFIGURATION')
        self.reasoning_effort, self.max_completion_tokens = reasoning_effort, max_completion_tokens
        # Longest Retry-After (seconds) worth waiting out once on a per-minute quota; 0 = never wait.
        if type(rate_limit_wait) not in (int, float) or not math.isfinite(rate_limit_wait) or not 0 <= rate_limit_wait <= 120:
            raise ProviderError('PROVIDER_CONFIGURATION')
        self.rate_limit_wait = rate_limit_wait
        self._api_key = api_key
        self.model, self.base_url = model, base_url.rstrip('/')
        self.timeout, self.max_retries, self.transport = timeout, max_retries, transport
        self.overall_timeout = overall_timeout

    def complete(self, messages):
        payload = {'model': self.model, 'messages': deepcopy(messages),
                   'temperature': 0, 'response_format': {'type': 'json_object'}}
        if self.reasoning_effort is not None:
            payload['reasoning_effort'] = self.reasoning_effort
        if self.max_completion_tokens is not None:
            payload['max_completion_tokens'] = self.max_completion_tokens
        deadline = time.monotonic() + self.overall_timeout
        attempt, quota_waited = 0, 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderError('PROVIDER_TIMEOUT')
            budget = min(self.timeout, remaining)
            details = {'attempts': attempt + 1}
            try:
                data = deadline_call(self.transport, (self.base_url + '/chat/completions', payload,
                    {'Authorization': 'Bearer ' + self._api_key, 'Content-Type': 'application/json'}, budget), budget)
                if time.monotonic() >= deadline:
                    raise ProviderError('PROVIDER_TIMEOUT')
                content = data['choices'][0]['message']['content']
                if not isinstance(content, str):
                    raise ValueError('content must be text')
                if len(content) > 100_000:
                    raise ProviderError('PROVIDER_RESPONSE_TOO_LARGE')
                return content
            except ProviderError as exc:
                if exc.code != 'PROVIDER_TIMEOUT':
                    raise
                code, retryable = exc.code, False  # timed-out work may still be unwinding
            except HTTPError as exc:
                details['http_status'] = exc.code
                code = 'PROVIDER_REDIRECT_BLOCKED' if 300 <= exc.code < 400 else 'PROVIDER_HTTP_ERROR'
                retryable = exc.code >= 500
                if exc.code == 429:
                    # Retrying after 100 ms cannot resolve a provider quota. Preserve
                    # only safe metadata; raw bodies and credentials never reach clients.
                    code = 'PROVIDER_RATE_LIMITED'
                    try:
                        seconds = float((exc.headers or {}).get('retry-after', ''))
                        if math.isfinite(seconds) and 0 <= seconds <= 604800:
                            details['retry_after_seconds'] = math.ceil(seconds)
                    except (ValueError, TypeError):
                        pass
                    try:
                        if exc.fp is not None:
                            body = safe_loads(exc.read(16384), max_bytes=16384, max_depth=8)
                            message = body.get('error', {}).get('message', '')
                            if isinstance(message, str):
                                if 'tokens per day' in message:
                                    details['quota'] = 'daily_tokens'
                                elif 'tokens per minute' in message:
                                    details['quota'] = 'minute_tokens'
                    except Exception:
                        pass  # A malformed error body must still produce HTTP 429.

                if exc.fp is not None:
                    try:
                        exc.fp.close()
                    except Exception:
                        pass  # cleanup must not replace the original structured failure
            except (TimeoutError, socket.timeout):
                code, retryable = 'PROVIDER_TIMEOUT', True
            except URLError as exc:
                code = 'PROVIDER_TIMEOUT' if isinstance(exc.reason, (TimeoutError, socket.timeout)) else 'PROVIDER_UNAVAILABLE'
                retryable = True
            except (OSError, ConnectionError):
                code, retryable = 'PROVIDER_UNAVAILABLE', True
            except (HTTPException, ValueError, KeyError, IndexError, TypeError, RecursionError):
                code, retryable = 'PROVIDER_INVALID_RESPONSE', False
            except Exception:
                code, retryable = 'PROVIDER_UNEXPECTED_ERROR', False
            wait = details.get('retry_after_seconds')
            if (code == 'PROVIDER_RATE_LIMITED' and wait is not None
                    and details.get('quota') != 'daily_tokens'
                    and quota_waited + wait + 1 <= self.rate_limit_wait):
                # A per-minute quota resets by itself: wait it out (plus 1 s margin) instead
                # of failing, as long as the total wait stays within rate_limit_wait, and
                # extend the deadline by the time spent waiting.
                quota_waited += wait + 1
                time.sleep(wait + 1)
                deadline += wait + 1
                continue
            if not retryable or attempt == self.max_retries:
                raise ProviderError(code, details) from None
            delay = min(0.1 * 2 ** attempt, 1.0)
            if time.monotonic() + delay >= deadline:
                raise ProviderError('PROVIDER_TIMEOUT', details)
            time.sleep(delay)
            attempt += 1


def provider_name_from_env():
    # An explicit offline mode is honored; missing selection uses the available key.
    configured = os.getenv('LLM_PROVIDER', '').strip()
    return configured or ('groq' if os.getenv('GROQ_API_KEY', '').strip() else 'mock')


def provider_from_env():
    name = provider_name_from_env()
    if name == 'mock':
        return MockProvider()
    if name not in ('groq', 'compatible'):
        raise ProviderError('PROVIDER_CONFIGURATION')
    try:
        return CompatibleProvider(
            api_key=os.getenv('GROQ_API_KEY' if name == 'groq' else 'LLM_API_KEY', ''),
            model=os.getenv('LLM_MODEL', ''), base_url=os.getenv('LLM_BASE_URL', ''),
            timeout=float(os.getenv('LLM_TIMEOUT_SECONDS', '20')),
            overall_timeout=float(os.getenv('LLM_OVERALL_TIMEOUT_SECONDS', '30')),
            max_retries=int(os.getenv('LLM_MAX_RETRIES', '1')),
            # LLM_KEEPALIVE=0 restores one urllib connection per call.
            transport=http_transport if os.getenv('LLM_KEEPALIVE', '1').strip() == '0' else keepalive_transport,
            reasoning_effort=os.getenv('LLM_REASONING_EFFORT', '').strip() or None,
            max_completion_tokens=int(os.getenv('LLM_MAX_COMPLETION_TOKENS', '').strip() or 0) or None,
            # Wait out a per-minute quota (up to this many seconds in total) instead of failing.
            rate_limit_wait=float(os.getenv('LLM_RATE_LIMIT_MAX_WAIT_SECONDS', '90')))
    except ValueError:
        raise ProviderError('PROVIDER_CONFIGURATION') from None
