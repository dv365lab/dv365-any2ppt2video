"""Connection failures retain a safe, actionable category without leaking URLs."""
import socket
import ssl
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading
import unittest
from urllib.error import URLError
from urllib.request import Request
from unittest.mock import patch

from authoring.llm import LLMClient, LLMConfig, LLMConnectionError
from authoring import llm


class ConnectionDiagnosticsTests(unittest.TestCase):
    def test_network_errors_report_their_category_without_raw_exception_details(self):
        cases = [(URLError(socket.timeout('secret-token')), 'timeout', '超时'),
                 (URLError(socket.gaierror(11001, 'secret-token')), 'dns', '域名'),
                 (URLError(ssl.SSLEOFError('secret-token')), 'tls_eof', '提前断开'),
                 (URLError(ssl.SSLCertVerificationError('secret-token')), 'tls_cert', '证书校验'),
                 (URLError(ssl.SSLError('secret-token')), 'tls', 'TLS'),
                 (ConnectionResetError(10054, 'secret-token'), 'connection_reset', '重置')]
        client = LLMClient(LLMConfig(model='test', retries=0))
        for failure, kind, hint in cases:
            with self.subTest(kind=kind), patch('authoring.llm.request.urlopen', side_effect=failure):
                with self.assertRaises(LLMConnectionError) as raised:
                    client.complete('system', 'prompt')
                self.assertEqual(raised.exception.kind, kind)
                self.assertIn(hint, str(raised.exception))
                self.assertNotIn('secret-token', str(raised.exception))
                if kind == 'connection_reset':
                    self.assertEqual(raised.exception.system_error, 10054)
                    self.assertEqual(raised.exception.phase, 'connect_or_headers')

    def test_handshake_eof_switches_address_but_certificate_failure_does_not(self):
        request = Request('https://example.test/v1/chat/completions', data=b'{}')
        def do_handshake():
            raise ssl.SSLEOFError(8, 'unexpected eof')
        def open_failed(*args, **kwargs):
            try:
                do_handshake()
            except ssl.SSLEOFError as exc:
                raise URLError(exc)
        with patch.object(llm.request, 'urlopen', side_effect=open_failed), \
                patch.object(llm.request, 'getproxies', return_value={}), \
                patch.object(llm, '_open_alternate_https', return_value='response') as alternate:
            self.assertEqual(llm._open_model_url(request, timeout=10), 'response')
            alternate.assert_called_once_with(request, timeout=10)
        with patch.object(llm.request, 'urlopen', side_effect=open_failed), \
                patch.object(llm.request, 'getproxies', return_value={'https': 'http://proxy'}), \
                patch.object(llm, '_open_alternate_https') as alternate:
            with self.assertRaises(URLError):
                llm._open_model_url(request, timeout=10)
            alternate.assert_not_called()
        for failure, proxies in ((URLError(ssl.SSLCertVerificationError('invalid')), {}),
                                 (URLError(ssl.SSLEOFError('unexpected eof')), {'https': 'http://proxy'})):
            with self.subTest(failure=type(failure.reason).__name__, proxy=bool(proxies)), \
                    patch.object(llm.request, 'urlopen', side_effect=failure), \
                    patch.object(llm.request, 'getproxies', return_value=proxies), \
                    patch.object(llm, '_open_alternate_https') as alternate:
                with self.assertRaises(URLError):
                    llm._open_model_url(request, timeout=10)
                alternate.assert_not_called()

    def test_eof_after_request_was_sent_does_not_use_handshake_fallback(self):
        request = Request('https://example.test/v1/chat/completions', data=b'{}')
        def read_response():
            raise ssl.SSLEOFError(8, 'unexpected eof after request')
        def open_failed(*args, **kwargs):
            try:
                read_response()
            except ssl.SSLEOFError as exc:
                raise URLError(exc)
        with patch.object(llm.request, 'urlopen', side_effect=open_failed), \
                patch.object(llm.request, 'getproxies', return_value={}), \
                patch.object(llm, '_open_alternate_https') as alternate:
            with self.assertRaises(URLError):
                llm._open_model_url(request, timeout=10)
            alternate.assert_not_called()

    def test_windows_connection_reset_during_handshake_uses_alternate_address(self):
        request = Request('https://example.test/v1/chat/completions', data=b'{}')
        for wrapped in (False, True):
            def do_handshake():
                raise ConnectionResetError(10054, 'secret-token')
            def open_failed(*args, **kwargs):
                try:
                    do_handshake()
                except ConnectionResetError as exc:
                    if wrapped:
                        raise URLError(exc)
                    raise
            with self.subTest(wrapped=wrapped), \
                    patch.object(llm.request, 'urlopen', side_effect=open_failed), \
                    patch.object(llm.request, 'getproxies', return_value={}), \
                    patch.object(llm, '_open_alternate_https', return_value='response') as alternate:
                self.assertEqual(llm._open_model_url(request, timeout=10), 'response')
                alternate.assert_called_once_with(request, timeout=10)

    def test_reset_after_request_was_sent_does_not_use_handshake_fallback(self):
        request = Request('https://example.test/v1/chat/completions', data=b'{}')
        with patch.object(llm.request, 'urlopen', side_effect=URLError(ConnectionResetError(10054, 'reset'))), \
                patch.object(llm.request, 'getproxies', return_value={}), \
                patch.object(llm, '_open_alternate_https') as alternate:
            with self.assertRaises(URLError):
                llm._open_model_url(request, timeout=10)
            alternate.assert_not_called()

    def test_alternate_address_keeps_original_hostname_and_tls_verification(self):
        context = ssl.create_default_context()
        connection = llm._AlternateHTTPSConnection('example.test', addresses=['192.0.2.2', '192.0.2.1'],
                                                  context=context, timeout=10)
        attempted = []
        def connect_tcp(address, timeout=None, source_address=None):
            attempted.append(address)
            if len(attempted) == 1:
                raise ssl.SSLEOFError('eof')
            return object()
        def connect_tls(instance):
            self.assertEqual(instance.host, 'example.test')
            self.assertTrue(instance._context.check_hostname)
            self.assertEqual(instance._context.verify_mode, ssl.CERT_REQUIRED)
            instance._create_connection((instance.host, instance.port), instance.timeout, instance.source_address)
        with patch.object(socket, 'create_connection', side_effect=connect_tcp), \
                patch.object(http.client.HTTPSConnection, 'connect', connect_tls):
            connection.connect()
        self.assertEqual(attempted, [('192.0.2.2', 443), ('192.0.2.1', 443)])

    def test_https_handler_supplies_the_verified_default_ssl_context(self):
        handler = llm._AlternateHTTPSHandler('example.test', ['192.0.2.2'])
        req = Request('https://example.test/v1')
        with patch.object(handler, 'do_open', return_value='response') as opened:
            self.assertEqual(handler.https_open(req), 'response')
        self.assertTrue(opened.call_args.kwargs['context'].check_hostname)
        self.assertEqual(opened.call_args.kwargs['context'].verify_mode, ssl.CERT_REQUIRED)

    def test_failed_handshake_then_alternate_address_can_read_response(self):
        received = []
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append(self.rfile.read(int(self.headers['Content-Length'])))
                self.send_response(200)
                self.send_header('Content-Length', '2')
                self.end_headers()
                self.wfile.write(b'OK')
            def log_message(self, *_args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(server.shutdown)
        failures = []
        failed_socket = unittest.mock.Mock()
        def connect_tls(connection):
            if not failures:
                failures.append(True)
                connection.sock = failed_socket
                raise ssl.SSLEOFError(8, 'simulated failed TLS handshake')
            connection.sock = socket.create_connection(server.server_address, timeout=5)
        conn = llm._AlternateHTTPSConnection('example.test', addresses=['192.0.2.2', '192.0.2.1'],
                                            context=ssl.create_default_context(), timeout=5)
        self.addCleanup(conn.close)
        with patch.object(http.client.HTTPSConnection, 'connect', connect_tls):
            conn.request('POST', '/v1/chat/completions', body=b'{}')
            response = conn.getresponse()
            self.assertEqual((response.status, response.read()), (200, b'OK'))
        self.assertEqual(received, [b'{}'])
        failed_socket.close.assert_called_once()


if __name__ == '__main__':
    unittest.main()
