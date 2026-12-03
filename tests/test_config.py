import os
import subprocess

from support import LIMIT, NvcTestCase, config, release


class ConfigTests(NvcTestCase):
    def test_valid_config_and_exact_versions(self):
        self.fixture.add("first", release("v01.2+build-β"))
        self.fixture.add("Second", release("release candidate"))
        text = "# comment\n; comment\n\n[ first ]\n source = github \n repo = owner/first \n\n[Second]\nsource=github\nrepo=owner/Second\n"
        result = self.run_nvc(text)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "first\tv01.2+build-β\nSecond\trelease candidate\n".encode())
        self.assertEqual(result.stderr, b"")
        self.assertCountEqual([r[0] for r in self.fixture.requests], list(self.fixture.routes))
        for _, headers in self.fixture.requests:
            self.assertTrue(headers.get("User-Agent"))
            self.assertNotIn("Authorization", headers)

    def test_selection_uses_config_order(self):
        for name in ("first", "second", "third"):
            self.fixture.add(name)
        result = self.run_nvc(config("first", "second", "third"), ("third", "first"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"first\tv1.2.3\nthird\tv1.2.3\n")
        self.assertCountEqual([r[0] for r in self.fixture.requests], [
            "/repos/owner/first/releases/latest", "/repos/owner/third/releases/latest"
        ])

    def test_large_config_lookup_and_duplicate_selection(self):
        names = [f"p{i:05d}" for i in reversed(range(12000))]
        selected = [names[0], names[len(names) // 2], names[-1]]
        for name in selected:
            self.fixture.add(name)
        result = self.run_nvc(config(*names), tuple(reversed(selected)) * 1000)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "".join(f"{name}\tv1.2.3\n" for name in selected).encode())
        self.assertEqual(len(self.fixture.requests), len(selected))
        self.fixture.requests.clear()
        for missing in ("a", "p06000x", "z"):
            result = self.run_nvc(args=(selected[0], missing))
            self.assert_failure(result, missing, "unknown project")
            self.assertEqual(result.stdout, b"")
            self.assert_no_network()
        result = self.run_nvc(config(*names, names[0]), (names[-1],))
        self.assert_failure(result, names[0], "duplicate section")
        self.assertEqual(result.stdout, b"")
        self.assert_no_network()

    def test_invalid_configs_before_any_request(self):
        cases = {
            "duplicate section": config("good", "good"),
            "duplicate source": config("good") + "source=github\n",
            "duplicate repo": config("good") + "repo=other/repo\n",
            "unknown key": config("good") + "token=secret\n",
            "unknown source": config("good") + "[bad]\nsource=gitlab\nrepo=a/b\n",
            "missing source": config("good") + "[bad]\nrepo=a/b\n",
            "missing repo": config("good") + "[bad]\nsource=github\n",
            "empty source": "[bad]\nsource=\nrepo=a/b\n",
            "empty repo": "[bad]\nsource=github\nrepo=\n",
            "outside section": "source=github\n" + config("good"),
            "empty section": "[]\nsource=github\nrepo=a/b\n",
            "malformed section": "[bad\nsource=github\nrepo=a/b\n",
            "missing equals": config("good") + "broken\n",
            "case sensitive key": "[bad]\nSource=github\nrepo=a/b\n",
            "case sensitive source": "[bad]\nsource=GitHub\nrepo=a/b\n",
            "literal quotes": "[bad]\nsource=\"github\"\nrepo=a/b\n",
            "no inline comments": "[bad]\nsource=github # comment\nrepo=a/b\n",
        }
        self.fixture.add("good")
        for label, text in cases.items():
            with self.subTest(label=label):
                result = self.run_nvc(text)
                self.assert_failure(result)
                self.assertEqual(result.stdout, b"")
                self.assert_no_network()

    def test_unselected_invalid_config_is_rejected(self):
        self.fixture.add("good")
        result = self.run_nvc(config("good") + "[bad]\nsource=github\n", ("good",))
        self.assert_failure(result)
        self.assert_no_network()

    def test_config_boundaries_and_repository_values(self):
        self.fixture.add("good")
        for text in (config("good").replace("\n", "\r\n"), config("good").rstrip("\n")):
            result = self.run_nvc(text)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, b"good\tv1.2.3\n")
        invalid = [b"", b"# only comments\n", b"[bad\x00]\n", b"[bad\tname]\n",
                   b"[bad]\nsource=github\nrepo=a/b\x00\n", b"#" + b"x" * LIMIT]
        for repo in ("/name", "owner/", "a/b/c", "a/..", "a/.", "a/b?x", "a/b#x", "a/b x", "a/b%20"):
            invalid.append(f"[bad]\nsource=github\nrepo={repo}\n".encode())
        for text in invalid:
            with self.subTest(text=text[:80]):
                self.fixture.requests.clear()
                result = self.run_nvc(text)
                self.assert_failure(result)
                self.assertEqual(result.stdout, b"")
                self.assert_no_network()
        text = config("good")
        text += "#" + "x" * (LIMIT - len(text) - 1)
        result = self.run_nvc(text)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = self.run_nvc(config("good"), ("good", "good"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"good\tv1.2.3\n")

    def test_cli_errors(self):
        cases = [("--unknown",), ("-j",), ("-c",), ("-c", ""),
                 ("-s", "state.json"), ("check",), ("compare",), ("accept",),
                 ("check", "-s", ""), ("missing",), ("GOOD",)]
        cases += [("-j", value) for value in ("0", "-1", "65", "1x", "1.5", "", "9999999999999999999999999999")]
        for args in cases:
            with self.subTest(args=args):
                result = self.run_nvc(config("good"), args)
                self.assert_failure(result)
                self.assertEqual(result.stdout, b"")
                self.assert_no_network()
        self.assert_failure(self.run_nvc(args=(), use_config=False))
        self.assert_no_network()

    def test_missing_config_file(self):
        self.assert_failure(self.run_nvc())
        self.assert_no_network()

    def test_help_and_version(self):
        for option in ("--help", "--version"):
            with self.subTest(option=option):
                result = self.run_nvc(args=(option,), use_config=False)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue(result.stdout.strip())
                self.assertEqual(result.stderr, b"")
                self.assert_no_network()

    def test_stdout_failures(self):
        self.fixture.add("good")
        self.assert_result(self.run_nvc(config("good"), self.state_args("check")),
                           b"good\tv1.2.3\n")
        for args in (("--help",), ("--version",), (), self.state_args("compare")):
            with self.subTest(args=args), open(os.devnull, "rb") as output:
                result = subprocess.run(self.command(args), env=self.fixture_env(),
                                        stdout=output, stderr=subprocess.PIPE, timeout=15)
                self.assert_failure(result, pattern="cannot write stdout")

    def test_source_configuration_security(self):
        for host in ("http://example.org", "https://user:secret@example.org", "https://example.org/#x", "https://example.org#", "https://example.org?x", "https://example.org/path", "https:///example.org", "https://"):
            self.assert_failure(self.run_nvc(f"[good]\nsource=forgejo\nrepo=owner/good\nhost={host}\n"))
            self.assert_no_network()
        for expression in ("[", "no-capture"):
            self.assert_failure(self.run_nvc(f"[good]\nsource=regex\nurl=https://example.org/versions\npattern={expression}\n"))
            self.assert_no_network()
        route = "/api/v1/repos/owner/good/releases?draft=false&pre-release=false&limit=100&page=1"
        self.fixture.routes[route] = (200, b'[{"tag_name":"v1","draft":false,"prerelease":false}]', {})
        result = self.run_nvc("[good]\nsource=forgejo\nrepo=owner/good\nhost=https://example.org:8443\ntoken_env=FORGE_TOKEN\n", env={"FORGE_TOKEN": "forge-secret", "GITHUB_TOKEN": "github-secret"})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.fixture.requests[-1][1]["Authorization"], "Bearer forge-secret")
        self.assertNotIn(b"secret", result.stdout + result.stderr)

    def test_dot_repository_components(self):
        for source, host, repo in (
            ("github", "", "./good"),
            ("forgejo", "host=https://example.org\n", "../good"),
            ("gitlab", "host=https://example.org\n", "owner/./good"),
        ):
            self.assert_failure(self.run_nvc(f"[good]\nsource={source}\n{host}repo={repo}\n"))
        self.assert_no_network()

    def test_invalid_utf8_configuration(self):
        for text in (b"[g\xffood]\nsource=github\nrepo=owner/good\n",
                     config("good").encode() + b"prefix=\xc3\n"):
            self.assert_failure(self.run_nvc(text, self.state_args("check")), pattern="utf-8")
        self.assertEqual(self.fixture.requests, [])
