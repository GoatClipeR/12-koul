"""Keep-alive transport: local plain-HTTP server stands in for HTTPS. No live network."""
import json
import os
import threading
import unittest
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from backend.app.services.llm import providers
from backend.app.services.llm.providers import CompatibleProvider, ProviderError, keepalive_transport

OK = {'choices': [{'message': {'content': '{"message":"ok","actions":[]}'}}]}


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'  # keep-alive, as served by the provider

    def log_message(self, *args):
        pass

    def do_POST(self):
        server = self.server
        server.connections.add(self.client_address)
        body = self.rfile.read(int(self.headers['Content-Length']))
        server.requests.append((self.path, dict(self.headers), json.loads(body)))
        status, headers, data, close = server.replies.pop(0) if server.replies else (200, {}, json.dumps(OK).encode(), False)
        self.send_response(status)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)
        if close:  # silently drop the socket, as an idle-timeout on the server side would
            self.wfile.flush()
            self.close_connection = True


class KeepAliveTransportTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.connections, self.server.requests, self.server.replies = set(), [], []
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.idle = []
        self.url = 'https://127.0.0.1:%d/v1/chat/completions' % self.server.server_port
        # Same http.client code path without TLS; certificates are not part of this contract.
        self.patches = [patch.object(providers, 'HTTPSConnection',
                                     lambda host, port, timeout, context: HTTPConnection(host, port, timeout=timeout)),
                        patch.object(providers, '_IDLE_CONNECTIONS', self.idle),
                        patch.dict(os.environ, {'NO_PROXY': '*'})]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()
        for *_, connection, _since in self.idle:
            connection.close()
        self.server.shutdown()
        self.server.server_close()

    def provider(self, **kwargs):
        return CompatibleProvider(api_key='dummy-audit-only', model='dummy-model',
                                  base_url=self.url.rsplit('/chat/completions', 1)[0], **kwargs)

    def test_connection_is_reused_with_same_payload_and_headers(self):
        provider = self.provider()
        self.assertIs(provider.transport, keepalive_transport)
        for _ in range(3):
            self.assertEqual(provider.complete([{'role': 'user', 'content': 'é'}]), '{"message":"ok","actions":[]}')
        self.assertEqual(len(self.server.requests), 3)
        self.assertEqual(len(self.server.connections), 1)
        path, headers, payload = self.server.requests[0]
        self.assertEqual(path, '/v1/chat/completions')
        self.assertEqual(headers['User-Agent'], '12-KOUL/0.3')
        self.assertEqual(headers['Authorization'], 'Bearer dummy-audit-only')
        # Default payload is unchanged: no reasoning or completion cap unless configured.
        self.assertEqual(payload, {'model': 'dummy-model', 'messages': [{'role': 'user', 'content': 'é'}],
                                   'temperature': 0, 'response_format': {'type': 'json_object'}})

    def test_stale_idle_connection_is_replaced_transparently(self):
        self.server.replies.append((200, {}, json.dumps(OK).encode(), True))
        self.assertEqual(keepalive_transport(self.url, {}, {}, 2), OK)
        self.assertEqual(keepalive_transport(self.url, {}, {}, 2), OK)
        self.assertEqual(len(self.server.requests), 2)
        self.assertEqual(len(self.server.connections), 2)
        # Closure not yet visible when reused: the send/read failure gets one fresh connection.
        self.server.replies.append((200, {}, json.dumps(OK).encode(), True))
        self.assertEqual(keepalive_transport(self.url, {}, {}, 2), OK)
        with patch.object(providers.select, 'select', return_value=([], [], [])):
            self.assertEqual(keepalive_transport(self.url, {}, {}, 2), OK)
        self.assertEqual(len(self.server.requests), 4)

    def test_redirects_errors_and_rate_limits_keep_existing_mapping(self):
        for status in (301, 302, 303, 307, 308):
            self.server.replies.append((status, {'Location': 'https://other.example/'}, b'', False))
            with self.assertRaises(ProviderError) as caught:
                self.provider().complete([])
            self.assertEqual((caught.exception.code, caught.exception.details), ('PROVIDER_REDIRECT_BLOCKED', {'http_status': status}))
        self.server.replies.append((429, {'Retry-After': '7'}, json.dumps({'error': {'message': 'tokens per minute secret'}}).encode(), False))
        with self.assertRaises(ProviderError) as caught:
            self.provider(max_retries=3).complete([])
        self.assertEqual(caught.exception.code, 'PROVIDER_RATE_LIMITED')
        self.assertEqual(caught.exception.details, {'attempts': 1, 'http_status': 429, 'retry_after_seconds': 7, 'quota': 'minute_tokens'})
        self.server.replies.append((500, {}, b'secret', False))
        self.assertEqual(self.provider().complete([]), '{"message":"ok","actions":[]}')  # 5xx retried once
        self.server.replies.append((401, {}, b'secret', False))
        with self.assertRaises(ProviderError) as caught:
            self.provider().complete([])
        self.assertEqual(caught.exception.details, {'attempts': 1, 'http_status': 401})

    def test_invalid_body_and_http_scheme(self):
        self.server.replies.append((200, {}, b'not json', False))
        with self.assertRaises(ProviderError) as caught:
            self.provider().complete([])
        self.assertEqual(caught.exception.code, 'PROVIDER_INVALID_RESPONSE')
        with self.assertRaises(ProviderError) as caught:
            keepalive_transport('http://127.0.0.1/', {}, {'Authorization': 'Bearer dummy'}, 1)
        self.assertEqual(caught.exception.code, 'PROVIDER_CONFIGURATION')
        self.assertEqual(len(self.server.requests), 1)  # the http:// call sent nothing

    def test_optional_generation_settings_and_env(self):
        self.provider(reasoning_effort='low', max_completion_tokens=2048).complete([])
        self.assertEqual(self.server.requests[-1][2]['reasoning_effort'], 'low')
        self.assertEqual(self.server.requests[-1][2]['max_completion_tokens'], 2048)
        for kwargs in ({'reasoning_effort': 'fast'}, {'max_completion_tokens': 0}, {'max_completion_tokens': '10'}):
            with self.assertRaises(ProviderError):
                self.provider(**kwargs)
        env = {'LLM_PROVIDER': 'groq', 'GROQ_API_KEY': 'dummy', 'LLM_MODEL': 'm', 'LLM_BASE_URL': 'https://api.example/v1'}
        with patch.dict(os.environ, env, clear=True):
            default = providers.provider_from_env()
            self.assertEqual((default.transport, default.reasoning_effort, default.max_completion_tokens),
                             (keepalive_transport, None, None))
        with patch.dict(os.environ, {**env, 'LLM_KEEPALIVE': '0', 'LLM_REASONING_EFFORT': 'medium',
                                     'LLM_MAX_COMPLETION_TOKENS': '4096'}, clear=True):
            custom = providers.provider_from_env()
            self.assertEqual((custom.transport, custom.reasoning_effort, custom.max_completion_tokens),
                             (providers.http_transport, 'medium', 4096))
        with patch.dict(os.environ, {**env, 'LLM_REASONING_EFFORT': 'turbo'}, clear=True):
            with self.assertRaises(ProviderError):
                providers.provider_from_env()


if __name__ == '__main__':
    unittest.main()
