import threading
import time

from support import LIMIT, NvcTestCase, config, release


class HttpTests(NvcTestCase):
    def test_fragmented_responses(self):
        body = release("fragmented-β", padding="x" * 150000)
        for length in (len(body), LIMIT, LIMIT + 1):
            with self.subTest(length=length):
                padded = body + b" " * (length - len(body))
                chunks = [padded[i:i + 8191] for i in range(0, len(padded), 8191)]
                self.fixture.add("fragmented", chunks)
                result = self.run_nvc(config("fragmented"))
                if length <= LIMIT:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, "fragmented\tfragmented-β\n".encode())
                else:
                    self.assert_failure(result, "fragmented", "exceeds")
                    self.assertEqual(result.stdout, b"")

    def test_http_errors(self):
        for status in (401, 403, 404, 429, 500, 503):
            with self.subTest(status=status):
                self.fixture.add("bad", b'{"message":"fixture failure"}', status)
                result = self.run_nvc(config("bad"))
                self.assert_failure(result, "bad")
                if status == 403:
                    self.assertRegex(result.stderr.lower(), b"rate|permission")
                if status == 429:
                    self.assertIn(b"rate", result.stderr.lower())
                self.assertEqual(result.stdout, b"")

    def test_redirects_are_not_followed(self):
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status):
                self.fixture.requests.clear()
                self.fixture.routes["/redirect-target"] = (200, release(), {})
                self.fixture.add("redirect", status=status, headers={"Location": self.fixture.url + "/redirect-target"})
                result = self.run_nvc(config("redirect"), env={"GITHUB_TOKEN": "fixture-secret"})
                self.assert_failure(result, "redirect")
                self.assertEqual(result.stdout, b"")
                self.assertEqual([r[0] for r in self.fixture.requests], ["/repos/owner/redirect/releases/latest"])
                self.assertNotIn(b"fixture-secret", result.stderr)

    def test_response_header_size_boundary(self):
        prefix = "X-Boundary: "
        for size in (8192, 8193):
            with self.subTest(size=size):
                self.fixture.add("good", headers={"X-Boundary": "x" * (size - len(prefix) - 2)})
                result = self.run_nvc(config("good"))
                if size == 8192:
                    self.assert_result(result, b"good\tv1.2.3\n")
                else:
                    self.assert_failure(result, "good", "response header exceeds 8 kib")
                    self.assertEqual(result.stdout, b"")

    def test_response_size_boundary(self):
        body = release("boundary")
        self.fixture.add("boundary", body + b" " * (LIMIT - len(body)))
        result = self.run_nvc(config("boundary"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"boundary\tboundary\n")
        for extra in (1, 65536):
            with self.subTest(extra=extra):
                self.fixture.add("boundary", body + b" " * (LIMIT + extra - len(body)))
                result = self.run_nvc(config("boundary"))
                self.assert_failure(result, "boundary", r"size|large|limit|exceed")
                self.assertEqual(result.stdout, b"")

    def test_timeout_and_partial_success(self):
        release_slow = threading.Event()
        self.fixture.routes["/repos/owner/slow/releases/latest"] = (
            lambda: (200, release(), {}) if release_slow.wait(5) else (500, b"", {})
        )
        self.fixture.add("good", release("v2"))
        try:
            result = self.run_nvc(config("slow", "good"), env={"NVC_TEST_TIMEOUT_MS": "1000"})
        finally:
            release_slow.set()
        self.assert_failure(result, "slow", r"timed?\s*out|timeout")
        self.assertEqual(result.stdout, b"good\tv2\n")
        self.assertNotIn(b"good", result.stderr)

    def test_partial_failure_preserves_success_order(self):
        later_started = threading.Event()
        self.fixture.routes["/repos/owner/first/releases/latest"] = (
            lambda: (200, release("v-first"), {}) if later_started.wait(4) else (500, b"", {})
        )
        self.fixture.add("last", release("v-last"))

        def bad_response():
            later_started.set()
            return 200, b"not json", {}

        self.fixture.routes["/repos/owner/bad/releases/latest"] = bad_response
        result = self.run_nvc(config("first", "last", "bad"), ("-j", "2"))
        self.assert_failure(result, "bad")
        self.assertEqual(result.stdout, b"first\tv-first\nlast\tv-last\n")
        self.assertNotIn(b"first", result.stderr)
        self.assertNotIn(b"last", result.stderr)
        self.assertEqual(len(self.fixture.requests), 3)

    def test_concurrency_and_output_order(self):
        for jobs, expected in (("1", 1), ("3", 3), (None, 8), ("64", 12)):
            with self.subTest(jobs=jobs):
                self.fixture.requests.clear()
                names = [f"p{i}" for i in range(12)]
                arrived = 0
                active = 0
                peak = 0

                def response():
                    nonlocal arrived, active, peak
                    with self.fixture.lock:
                        arrived += 1
                        active += 1
                        peak = max(peak, active)
                        self.fixture.lock.notify_all()
                        ready = self.fixture.lock.wait_for(lambda: arrived >= expected, timeout=4)
                    time.sleep(0.04)
                    with self.fixture.lock:
                        active -= 1
                    return (200, release(), {}) if ready else (500, b"", {})
                for name in names:
                    self.fixture.routes[f"/repos/owner/{name}/releases/latest"] = response
                result = self.run_nvc(config(*names), () if jobs is None else ("-j", jobs))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, "".join(f"{name}\tv1.2.3\n" for name in names).encode())
                self.assertEqual(peak, expected)
                self.assertEqual(len(self.fixture.requests), len(names))

    def test_token_header_and_no_leak(self):
        token = "fixture-token_123.abc"
        self.fixture.add("good")
        result = self.run_nvc(config("good"), env={"GITHUB_TOKEN": token})
        self.assertEqual(result.returncode, 0, result.stderr)
        headers = {key.lower(): value for key, value in self.fixture.requests[0][1].items()}
        self.assertIn(headers.get("authorization"), ("Bearer " + token, "token " + token))
        self.assertNotIn(token.encode(), result.stdout + result.stderr)
        self.fixture.add("good", status=401)
        result = self.run_nvc(config("good"), env={"GITHUB_TOKEN": token})
        self.assert_failure(result, "good")
        self.assertNotIn(token.encode(), result.stdout + result.stderr)

    def test_invalid_tokens_before_network(self):
        for control in (*range(1, 33), 127):
            token = "secret" + chr(control) + "suffix"
            with self.subTest(control=control):
                result = self.run_nvc(config("good"), env={"GITHUB_TOKEN": token})
                self.assert_failure(result)
                self.assertEqual(result.stdout, b"")
                self.assertNotIn(b"secret", result.stderr)
                self.assertNotIn(b"suffix", result.stderr)
                self.assert_no_network()

    def test_invalid_token_isolated(self):
        self.fixture.add("good")
        text = config("bad") + "token_env=NVC_BAD_TOKEN\n" + config("good")
        result = self.run_nvc(text, env={"NVC_BAD_TOKEN": "invalid token"})
        self.assert_failure(result, "bad", "invalid authentication token")
        self.assertEqual(result.stdout, b"good\tv1.2.3\n")
        self.assertEqual(len(self.fixture.requests), 1)
