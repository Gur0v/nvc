import json

from support import LIMIT, NvcTestCase, config, release


class SourcesTests(NvcTestCase):
    def test_numeric_tags(self):
        route = "/repos/owner/good/tags?per_page=100&page="
        text = "[good]\nsource=github-tags\nrepo=owner/good\nsort=numeric\n"
        cases = [(["16.2", "17.0"], "17.0"), (["9", "10"], "10"),
                 (["1.9.99", "1.10.0"], "1.10.0"),
                 (["18446744073709551615", "18446744073709551616"], "18446744073709551616"),
                 (["9" * 2000, "1" + "0" * 2000], "1" + "0" * 2000),
                 (["01.00", "1", "1.0.0"], "01.00"),
                 (["0", "0.0.1", "0.0"], "0.0.1")]
        for values, expected in cases:
            with self.subTest(values=values):
                self.fixture.routes[route + "1"] = (200, json.dumps([{"name": v} for v in values]).encode(), {})
                result = self.run_nvc(text)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, ("good\t" + expected + "\n").encode())
        self.fixture.routes[route + "1"] = (200, b'[{"name":"16.2"},{"name":"17.0"}]', {})
        self.assert_result(self.run_nvc(text.replace("sort=numeric\n", "")), b"good\t16.2\n")
        for bad in ("1.", ".1", "1..2", "v1", "1-rc", "1+2", "-1", "1 2", "١.2"):
            self.fixture.routes[route + "1"] = (200, json.dumps([{"name": "20"}, {"name": bad}]).encode(), {})
            result = self.run_nvc(text)
            self.assert_failure(result, "good", "numeric")
            self.assertEqual(result.stdout, b"")
        self.fixture.routes[route + "1"] = (200, b'[{"name":"nightly"},{"name":"v17.0"},{"name":"v18.0"}]', {})
        result = self.run_nvc(text + "include_regex=^v\nexclude_regex=18\nprefix=v\n")
        self.assertEqual(result.stdout, b"good\t17.0\n")
        for source in ("github", "gitlab", "forgejo", "gitea", "regex", "github-commit"):
            self.assert_failure(self.run_nvc(text.replace("github-tags", source)))
        for option in ("sort=api", "sort=Numeric", "sort=", "sort=numeric\nsort=numeric"):
            self.assert_failure(self.run_nvc(text.replace("sort=numeric", option)))

    def test_numeric_other_providers(self):
        for source, route in (
            ("gitlab-tags", "/api/v4/projects/owner%2Fgood/repository/tags?order_by=updated&sort=desc&per_page=100&page="),
            ("forgejo-tags", "/api/v1/repos/owner/good/tags?limit=100&page="),
            ("gitea-tags", "/api/v1/repos/owner/good/tags?limit=100&page="),
        ):
            text = f"[good]\nsource={source}\nhost=https://example.org\nrepo=owner/good\nsort=numeric\n"
            self.fixture.routes[route + "1"] = (200, json.dumps([{"name": "16.2"}] * 100).encode(), {})
            self.fixture.routes[route + "2"] = (200, b'[{"name":"17.0"}]', {})
            result = self.run_nvc(text)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, b"good\t17.0\n")
            for body in (b"[]", b'[{"name":42}]', b"malformed", b'[{}]'):
                self.fixture.routes[route + "1"] = (200, body, {})
                result = self.run_nvc(text)
                self.assert_failure(result, "good")
                self.assertEqual(result.stdout, b"")

    def test_json_document_validation(self):
        body = release("v1")
        self.fixture.add("good", body)
        self.assert_result(self.run_nvc(config("good")), b"good\tv1\n")
        for value in (b'"abc\\\\uD800"', b'"\\uD83D\\uDE00"', b'-1.2e+3',
                      b'{"key":null,"nested":{"key":null}}', b'[{},[],true,false,null,0]'):
            with self.subTest(valid=value):
                self.fixture.add("good", body[:-1] + b',"extra":' + value + b"}")
                self.assert_result(self.run_nvc(config("good")), b"good\tv1\n")
        malformed = [body + b"\x00", body + b"{}", body[:-1] + b',"tag_name":"v2"}',
                     body[:-1] + b',"tag_\\u006eame":"v2"}', body[:-1] + b',"x\\u0000":null}',
                     body[:-1] + b',"extra":' + b"[" * 64 + b"0" + b"]" * 64 + b"}"]
        malformed.extend(body[:-1] + b',"extra":' + value + b"}" for value in
                         (b"NaN", b"Infinity", b"-01", b"1.", b"1.e2", b'"\\uD800"',
                          b'"\\uDC00"', b'"\\uD800\\u0061"', b'"literal\nnewline"',
                          b'{"key":null,"key":null}', b"[1,]", b"{\"x\":0,}",
                          b"/*comment*/1", b"01", b"+1", b"1e+", b"1e"))
        for data in malformed:
            with self.subTest(data=data):
                self.fixture.add("good", data)
                result = self.run_nvc(config("good"))
                self.assert_failure(result, "good", "invalid source response")
                self.assertEqual(result.stdout, b"")

    def test_invalid_release_responses(self):
        valid = dict(tag_name="v1", draft=False, prerelease=False)
        bodies = [b"", b"{", b"null", b"[]", b'"v1"', b"42", b"true"]
        for field in valid:
            value = valid.copy()
            del value[field]
            bodies.append(json.dumps(value).encode())
        for tag in (None, 12, True, [], {}, ""):
            bodies.append(json.dumps(dict(valid, tag_name=tag)).encode())
        for field in ("draft", "prerelease"):
            for value in (True, None, 0, 1, "false", [], {}):
                bodies.append(json.dumps(dict(valid, **{field: value})).encode())
        for body in bodies:
            with self.subTest(body=body):
                self.fixture.add("bad", body)
                result = self.run_nvc(config("bad"))
                self.assert_failure(result, "bad")
                self.assertEqual(result.stdout, b"")

    def test_unsafe_tags(self):
        tags = ["v1" + chr(value) + "x" for value in (*range(32), 127)]
        bodies = [release(tag) for tag in tags]
        bodies += [b'{"tag_name":"v\xff","draft":false,"prerelease":false}',
                   b'{"tag_name":"v\xc0\xaf","draft":false,"prerelease":false}',
                   b'{"tag_name":"v\xed\xa0\x80","draft":false,"prerelease":false}']
        for body in bodies:
            with self.subTest(body=body):
                self.fixture.add("unsafe", body)
                result = self.run_nvc(config("unsafe"))
                self.assert_failure(result, "unsafe")
                self.assertEqual(result.stdout, b"")

    def test_sources_filters_and_prefix(self):
        cases = [
            ("github-tags", "", "/repos/owner/good/tags?per_page=100&page=1", [{"name": "skip"}, {"name": "vv2"}]),
            ("gitlab", "host=https://gitlab.example:8443\n", "/api/v4/projects/owner%2Fgood/releases?order_by=released_at&sort=desc&per_page=100&page=1", [{"tag_name": "vv0", "upcoming_release": True}, {"tag_name": "vv2"}]),
            ("forgejo", "host=https://forge.example:8443\n", "/api/v1/repos/owner/good/releases?draft=false&pre-release=false&limit=100&page=1", [dict(tag_name="vv0", draft=True, prerelease=False), dict(tag_name="vv2", draft=False, prerelease=False)]),
            ("gitea", "host=https://forge.example\n", "/api/v1/repos/owner/good/releases?draft=false&pre-release=false&limit=100&page=1", [dict(tag_name="vv2", draft=False, prerelease=False)]),
        ]
        for source, host, route, body in cases:
            with self.subTest(source=source):
                self.fixture.requests.clear()
                self.fixture.routes[route] = (200, json.dumps(body).encode(), {})
                text = f"[good]\nsource={source}\nrepo=owner/good\n{host}include_regex=^vv\nexclude_regex=0$\nprefix=v\n"
                result = self.run_nvc(text, env={"GITHUB_TOKEN": "github-only"})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, b"good\tv2\n")
                if source != "github-tags":
                    self.assertNotIn("Authorization", self.fixture.requests[0][1])

    def test_explicit_tags_pagination_and_errors(self):
        cases = [
            ("gitlab-tags", "/api/v4/projects/owner%2Fgood/repository/tags?order_by=updated&sort=desc&per_page=100&page="),
            ("forgejo-tags", "/api/v1/repos/owner/good/tags?limit=100&page="),
            ("gitea-tags", "/api/v1/repos/owner/good/tags?limit=100&page="),
        ]
        for source, route in cases:
            text = f"[good]\nsource={source}\nrepo=owner/good\nhost=https://example.org\ninclude_regex=^vv\nprefix=v\n"
            with self.subTest(source=source):
                self.fixture.routes[route + "1"] = (200, b'[{"name":"skip"}]', {"Link": '<https://evil.example/>; rel="next"'})
                self.fixture.routes[route + "2"] = (200, b'[{"name":"vv2"},{"name":"vv99"}]', {})
                self.fixture.requests.clear()
                result = self.run_nvc(text)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, b"good\tv2\n")
                self.assertEqual([r[0] for r in self.fixture.requests], [route + "1", route + "2"])
                for body in (b'{}', b'[]', b'[{}]', b'[{"name":null}]', b'[{"name":""}]', b'[{"name":"x\\n"}]', json.dumps([{"name": "skip"}] * 101).encode()):
                    self.fixture.routes[route + "1"] = (200, body, {})
                    result = self.run_nvc(text)
                    self.assert_failure(result, "good")
                    self.assertEqual(result.stdout, b"")

    def test_branch_commits_and_authentication(self):
        cases = [
            ("github", "", "/repos/owner/good/branches/feature%2Fx%3Fq%23z", "sha", "Authorization", "Bearer explicit"),
            ("gitlab", "host=https://example.org\n", "/api/v4/projects/owner%2Fgood/repository/branches/feature%2Fx%3Fq%23z", "id", "PRIVATE-TOKEN", "explicit"),
            ("forgejo", "host=https://example.org\n", "/api/v1/repos/owner/good/branches/feature%2Fx%3Fq%23z", "id", "Authorization", "Bearer explicit"),
            ("gitea", "host=https://example.org\n", "/api/v1/repos/owner/good/branches/feature%2Fx%3Fq%23z", "id", "Authorization", "Bearer explicit"),
        ]
        for provider, host, route, field, header, value in cases:
            text = f"[good]\nsource={provider}-commit\nrepo=owner/good\n{host}branch=feature/x?q#z\ntoken_env=NVC_FIXTURE_TOKEN\n"
            with self.subTest(provider=provider):
                for length in (40, 64):
                    commit = "aB12" * (length // 4)
                    self.fixture.routes[route] = (200, json.dumps({"commit": {field: commit}}).encode(), {"Link": '<https://evil.example/>; rel="next"'})
                    self.fixture.requests.clear()
                    result = self.run_nvc(text, env={"NVC_FIXTURE_TOKEN": "explicit", "GITHUB_TOKEN": "github-only"})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(result.stdout, f"good\t{commit}\n".encode())
                    self.assertEqual(len(self.fixture.requests), 1)
                    self.assertEqual(self.fixture.requests[0][1][header], value)
                    self.assertNotIn(b"explicit", result.stdout + result.stderr)
                    self.assert_failure(self.run_nvc(text + "exclude_regex=^a\n"), "good", "no matching")
                for body in (b'[]', b'{}', b'{"commit":null}', b'{"commit":[]}', b'{"commit":{}}', json.dumps({"commit": {field: 12}}).encode(), *[json.dumps({"commit": {field: v}}).encode() for v in ("", "a" * 39, "a" * 41, "a" * 63, "a" * 65, "g" * 40, "a" * 39 + "\n", "a" * 39 + "\0")]):
                    self.fixture.routes[route] = (200, body, {})
                    result = self.run_nvc(text)
                    self.assert_failure(result, "good")
                    self.assertEqual(result.stdout, b"")
                self.fixture.routes[route] = (404, b'{}', {})
                self.fixture.requests.clear()
                self.assert_failure(self.run_nvc(text), "good", "404")
                self.assertEqual(len(self.fixture.requests), 1)
                for bad in (text.replace("branch=feature/x?q#z\n", ""), text + "branch=other\n", text + "prefix=a\n", text.replace("branch=feature/x?q#z", "branch="), text.replace("-commit", "-tags"), text.replace("feature/x?q#z", "."), text.replace("feature/x?q#z", "..")):
                    self.fixture.requests.clear()
                    self.assert_failure(self.run_nvc(bad))
                    self.assert_no_network()

    def test_pagination_and_regex(self):
        self.fixture.routes["/repos/owner/good/tags?per_page=100&page=1"] = (200, json.dumps([{"name": "skip"}] * 100).encode(), {})
        self.fixture.routes["/repos/owner/good/tags?per_page=100&page=2"] = (200, b'[{"name":"v2"}]', {})
        result = self.run_nvc("[good]\nsource=github-tags\nrepo=owner/good\ninclude_regex=^v\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"good\tv2\n")
        self.fixture.routes["/versions"] = (200, b"release=v2 release=v3", {})
        text = "[good]\nsource=regex\nurl=https://example.org/versions\npattern=release=(v[0-9]+)\nprefix=v\n"
        result = self.run_nvc(text)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"good\t2\n")
        for body in (b"release=v2\x00hidden", b"nothing"):
            self.fixture.routes["/versions"] = (200, body, {})
            self.assert_failure(self.run_nvc(text))

    def test_regex_urls_and_first_capture(self):
        text = "[good]\nsource=regex\nurl=https://example.org?format=versions\npattern=release=(v[0-9]+)\n"
        route = "/?format=versions"
        self.fixture.routes[route] = (200, b"release=v1 release=v2", {})
        self.assert_result(self.run_nvc(text), b"good\tv1\n")
        self.assertEqual([r[0] for r in self.fixture.requests], [route])
        for suffix in ("include_regex=^v2$\n", "exclude_regex=^v1$\n"):
            result = self.run_nvc(text + suffix)
            self.assert_failure(result, "good", "no matching candidate")
            self.assertEqual(result.stdout, b"")
        self.fixture.routes[route] = (200, b"release=", {})
        result = self.run_nvc(text.replace("(v[0-9]+)", "(v[0-9]+)?"))
        self.assert_failure(result, "good", "invalid source response")
        self.assertEqual(result.stdout, b"")
        for url in ("https://example.org#", "https://example.org/#fragment",
                    "https:///example.org", "https://user:secret@example.org/versions"):
            with self.subTest(url=url):
                self.fixture.requests.clear()
                result = self.run_nvc(text.replace("https://example.org?format=versions", url))
                self.assert_failure(result, "good", "invalid source configuration")
                self.assert_no_network()
                self.assertNotIn(b"secret", result.stderr)

    def test_nested_gitlab_repository(self):
        route = "/api/v4/projects/group%2Fsubgroup%2Fgood/releases?order_by=released_at&sort=desc&per_page=100&page=1"
        self.fixture.routes[route] = (200, b'[{"tag_name":"v2"}]', {})
        text = "[good]\nsource=gitlab\nhost=https://example.org\nrepo=group/subgroup/good\n"
        self.assert_result(self.run_nvc(text), b"good\tv2\n")
        self.assertEqual([r[0] for r in self.fixture.requests], [route])

    def test_total_count_pagination(self):
        cases = (
            ("gitea-tags", "/api/v1/repos/owner/good/tags?limit=100&page=", "X-Total-Count"),
            ("forgejo-tags", "/api/v1/repos/owner/good/tags?limit=100&page=", "X-Total-Count"),
            ("gitlab-tags", "/api/v4/projects/owner%2Fgood/repository/tags?order_by=updated&sort=desc&per_page=100&page=", "X-Total"),
        )
        first = json.dumps([{"name": "16.2"}] * 50).encode()
        for source, route, header in cases:
            with self.subTest(source=source):
                self.fixture.requests.clear()
                self.fixture.routes[route + "1"] = (200, first, {header: "51"})
                self.fixture.routes[route + "2"] = (200, b'[{"name":"17.0"}]', {})
                text = f"[good]\nsource={source}\nrepo=owner/good\nhost=https://example.org\nsort=numeric\n"
                self.assert_result(self.run_nvc(text), b"good\t17.0\n")
                self.assertEqual([r[0] for r in self.fixture.requests], [route + "1", route + "2"])
                self.fixture.requests.clear()
                self.fixture.routes[route + "1"] = (200, first, {header: "51"})
                self.assert_result(self.run_nvc(text.replace("sort=numeric\n", "include_regex=^17\n")),
                                   b"good\t17.0\n")
                self.assertEqual([r[0] for r in self.fixture.requests], [route + "1", route + "2"])

    def test_pagination_completion(self):
        route = "/api/v1/repos/owner/good/tags?limit=100&page="
        text = "[good]\nsource=gitea-tags\nrepo=owner/good\nhost=https://example.org\nsort=numeric\n"
        paths = [route + str(page) for page in range(1, 4)]
        self.fixture.routes[paths[0]] = (200, b'[{"name":"1"}]', {"X-Total-Count": "3"})
        self.fixture.routes[paths[1]] = (200, b'[{"name":"2"}]', {})
        self.fixture.routes[paths[2]] = (200, b'[{"name":"3"}]', {})
        self.assert_result(self.run_nvc(text), b"good\t3\n")
        self.assertEqual([r[0] for r in self.fixture.requests], paths)
        self.fixture.requests.clear()
        self.fixture.routes[paths[2]] = (200, b"[]", {})
        result = self.run_nvc(text)
        self.assert_failure(result, "good", "empty page")
        self.assertEqual(result.stdout, b"")
        self.assertEqual([r[0] for r in self.fixture.requests], paths)

    def test_pagination_replaces_totals(self):
        route = "/api/v1/repos/owner/good/tags?limit=100&page="
        text = "[good]\nsource=gitea-tags\nrepo=owner/good\nhost=https://example.org\nsort=numeric\n"
        for totals, expected in (((100, 2), "2"), ((2, 3), "3")):
            with self.subTest(totals=totals):
                self.fixture.requests.clear()
                for page, total in enumerate(totals, 1):
                    self.fixture.routes[route + str(page)] = (
                        200, json.dumps([{"name": str(page)}]).encode(), {"X-Total-Count": str(total)},
                    )
                self.fixture.routes[route + "3"] = (200, b'[{"name":"3"}]', {})
                self.assert_result(self.run_nvc(text), f"good\t{expected}\n".encode())
                self.assertEqual([r[0] for r in self.fixture.requests],
                                 [route + str(page) for page in range(1, int(expected) + 1)])

    def test_pagination_at_page_cap(self):
        route = "/api/v1/repos/owner/good/tags?limit=100&page="
        text = "[good]\nsource=gitea-tags\nrepo=owner/good\nhost=https://example.org\nsort=numeric\n"
        paths = [route + str(page) for page in range(1, 101)]
        full = json.dumps([{"name": "1"}] * 100).encode()
        for path in paths[:-1]:
            self.fixture.routes[path] = (200, full, {})
        short = b'[{"name":"2"}]'
        for body, headers, complete in (
            (short, {"X-Total-Count": "9901"}, True),
            (full, {"X-Total-Count": "10000"}, False),
            (short, {"X-Total-Count": "9901", "X-Next-Page": "101"}, False),
        ):
            with self.subTest(headers=headers):
                self.fixture.requests.clear()
                self.fixture.routes[paths[-1]] = (200, body, headers)
                result = self.run_nvc(text)
                if complete:
                    self.assert_result(result, b"good\t2\n")
                else:
                    self.assert_failure(result, "good", "100 pages")
                    self.assertEqual(result.stdout, b"")
                self.assertEqual([r[0] for r in self.fixture.requests], paths)

    def test_link_relation_parameters(self):
        route = "/repos/owner/good/tags?per_page=100&page="
        text = "[good]\nsource=github-tags\nrepo=owner/good\nsort=numeric\n"
        self.fixture.routes[route + "2"] = (200, b'[{"name":"2"}]', {})
        for link, next_page in (
            ('<https://example.org/?rel=next>; rel=prev', False),
            ('</>; rel=next-page', False),
            ('</>; rel=next; anchor="/other"', False),
            ('</>; rel=prev; rel=next', False),
            ('</>; rel="next', False),
            ('</previous>; rel=prev, </more>; title="a, b"; rel="alternate NEXT"', True),
        ):
            with self.subTest(link=link):
                self.fixture.requests.clear()
                self.fixture.routes[route + "1"] = (200, b'[{"name":"1"}]', {"Link": link})
                self.assert_result(self.run_nvc(text), b"good\t2\n" if next_page else b"good\t1\n")
                paths = [route + "1", route + "2"] if next_page else [route + "1"]
                self.assertEqual([r[0] for r in self.fixture.requests], paths)

    def test_informational_pagination_headers_are_ignored(self):
        route = "/repos/owner/good/tags?per_page=100&page=1"
        self.fixture.informational[route] = {
            "Link": '</more>; rel="next"', "X-Next-Page": "2", "X-Total-Count": "2",
        }
        self.fixture.routes[route] = (200, b'[{"name":"1"}]', {})
        text = "[good]\nsource=github-tags\nrepo=owner/good\nsort=numeric\n"
        self.assert_result(self.run_nvc(text), b"good\t1\n")
        self.assertEqual([r[0] for r in self.fixture.requests], [route])

    def test_trailer_pagination_headers_are_ignored(self):
        route = "/repos/owner/good/tags?per_page=100&page="
        self.fixture.routes[route + "1"] = (200, b'[{"name":"1"}]', {})
        self.fixture.trailers[route + "1"] = {
            "Link": '</more>; rel="next"', "X-Next-Page": "2", "X-Total-Count": "2",
        }
        text = "[good]\nsource=github-tags\nrepo=owner/good\nsort=numeric\n"
        self.assert_result(self.run_nvc(text), b"good\t1\n")
        self.assertEqual([r[0] for r in self.fixture.requests], [route + "1"])
        self.fixture.requests.clear()
        self.fixture.routes[route + "1"] = (200, b'[{"name":"1"}]', {"X-Total-Count": "2"})
        self.fixture.trailers[route + "1"] = {"X-Total-Count": "1"}
        self.fixture.routes[route + "2"] = (200, b'[{"name":"2"}]', {})
        self.assert_result(self.run_nvc(text), b"good\t2\n")
        self.assertEqual([r[0] for r in self.fixture.requests], [route + "1", route + "2"])

    def test_short_page_markers_and_page_bound(self):
        cases = [
            ("github-tags", "", "/repos/owner/good/tags?per_page=100&page=", {"name": "skip"}, {"name": "v2"}, {"Link": '<https://evil.example/page>; rel="next"'}),
            ("gitlab", "host=https://example.org\n", "/api/v4/projects/owner%2Fgood/releases?order_by=released_at&sort=desc&per_page=100&page=", {"tag_name": "skip"}, {"tag_name": "v2"}, {"X-Next-Page": "2"}),
            ("forgejo", "host=https://example.org\n", "/api/v1/repos/owner/good/releases?draft=false&pre-release=false&limit=100&page=", dict(tag_name="skip", draft=False, prerelease=False), dict(tag_name="v2", draft=False, prerelease=False), {"Link": '<https://evil.example/page>; rel="next"'}),
        ]
        for source, host, route, first, last, headers in cases:
            with self.subTest(source=source):
                self.fixture.requests.clear()
                self.fixture.routes[route + "1"] = (200, json.dumps([first]).encode(), headers)
                self.fixture.routes[route + "2"] = (200, json.dumps([last]).encode(), {})
                result = self.run_nvc(f"[good]\nsource={source}\nrepo=owner/good\n{host}include_regex=^v\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, b"good\tv2\n")
                self.assertEqual([r[0] for r in self.fixture.requests], [route + "1", route + "2"])
        route = "/repos/owner/good/tags?per_page=100&page="
        for page in range(1, 101):
            self.fixture.routes[route + str(page)] = (200, b'[{"name":"skip"}]', {"Link": '<https://example.org/next>; rel="next"'})
        self.fixture.requests.clear()
        self.assert_failure(self.run_nvc("[good]\nsource=github-tags\nrepo=owner/good\ninclude_regex=^v\n"), pattern="100 pages")
        self.assertEqual(len(self.fixture.requests), 100)
