from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import threading

from support import LIMIT, NvcTestCase, config, release


class StateTests(NvcTestCase):
    def test_numeric_pagination_and_state(self):
        route = "/repos/owner/good/tags?per_page=100&page="
        text = "[good]\nsource=github-tags\nrepo=owner/good\nsort=numeric\n"
        self.fixture.routes[route + "1"] = (200, b'[{"name":"17.0"}]', {"Link": '<https://example.org>; rel="next"'})
        self.fixture.routes[route + "2"] = (200, b'[{"name":"16.2"}]', {})
        state = str(Path(self.directory.name) / "state.json")
        result = self.run_nvc(text, ("check", "-s", state))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"good\t17.0\n")
        saved = json.loads(Path(state).read_text())
        self.assertEqual(saved["entries"]["good"]["identity"][9:], [None, "numeric"])
        result = self.run_nvc(text.replace("sort=numeric\n", ""), ("compare", "-s", state))
        self.assert_failure(result, "good", "unchecked observation")
        self.assertEqual(result.stdout, b"good\tunchecked\t\t\n")
        self.assert_failure(self.run_nvc(None, ("accept", "-s", state)))
        self.assertEqual(json.loads(Path(state).read_text()), saved)
        self.assertEqual(self.run_nvc(text, ("accept", "-s", state)).returncode, 0)
        original = Path(state).read_bytes()
        for tail in ([None, "api"], ["branch", "numeric"], [None, None], [None, 1]):
            malformed = json.loads(original)
            malformed["entries"]["good"]["identity"][9:] = tail
            data = json.dumps(malformed).encode()
            Path(state).write_bytes(data)
            self.assert_failure(self.run_nvc(text, ("compare", "-s", state)))
            self.assertEqual(Path(state).read_bytes(), data)
        Path(state).write_bytes(original)
        self.fixture.routes[route + "2"] = (200, b'[{"name":"18.0"}]', {})
        self.assertEqual(self.run_nvc(text).stdout, b"good\t18.0\n")
        self.fixture.routes[route + "2"] = (500, b"failed", {})
        result = self.run_nvc(text, ("check", "-s", state))
        self.assert_failure(result, "good", "http 500")
        self.assertEqual(result.stdout, b"")
        self.assert_failure(self.run_nvc(None, ("accept", "-s", state)))
        for page in range(1, 101):
            self.fixture.routes[route + str(page)] = (200, b'[{"name":"17.0"}]', {"Link": '<https://example.org>; rel="next"'})
        result = self.run_nvc(text)
        self.assert_failure(result, "good", "100 pages")
        self.assertEqual(result.stdout, b"")
        self.fixture.routes[route + "100"] = (200, b"[]", {})
        self.assertEqual(self.run_nvc(text).stdout, b"good\t17.0\n")

    def test_branch_identity_and_legacy_state(self):
        self.fixture.add("legacy")
        route = "/repos/owner/good/branches/"
        for branch in ("main", "next"):
            self.fixture.routes[route + branch] = (200, json.dumps({"commit": {"sha": "a" * 40}}).encode(), {})
        text = config("legacy") + "[good]\nsource=github-commit\nrepo=owner/good\nbranch=main\n"
        result = self.run_nvc(text, self.state_args("check"))
        self.assertEqual(result.returncode, 0, result.stderr)
        state = Path(self.directory.name) / "state.json"
        saved = json.loads(state.read_text())
        self.assertEqual(len(saved["entries"]["legacy"]["identity"]), 9)
        self.assertEqual(saved["entries"]["good"]["identity"][9], "main")
        self.assertEqual(self.run_nvc(args=self.state_args("accept")).returncode, 0)
        before = state.read_bytes()
        changed = text.replace("branch=main", "branch=next")
        self.fixture.requests.clear()
        self.assert_failure(self.run_nvc(changed, self.state_args("accept")))
        self.assertEqual(state.read_bytes(), before)
        result = self.run_nvc(args=self.state_args("compare", "good"))
        self.assert_failure(result, "good", "unchecked observation")
        self.assertEqual(result.stdout, b"good\tunchecked\t\t\n")
        self.assert_no_network()
        self.assertEqual(self.run_nvc(args=self.state_args("check", "good")).returncode, 0)
        self.assertEqual(json.loads(state.read_text())["entries"]["legacy"], json.loads(before)["entries"]["legacy"])
        for tail in ([None], ["main", "extra"], [12]):
            invalid = json.loads(before)
            invalid["entries"]["good"]["identity"] = invalid["entries"]["good"]["identity"][:9] + tail
            state.write_text(json.dumps(invalid))
            previous = state.read_bytes()
            self.assert_failure(self.run_nvc(args=self.state_args("accept")))
            self.assertEqual(state.read_bytes(), previous)

    def test_config_and_state_same_file(self):
        self.path.write_text(config("good"))
        original = self.path.read_bytes()
        alias = self.path.with_name("alias.ini")
        os.link(self.path, alias)
        symlink = self.path.with_name("link.ini")
        symlink.symlink_to(self.path)
        for path in (self.path, alias, symlink):
            for command in ("check", "accept", "compare"):
                with self.subTest(path=path, command=command):
                    result = self.run_nvc(args=(command, "-s", str(path)))
                    self.assert_failure(result, pattern="different files")
                    self.assertEqual(self.path.read_bytes(), original)
        self.assert_no_network()

    def test_state_accept_atomic_selection_and_no_credentials(self):
        self.fixture.add("first")
        self.fixture.add("second", status=500)
        text = config("first", "second")
        self.assert_failure(self.run_nvc(text, self.state_args("check"), env={"GITHUB_TOKEN": "never-persist-token"}))
        state = Path(self.directory.name) / "state.json"
        previous = state.read_bytes()
        self.assertNotIn(b"never-persist-token", previous)
        self.assert_failure(self.run_nvc(args=self.state_args("accept")))
        self.assertEqual(state.read_bytes(), previous)
        self.assertEqual(self.run_nvc(args=self.state_args("accept", "first")).returncode, 0)
        self.assertEqual(json.loads(state.read_text())["entries"]["first"]["accepted"], "v1.2.3")

    def test_state_workflow_failures_and_identity(self):
        self.fixture.add("good", release("v1"))
        text = config("good")
        self.assert_result(self.run_nvc(text, self.state_args("check")), b"good\tv1\n")
        self.assert_result(self.run_nvc(args=self.state_args("compare")), b"good\tnew\t\tv1\n")
        self.assert_result(self.run_nvc(args=self.state_args("accept")), b"")
        self.assert_result(self.run_nvc(args=self.state_args("compare")), b"good\tunchanged\tv1\tv1\n")
        self.fixture.add("good", release("v2"))
        self.assert_result(self.run_nvc(args=self.state_args("check")), b"good\tv2\n")
        self.assert_result(self.run_nvc(args=self.state_args("compare")), b"good\tchanged\tv1\tv2\n")
        self.fixture.add("good", status=500)
        self.assert_failure(self.run_nvc(args=self.state_args("check")))
        result = self.run_nvc(args=self.state_args("compare"))
        self.assert_failure(result)
        self.assertEqual(result.stdout, b"good\tfailed\tv1\tv2\n")
        self.assert_failure(self.run_nvc(args=self.state_args("accept")))
        self.assert_failure(self.run_nvc(text + "prefix=v\n", self.state_args("accept")))
        result = self.run_nvc(args=self.state_args("compare"))
        self.assert_failure(result, "good", "unchecked observation")
        self.assertEqual(result.stdout, b"good\tunchecked\t\t\n")
        state = json.loads((Path(self.directory.name) / "state.json").read_text())
        self.assertEqual(state["entries"]["good"]["pending"], "v2")
        self.assertFalse(state["entries"]["good"]["eligible"])

    def test_state_malformed_and_interrupted(self):
        self.fixture.add("good")
        state = Path(self.directory.name) / "state.json"
        for body in ('{', '{}', '{"format":2,"entries":{}}', '{"format":1,"entries":[]}', '{"format":1,"format":1,"entries":{}}', '{"format":1,"entries":{"a\\u0000b":{}}}'):
            state.write_text(body)
            self.assert_failure(self.run_nvc(config("good"), self.state_args("check")))
            self.assertEqual(state.read_text(), body)
        state.unlink()
        self.assertEqual(self.run_nvc(args=self.state_args("check")).returncode, 0)
        previous = state.read_bytes()
        self.fixture.add("good", release("v2"))
        result = self.run_nvc(args=self.state_args("check"), env={"NVC_TEST_STATE_INTERRUPT": "1"})
        self.assertEqual(result.returncode, 99)
        self.assertEqual(state.read_bytes(), previous)
        self.assertEqual(self.run_nvc(args=self.state_args("check")).returncode, 0)

    def test_offline_commands_ignore_tokens_and_missing_state(self):
        self.path.write_text(config("good"))
        result = self.run_nvc(args=self.state_args("compare"), env={"GITHUB_TOKEN": "invalid token"})
        self.assert_failure(result)
        self.assertEqual(result.stdout, b"good\tunchecked\t\t\n")
        self.assert_no_network()
        self.fixture.add("good")
        self.assertEqual(self.run_nvc(args=self.state_args("check")).returncode, 0)
        result = self.run_nvc(args=self.state_args("accept"), env={"GITHUB_TOKEN": "invalid token"})
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_offline_commands_reject_concurrency(self):
        self.path.write_text(config("good"))
        for command in ("compare", "accept"):
            result = self.run_nvc(args=self.state_args(command) + ("-j", "2"))
            self.assert_failure(result, pattern="network check")
            self.assertEqual(result.stdout, b"")
        self.assert_no_network()
        self.assertFalse((Path(self.directory.name) / "state.json.lock").exists())

    def test_state_identity_source_forms(self):
        self.path.write_text(config("good"))
        state = Path(self.directory.name) / "state.json"
        base = ["github", "owner/good"] + [None] * 7
        identities = [base + [None], base + ["main"], base + [None, "numeric"],
                      ["github-commit"] + base[1:],
                      ["github-commit"] + base[1:] + [None],
                      ["unknown"] + base[1:], [None] + base[1:]]
        for identity in identities:
            with self.subTest(identity=identity):
                saved = {"format": 1, "entries": {"good": {
                    "identity": identity, "accepted": None, "pending": "v1", "eligible": True,
                }}}
                body = json.dumps(saved).encode()
                state.write_bytes(body)
                result = self.run_nvc(args=self.state_args("accept"))
                self.assert_failure(result, pattern="invalid state format")
                self.assertEqual(result.stdout, b"")
                self.assertEqual(state.read_bytes(), body)
        self.assert_no_network()

    def test_state_and_lock_file_types(self):
        self.path.write_text(config("good"))
        state = Path(self.directory.name) / "state.json"
        lock = Path(str(state) + ".lock")
        target = Path(self.directory.name) / "target"
        target.write_bytes(b"must remain unchanged")
        for path in (state, lock):
            for kind in ("fifo", "symlink", "directory"):
                with self.subTest(path=path.name, kind=kind):
                    if kind == "fifo":
                        os.mkfifo(path)
                    elif kind == "symlink":
                        path.symlink_to(target)
                    else:
                        path.mkdir()
                    try:
                        result = self.run_nvc(args=self.state_args("compare"))
                        self.assert_failure(result, str(path), "regular file|cannot open state")
                        self.assertEqual(result.stdout, b"")
                        self.assertEqual(target.read_bytes(), b"must remain unchanged")
                    finally:
                        if kind == "directory":
                            path.rmdir()
                        else:
                            path.unlink()
                        if path == state and lock.exists():
                            lock.unlink()
        self.assert_no_network()

    def test_state_write_failure_preserves_previous(self):
        self.fixture.add("good", release("v1"))
        self.assert_result(self.run_nvc(config("good"), self.state_args("check")), b"good\tv1\n")
        state = Path(self.directory.name) / "state.json"
        previous = json.loads(state.read_text())
        previous["entries"]["good"]["accepted"] = "x" * (LIMIT // 2)
        previous["entries"]["good"]["pending"] = "y" * (LIMIT // 2 - 1000)
        body = json.dumps(previous).encode()
        self.assertLessEqual(len(body), LIMIT)
        state.write_bytes(body)
        self.fixture.add("good", release("z" * (LIMIT // 2 + 1000)))
        result = self.run_nvc(args=self.state_args("check"))
        self.assert_failure(result, str(state), "cannot serialize state")
        self.assertEqual(result.stdout, b"good\t" + b"z" * (LIMIT // 2 + 1000) + b"\n")
        self.assertEqual(state.read_bytes(), body)
        self.assertEqual(list(state.parent.glob("state.json.tmp.*")), [])

    def test_truncated_state_corpus(self):
        self.path.write_text(config("good"))
        state = Path(self.directory.name) / "state.json"
        document = '{"format":1,"entries":{"good":{"identity":["github",null,null,null,null,null,null,null,null],"accepted":null,"pending":null,"eligible":false}}}'
        for length in range(len(document)):
            body = document[:length]
            state.write_text(body)
            result = self.run_nvc(args=self.state_args("accept"))
            self.assert_failure(result)
            self.assertEqual(state.read_text(), body)

    def test_state_concurrent_disjoint_merge_and_removed(self):
        names = ("first", "second")
        arrived = threading.Barrier(len(names), timeout=4)

        def response():
            try:
                arrived.wait()
            except threading.BrokenBarrierError:
                return 500, b"", {}
            return 200, release(), {}

        for name in names:
            self.fixture.routes[f"/repos/owner/{name}/releases/latest"] = response
        self.path.write_text(config(*names))
        state = Path(self.directory.name) / "state.json"
        with ThreadPoolExecutor(max_workers=len(names)) as pool:
            jobs = [pool.submit(self.run_nvc, args=self.state_args("check", name))
                    for name in names]
            for name, job in zip(names, jobs):
                self.assert_result(job.result(), f"{name}\tv1.2.3\n".encode())
        self.assertEqual(set(json.loads(state.read_text())["entries"]), set(names))
        self.assert_result(self.run_nvc(config("first"), self.state_args("accept")), b"")
        self.assertIn("second", json.loads(state.read_text())["entries"])
