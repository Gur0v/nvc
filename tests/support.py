import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from socketserver import ThreadingTCPServer


BINARY = None
LIMIT = 1024 * 1024


def release(tag="v1.2.3", **fields):
    return json.dumps(dict(tag_name=tag, draft=False, prerelease=False, **fields)).encode()


def config(*names):
    return "".join(f"[{name}]\nsource = github\nrepo = owner/{name}\n" for name in names)


def test_env():
    env = {key: os.environ[key] for key in ("ASAN_OPTIONS", "UBSAN_OPTIONS", "LSAN_OPTIONS")
           if key in os.environ}
    env["LC_ALL"] = "C"
    return env


class Fixture:
    def __init__(self):
        self.routes = {}
        self.requests = []
        self.informational = {}
        self.trailers = {}
        self.lock = threading.Condition()
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True
            timeout = 5

            def handle(self):
                try:
                    super().handle()
                except ConnectionResetError:
                    pass

            def log_message(self, *args):
                pass

            def do_GET(self):
                with fixture.lock:
                    fixture.requests.append((self.path, dict(self.headers)))
                try:
                    route = fixture.routes.get(self.path, (404, b"not found", {}))
                    if callable(route):
                        route = route()
                    status, body, headers = route
                    if self.path in fixture.informational:
                        self.send_response_only(103)
                        for key, value in fixture.informational[self.path].items():
                            self.send_header(key, value)
                        self.end_headers()
                    self.send_response(status)
                    chunks = body if isinstance(body, list) else [body]
                    trailers = fixture.trailers.get(self.path)
                    if trailers is None:
                        self.send_header("Content-Length", str(sum(map(len, chunks))))
                    else:
                        self.send_header("Transfer-Encoding", "chunked")
                        self.send_header("Trailer", ", ".join(trailers))
                    self.send_header("Content-Type", "application/json")
                    for key, value in headers.items():
                        self.send_header(key, value)
                    self.end_headers()
                    for chunk in chunks:
                        if trailers is not None:
                            if not chunk:
                                continue
                            self.wfile.write(f"{len(chunk):x}\r\n".encode())
                        self.wfile.write(chunk)
                        if trailers is not None:
                            self.wfile.write(b"\r\n")
                        self.wfile.flush()
                        if len(chunks) > 1:
                            time.sleep(0.001)
                    if trailers is not None:
                        self.wfile.write(b"0\r\n")
                        for key, value in trailers.items():
                            self.wfile.write(f"{key}: {value}\r\n".encode())
                        self.wfile.write(b"\r\n")
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass

        class Server(ThreadingTCPServer):
            request_queue_size = 128

        self.server = Server(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def add(self, name, body=None, status=200, headers=None):
        self.routes[f"/repos/owner/{name}/releases/latest"] = (
            status, release() if body is None else body, headers or {}
        )

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


class NvcTestCase(unittest.TestCase):
    def setUp(self):
        self.fixture = Fixture()
        self.addCleanup(self.fixture.close)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "versions.ini"

    def fixture_env(self, overrides=None):
        env = test_env()
        env.update(NVC_TEST_URL=self.fixture.url, NVC_TEST_TIMEOUT_MS="5000")
        env.update(overrides or {})
        return env

    def command(self, args, use_config=True):
        args = list(args)
        command = [BINARY]
        if args and args[0] in ("check", "compare", "accept"):
            command.append(args.pop(0))
        if use_config:
            command += ["-c", str(self.path)]
        return command + args

    def run_nvc(self, text=None, args=(), env=None, use_config=True):
        if text is not None:
            self.path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return subprocess.run(self.command(args, use_config), env=self.fixture_env(env),
                              capture_output=True, timeout=15)

    def assert_result(self, result, stdout):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, b"")
        self.assertEqual(result.stdout, stdout)

    def assert_failure(self, result, name=None, pattern=None):
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertTrue(result.stderr.strip())
        if name is not None:
            self.assertIn(name.encode(), result.stderr)
        if pattern is not None:
            self.assertRegex(result.stderr.decode(errors="replace").lower(), pattern)

    def assert_no_network(self):
        self.assertEqual(self.fixture.requests, [])

    def state_args(self, command, *names):
        return (command, "-s", str(Path(self.directory.name) / "state.json"), *names)
