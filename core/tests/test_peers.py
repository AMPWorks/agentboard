# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

"""Peer sync: identity, config, pairing, authorized_keys, export, gate, sync, merge.

Every test runs under AgentBoardTestCase's temp HOME and AGENTBOARD_HOME,
both with a space in the path, so `~/.ssh/authorized_keys` here is the fake
home's, never the real one.
"""

import base64
import io
import json
import os
import re
import stat
import subprocess
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agentboard import peers  # noqa: E402
from tests.helpers import AgentBoardTestCase as _BaseTestCase  # noqa: E402


class AgentBoardTestCase(_BaseTestCase):
    # Every peer test runs with a space in HOME and AGENTBOARD_HOME, as the
    # default data directory has one (the ssh known_hosts split went unseen
    # while the tests used paths without one).
    home_with_space = True

    def setUp(self):
        super().setUp()
        # The same result on every Mac: no test asks the real ssh or sshd
        # what it can do, reads /etc/ssh or scans port 22 unless it says so.
        peers._pq_capable_cache.clear()
        peers._pq_warned.clear()
        self.patch(peers, "pq_capable", lambda run=None: False)
        self.patch(peers, "inbound_capable", lambda run=None: False)
        self.patch(peers, "PQ_HOST_KEY_PATH", self.tmp_path / "no pq host key.pub")
        self.patch(peers, "_pq_host_key_served", lambda key, run=None, connect=None: "ok")

    def patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)


PEER_ID = "11111111-2222-4333-8444-555555555555"
OTHER_ID = "66666666-7777-4888-9999-aaaaaaaaaaaa"


def fake_key(seed: int) -> str:
    blob = b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes([seed]) * 32
    return "ssh-ed25519 " + base64.b64encode(blob).decode()


def make_code(**overrides) -> str:
    payload = {
        "v": 1, "id": PEER_ID, "name": "Mini", "user": "someone", "host": "mini.local",
        "key": fake_key(1), "host_key": fake_key(2),
    }
    payload.update(overrides)
    payload = {k: v for k, v in payload.items() if v is not None}
    raw = json.dumps(payload).encode()
    return peers.CODE_PREFIX + base64.urlsafe_b64encode(raw).decode().rstrip("=")


def fake_ssh_files():
    """Stand-ins for AgentBoard's key and pinned known_hosts, which ssh_argv
    requires (it refuses to run ssh without them)."""
    for path in (peers.key_path(), peers.known_hosts_path()):
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            path.write_text("stand-in\n")


def no_scutil(argv, **kwargs):
    if argv and argv[0].endswith("scutil"):
        return subprocess.CompletedProcess(argv, 1, "", "")
    return subprocess.run(argv, **kwargs)


class IdentityTests(AgentBoardTestCase):
    def test_machine_id_is_created_once_and_stable(self):
        self.assertIsNone(peers.read_machine())
        first = peers.ensure_machine(run=no_scutil)
        self.assertTrue(peers.valid_id(first["id"]))
        self.assertEqual(peers.ensure_machine(run=no_scutil), first)
        self.assertEqual(peers.read_machine(), first)
        renamed = peers.set_machine_name("Laptop", run=no_scutil)
        self.assertEqual(renamed["id"], first["id"])
        self.assertEqual(peers.read_machine()["name"], "Laptop")
        with self.assertRaises(peers.PeerError):
            peers.set_machine_name("bad\nname")

    def test_config_writer_keeps_unrelated_keys(self):
        path = self.agentboard_home / "config.json"
        path.write_text(json.dumps({"providers": [{"name": "x", "command": ["y"]}], "log_level": "debug"}))
        peers.set_share("titles")
        data = json.loads(path.read_text())
        self.assertEqual(data["providers"], [{"name": "x", "command": ["y"]}])
        self.assertEqual(data["log_level"], "debug")
        self.assertEqual(data["peer_share"], "titles")
        self.assertEqual(peers.share_level(data), "titles")

    def test_config_writer_refuses_malformed_json(self):
        path = self.agentboard_home / "config.json"
        path.write_text("{not json")
        with self.assertRaises(peers.MalformedConfigError):
            peers.set_share("state")
        self.assertEqual(path.read_text(), "{not json")
        path.write_text("[1, 2]")
        with self.assertRaises(peers.MalformedConfigError):
            peers.set_share("state")

    def test_key_files_are_0600(self):
        key = peers.ensure_keypair(run=no_scutil)
        self.assertTrue(peers.valid_key(key))
        for path in (peers.key_path(), peers.key_path().with_suffix(".pub")):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(peers.keys_dir().stat().st_mode), 0o700)
        self.assertEqual(peers.ensure_keypair(run=no_scutil), key)

    def test_defaults_for_bad_values(self):
        self.assertEqual(peers.share_level({"peer_share": "everything"}), "full")
        self.assertEqual(peers.stale_days({"peer_stale_days": -1}), 7)
        self.assertEqual(peers.stale_days({"peer_stale_days": True}), 7)
        self.assertEqual(peers.stale_days({"peer_stale_days": 2}), 2)


class PairingCodeTests(AgentBoardTestCase):
    def test_code_round_trips(self):
        host_key = self.tmp_path / "host.pub"
        host_key.write_text(fake_key(9) + " root@mac\n")
        built = peers.build_code(run=no_scutil, host_key_path=host_key)
        parsed = peers.parse_code(built["code"])
        self.assertEqual(parsed["id"], peers.read_machine()["id"])
        self.assertEqual(parsed["host_key"], fake_key(9))
        self.assertEqual(parsed["fingerprint"], built["fingerprint"])
        # Pasted with line breaks and spaces, it still parses.
        code = built["code"]
        self.assertEqual(peers.parse_code(code[:20] + "\n  " + code[20:])["id"], parsed["id"])

    def test_bad_codes_are_rejected(self):
        good = make_code()
        self.assertEqual(peers.parse_code(good)["id"], PEER_ID)
        bad = [
            good[:-10],                                   # truncated
            peers.CODE_PREFIX + "A" * 5000,                # oversized
            "hello",                                       # not a code
            make_code(v=2),                                # wrong version
            make_code(name=5),                             # wrong type
            make_code(host="-oProxyCommand=evil"),         # option-looking host
            make_code(user="a b"),
            make_code(key="ssh-rsa AAAA"),
            make_code(id="not-a-uuid"),
            make_code(extra="x"),
            make_code(host_key=None),                      # missing field
        ]
        for code in bad:
            with self.subTest(code=code[:40]):
                with self.assertRaises(peers.PeerError):
                    peers.parse_code(code)

    def test_fingerprint_is_short_and_stable(self):
        fp = peers.parse_code(make_code())["fingerprint"]
        self.assertRegex(fp, r"\A[0-9A-F]{4}(-[0-9A-F]{4}){5}\Z")
        self.assertNotEqual(fp, peers.parse_code(make_code(key=fake_key(3)))["fingerprint"])


class AuthorizedKeysTests(AgentBoardTestCase):
    def ak(self) -> Path:
        return self.fake_home / ".ssh" / "authorized_keys"

    def test_add_is_idempotent_and_creates_with_safe_modes(self):
        peers.authorize(PEER_ID, fake_key(1), True, bin_path="/opt/ab/bin/agentboard")
        first = self.ak().read_bytes()
        peers.authorize(PEER_ID, fake_key(1), True, bin_path="/opt/ab/bin/agentboard")
        self.assertEqual(self.ak().read_bytes(), first)
        self.assertEqual(first.count(b"\n"), 1)
        self.assertEqual(stat.S_IMODE(self.ak().stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.ak().parent.stat().st_mode), 0o700)
        line = first.decode()
        self.assertTrue(line.startswith('restrict,pty,command="/opt/ab/bin/agentboard peer-gate '
                                        + PEER_ID + '" ssh-ed25519 '))
        self.assertTrue(line.rstrip().endswith(" agentboard-peer:" + PEER_ID))

    def test_replace_keeps_other_lines_byte_identical(self):
        self.ak().parent.mkdir(mode=0o700)
        others = b"ssh-ed25519 AAAAother me@laptop\r\n# comment\nssh-rsa AAAAB3 x"
        self.ak().write_bytes(others)
        os.chmod(self.ak(), 0o640)
        peers.authorize(PEER_ID, fake_key(1), True, bin_path="/x/agentboard")
        peers.authorize(PEER_ID, fake_key(1), False, bin_path="/x/agentboard")
        data = self.ak().read_bytes()
        self.assertTrue(data.startswith(others + b"\n"))
        marked = [l for l in data.splitlines() if b"agentboard-peer:" in l]
        self.assertEqual(len(marked), 1)
        self.assertTrue(marked[0].startswith(b'restrict,command='))
        self.assertNotIn(b"pty", marked[0])
        self.assertEqual(stat.S_IMODE(self.ak().stat().st_mode), 0o640)

    def test_remove_deletes_only_the_marked_line(self):
        self.ak().parent.mkdir(mode=0o700)
        self.ak().write_bytes(b"keep-1\n")
        peers.authorize(PEER_ID, fake_key(1), True, bin_path="/x/agentboard")
        peers.authorize(OTHER_ID, fake_key(2), True, bin_path="/x/agentboard")
        with open(self.ak(), "ab") as fh:
            fh.write(b"keep-2 agentboard-peer:not-an-id\n")
        self.assertEqual(peers.authorized_ids(), {PEER_ID, OTHER_ID})
        self.assertEqual(peers.deauthorize(PEER_ID), 1)
        self.assertEqual(peers.authorized_ids(), {OTHER_ID})
        self.assertEqual(peers.deauthorize(None, dry_run=True), 1)
        self.assertEqual(peers.authorized_ids(), {OTHER_ID})
        self.assertEqual(peers.deauthorize(None), 1)
        self.assertEqual(self.ak().read_bytes(), b"keep-1\nkeep-2 agentboard-peer:not-an-id\n")

    def test_path_with_a_quote_is_refused(self):
        with self.assertRaises(peers.PeerError):
            peers.authorized_line(PEER_ID, fake_key(1), True, bin_path='/a"b/agentboard')

    def test_add_peer_pins_host_key_and_writes_config(self):
        peer = peers.add_peer(make_code(), bin_path="/x/agentboard")
        self.assertEqual(peer["name"], "Mini")
        config = peers.load_config()
        self.assertEqual([p["id"] for p in peers.configured_peers(config)], [PEER_ID])
        known = peers.known_hosts_path().read_text()
        self.assertEqual(known, f"agentboard-{PEER_ID} {fake_key(2)}\n")
        self.assertEqual(peers.authorized_ids(), {PEER_ID})
        # Adding again replaces, never duplicates.
        peers.add_peer(make_code(name="Mini 2"), bin_path="/x/agentboard")
        self.assertEqual(len(peers.load_config()["peers"]), 1)
        self.assertEqual(peers.load_config()["peers"][0]["name"], "Mini 2")
        peers.remove_peer(PEER_ID)
        self.assertEqual(peers.load_config()["peers"], [])
        self.assertEqual(peers.known_hosts_path().read_text(), "")
        self.assertEqual(peers.authorized_ids(), set())

    def test_own_code_is_refused(self):
        machine = peers.ensure_machine(run=no_scutil)
        with self.assertRaises(peers.PeerError):
            peers.add_peer(make_code(id=machine["id"]), bin_path="/x/agentboard")

    def test_remote_login_probe(self):
        def refused(*a, **k):
            raise ConnectionRefusedError()

        def timeout(*a, **k):
            raise TimeoutError()

        self.assertEqual(peers.remote_login_status(refused), "off")
        self.assertEqual(peers.remote_login_status(timeout), "unknown")
        self.assertEqual(peers.remote_login_status(lambda *a, **k: mock.Mock()), "on")


def insert_session(conn, tool="claude", session_id="s1", **overrides):
    row = {
        "tool": tool, "session_id": session_id, "cwd": "/tmp/proj", "branch": "main",
        "title": None, "first_prompt": "secret prompt", "last_prompt": "secret last",
        "last_assistant": "secret reply", "started_at": "2026-06-15T10:00:00.000000Z",
        "updated_at": "2026-06-15T10:00:00.000000Z", "last_event": "Stop",
        "last_event_at": "2026-06-15T10:00:00.000000Z", "waiting_reason": None,
        "pid": None, "iterm_session_id": None, "term_program": None, "tty": None,
        "transcript_path": None, "origin": "hook", "interactive": 1, "ended_at": None,
    }
    row.update(overrides)
    cols = ",".join(row.keys())
    conn.execute(f"INSERT INTO sessions({cols}) VALUES ({','.join('?' for _ in row)})",
                 list(row.values()))


NOW = datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)


class ExportTests(AgentBoardTestCase):
    def setUp(self):
        super().setUp()
        peers.ensure_machine(run=no_scutil)
        insert_session(self.conn, session_id="s1")
        from agentboard import notes
        notes.record_note(self.conn, "claude", "s1", "update", "secret note", "cli",
                          "2026-06-15T10:00:00.000000Z")

    def export(self, level, allow_open=True):
        return peers.build_export(self.conn, level, allow_open=allow_open, now=NOW)

    def test_full_has_text(self):
        data = self.export("full")
        self.assertEqual(data["v"], peers.PROTOCOL_VERSION)
        self.assertEqual(data["machine"]["id"], peers.read_machine()["id"])
        [entry] = data["sessions"]
        self.assertEqual(entry["first_prompt"], "secret prompt")
        self.assertEqual(entry["cwd"], "/tmp/proj")
        self.assertEqual([n["text"] for n in entry["notes"]], ["secret note"])
        self.assertEqual(entry["remote_open"], "resume")
        self.assertNotIn("resume_command", entry)
        self.assertNotIn("usage", data)

    def test_lower_levels_drop_text(self):
        for level in ("titles", "state"):
            with self.subTest(level=level):
                data = self.export(level)
                text = json.dumps(data)
                for secret in ("secret prompt", "secret last", "secret reply", "secret note",
                               "/tmp/proj"):
                    self.assertNotIn(secret, text)
                [entry] = data["sessions"]
                self.assertNotIn("notes", entry)
                self.assertNotIn("cwd", entry)
        titles = self.export("titles")["sessions"][0]
        self.assertEqual((titles["notes_count"], titles["branch"]), (1, "main"))
        state = self.export("state")["sessions"][0]
        self.assertEqual(state["title"], "proj")
        self.assertNotIn("branch", state)
        self.assertEqual(set(state) - set(peers._STATE_FIELDS), {"title", "triage", "remote_open"})

    def test_each_level_has_exactly_its_fields(self):
        extras = {"full": {"triage", "remote_open", "links", "notes", "denials"},
                  "titles": {"triage", "remote_open", "links"},
                  "state": {"triage", "remote_open", "title"}}
        fields = {"full": peers._FULL_FIELDS, "titles": peers._TITLE_FIELDS,
                  "state": peers._STATE_FIELDS}
        for level in peers.SHARE_LEVELS:
            entry = self.export(level)["sessions"][0]
            self.assertEqual(set(entry), set(fields[level]) | extras[level])

    def test_opening_not_allowed_gives_no_remote_open(self):
        self.assertIsNone(self.export("full", allow_open=False)["sessions"][0]["remote_open"])

    def test_remote_open_kinds(self):
        self.assertEqual(peers.remote_open_for({"alive": True, "tmux": True}, True), "tmux")
        self.assertEqual(peers.remote_open_for({"alive": True, "tmux": False}, True), "screen")
        self.assertEqual(peers.remote_open_for({"alive": False, "resume_command": "x"}, True), "resume")
        self.assertIsNone(peers.remote_open_for({"alive": False}, True))

    def test_export_never_contains_a_peer_session(self):
        snapshot = {"sessions": [
            {"tool": "claude", "session_id": "mine", "state": "running", "machine": None},
            {"tool": "claude", "session_id": "theirs", "state": "running",
             "machine": {"id": PEER_ID, "name": "Mini"}},
        ]}
        data = peers.build_export(self.conn, "full", snapshot=snapshot, now=NOW)
        self.assertEqual([s["session_id"] for s in data["sessions"]], ["mine"])
        # And the export validates on the receiving side.
        self.assertEqual(len(peers.validate_line(json.dumps(self.export("full")))["sessions"]), 1)

    def test_export_keeps_live_and_newest_within_the_cap(self):
        def entry(sid, updated, **kw):
            return {"tool": "claude", "session_id": sid, "state": "done", "alive": False,
                    "updated_at": updated, "machine": None, **kw}
        snapshot = {"sessions": [
            entry("old", "2026-06-01T00:00:00.000000Z"),
            entry("live", "2026-05-01T00:00:00.000000Z", alive=True, state="running"),
            entry("new", "2026-06-10T00:00:00.000000Z"),
            entry("waits", "2026-05-02T00:00:00.000000Z", state="needs_you"),
        ]}
        with mock.patch.object(peers, "MAX_SESSIONS", 3):
            data = peers.build_export(self.conn, "full", snapshot=snapshot, now=NOW)
            self.assertEqual([s["session_id"] for s in data["sessions"]], ["live", "new", "waits"])
            # A line over MAX_LINE_BYTES drops the lowest ranked until it fits.
            line = peers.encode_export(data)
            limit = len(line.encode()) - 1
            with mock.patch.object(peers, "MAX_LINE_BYTES", limit):
                trimmed = peers.encode_export(data)
                self.assertLessEqual(len(trimmed.encode()), limit)
                kept = [s["session_id"] for s in peers.validate_line(trimmed)["sessions"]]
                self.assertEqual(kept, ["live", "waits"])


class GateTests(AgentBoardTestCase):
    def setUp(self):
        super().setUp()
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        insert_session(self.conn, session_id="s1")
        from agentboard import peer_gate
        self.gate = peer_gate
        for target in ("subprocess.run", "subprocess.Popen", "os.execv"):
            patcher = mock.patch(target, side_effect=AssertionError(f"unexpected {target}"))
            patcher.start()
            self.addCleanup(patcher.stop)

    def refused(self, command, peer_id=PEER_ID):
        with mock.patch("sys.stderr"):
            rc = self.gate.run(peer_id, command=command, launch=self.fail_exec)
        self.assertNotEqual(rc, 0, command)

    def fail_exec(self, *args):
        raise AssertionError("exec'd")

    def test_bad_commands_are_refused_without_a_subprocess(self):
        for command in (
            None, "", "shell", "serve now", "mark claude s1", "mark claude s1 done 3",
            "mark claude s1 nuke", "attach claude s1 extra", "attach claude s1; rm -rf ~",
            "attach claude $(id)", "attach claude `id`", "attach claude s1|cat",
            "attach  claude s1", "attach bash s1", "attach claude ../../etc",
            "resume claude unknown-session", "mark claude unknown-session done",
            "x" * 300,
        ):
            with self.subTest(command=command):
                self.refused(command)

    def test_unpaired_peer_is_refused(self):
        self.refused("serve", peer_id=OTHER_ID)
        self.refused("serve", peer_id="not-an-id")

    def test_attach_without_permission_is_refused(self):
        peers.set_peer(PEER_ID, allow_open=False, bin_path="/x/agentboard")
        for verb in ("attach", "resume", "focus"):
            with self.subTest(verb=verb):
                self.refused(f"{verb} claude s1")

    def test_resume_of_a_live_session_is_refused(self):
        live = {"alive": True, "tmux": False}
        with mock.patch("sys.stderr"):
            rc = self.gate.run(PEER_ID, command="resume claude s1", launch=self.fail_exec,
                               entry_for=lambda t, s: live)
        self.assertEqual(rc, self.gate.EXIT_REFUSED)

    def test_resume_execs_the_login_shell(self):
        calls = []
        rc = self.gate.run(PEER_ID, command="resume claude s1",
                           launch=lambda peer_id, argv: calls.append(argv),
                           entry_for=lambda t, s: {"alive": False, "resume_command": "x"})
        self.assertEqual(rc, 0)
        [argv] = calls
        # Interactive too, so a PATH set only in ~/.zshrc finds claude.
        self.assertEqual(argv[1:4], ["-l", "-i", "-c"])
        self.assertEqual(argv[4], "cd /tmp/proj && claude --resume s1")

    def test_mark_done_changes_triage(self):
        self.assertEqual(self.gate.run(PEER_ID, command="mark claude s1 done"), 0)
        row = self.conn.execute("SELECT status FROM triage WHERE session_id='s1'").fetchone()
        self.assertEqual(row["status"], "done")
        self.assertEqual(self.gate.run(PEER_ID, command="mark claude s1 snooze 2.5"), 0)
        row = self.conn.execute("SELECT status FROM triage WHERE session_id='s1'").fetchone()
        self.assertEqual(row["status"], "snoozed")

    def test_parse_command(self):
        self.assertEqual(self.gate.parse_command("serve"), ("serve", {}))
        verb, parsed = self.gate.parse_command("mark codex abc-1 snooze 24")
        self.assertEqual((verb, parsed["hours"]), ("mark", 24.0))

    def test_serve_emits_on_change_and_on_heartbeat(self):
        import io
        out = io.StringIO()
        clock = {"t": 0.0}
        steps = []

        def wait():
            steps.append(len(out.getvalue().splitlines()))
            n = len(steps)
            if n == 1:
                # A hook event lands: the session gets a new prompt.
                self.conn.execute("UPDATE sessions SET last_prompt='next', "
                                  "updated_at='2026-06-15T11:00:00.000000Z' WHERE session_id='s1'")
            elif n == 2:
                clock["t"] += 1  # nothing changed: no line
            elif n == 3:
                clock["t"] += peers.HEARTBEAT_SECS
            return n >= 4

        peer = peers.find_peer(peers.load_config(), PEER_ID)
        rc = self.gate.serve(peer, out=out, clock=lambda: clock["t"], wait=wait,
                             detect=lambda config: None)
        self.assertEqual(rc, 0)
        lines = [json.loads(l) for l in out.getvalue().splitlines()]
        self.assertEqual(len(lines), 3, steps)
        self.assertEqual(steps, [1, 2, 2, 3])
        self.assertEqual(lines[0]["sessions"][0]["last_prompt"], "secret last")
        self.assertEqual(lines[1]["sessions"][0]["last_prompt"], "next")
        self.assertEqual(lines[2]["sessions"], lines[1]["sessions"])

    def test_serve_follows_the_peer_config(self):
        import io
        out = io.StringIO()
        steps = []

        def wait():
            steps.append(1)
            if len(steps) == 1:
                peers.set_peer(PEER_ID, allow_open=False, bin_path="/x/agentboard")
            elif len(steps) == 2:
                peers.remove_peer(PEER_ID)
            return len(steps) > 5

        peer = peers.find_peer(peers.load_config(), PEER_ID)
        rc = self.gate.serve(peer, out=out, wait=wait, detect=lambda config: None)
        self.assertEqual(rc, 0)
        lines = [json.loads(l) for l in out.getvalue().splitlines()]
        # Opening turned off reaches the next line; removal ends the stream.
        self.assertEqual([l["sessions"][0]["remote_open"] for l in lines], ["resume", None])
        self.assertEqual(len(steps), 2)

    def test_serve_stops_on_a_closed_pipe(self):
        class Broken:
            def write(self, _):
                raise BrokenPipeError()

            def flush(self):
                pass

        peer = peers.find_peer(peers.load_config(), PEER_ID)
        self.assertEqual(self.gate.serve(peer, out=Broken(), wait=lambda: False,
                                         detect=lambda config: None), 0)

    def test_serve_refreshes_the_advertised_address(self):
        import io
        out = io.StringIO()
        clock = {"t": 0.0}
        calls, steps = [], []

        def detect(config):
            calls.append(clock["t"])
            if config.get("peer_address") == "boom":
                raise RuntimeError("detector failed")
            return config.get("peer_address") or "auto.vpn"

        def touch(n):
            self.conn.execute("UPDATE sessions SET last_prompt=?, updated_at=? WHERE session_id='s1'",
                              (f"p{n}", f"2026-06-15T11:00:0{n}.000000Z"))

        def wait():
            steps.append(1)
            n = len(steps)
            if n == 1:
                clock["t"] = 30.0  # inside the refresh window: cached
                touch(n)
            elif n == 2:
                clock["t"] = 30.0 + self.gate.ADDRESS_REFRESH_SECS  # past it: detected again
                touch(n)
            elif n == 3:
                peers.set_address("mini.vpn")  # a new choice refreshes at once
            elif n == 4:
                peers.set_address("boom")  # a raising detector keeps the stream
            return n >= 5

        peer = peers.find_peer(peers.load_config(), PEER_ID)
        self.assertEqual(self.gate.serve(peer, out=out, clock=lambda: clock["t"], wait=wait,
                                         detect=detect), 0)
        lines = [json.loads(l) for l in out.getvalue().splitlines()]
        self.assertEqual([l.get("advertised_address") for l in lines],
                         ["auto.vpn", "auto.vpn", "auto.vpn", "mini.vpn", None])
        self.assertEqual(calls, [0.0, 30.0 + self.gate.ADDRESS_REFRESH_SECS,
                                 30.0 + self.gate.ADDRESS_REFRESH_SECS,
                                 30.0 + self.gate.ADDRESS_REFRESH_SECS])


class FakeProc:
    def __init__(self, data=b"", stderr=b"", rc=255):
        import io
        self.stdout = io.BytesIO(data)
        self.stderr = io.BytesIO(stderr)
        self.rc = rc
        self.terminated = False

    def poll(self):
        return self.rc if self.stdout.tell() == len(self.stdout.getvalue()) else None

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        return self.rc

    def kill(self):
        pass


def export_line(sessions=None, machine_id=PEER_ID, **overrides):
    data = {"v": 1, "machine": {"id": machine_id, "name": "Mini"},
            "generated_at": "2026-06-15T11:59:59.000000Z", "share": "full",
            "sessions": sessions if sessions is not None else [
                {"tool": "claude", "session_id": "r1", "state": "running", "title": "Remote work",
                 "updated_at": "2026-06-15T11:59:00.000000Z", "alive": True, "tmux": True,
                 "remote_open": "tmux"},
            ]}
    data.update(overrides)
    return json.dumps(data).encode()


class SyncTests(AgentBoardTestCase):
    def setUp(self):
        super().setUp()
        from agentboard import peer_sync
        self.sync_mod = peer_sync
        self.local = peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        fake_ssh_files()
        self.clock = {"t": 0.0}
        self.spawned = []

    def make_sync(self, procs):
        def spawner(peer, argv):
            self.spawned.append(self.clock["t"])
            return procs.pop(0) if procs else FakeProc()
        return self.sync_mod.PeerSync(
            spawner=spawner, clock=lambda: self.clock["t"],
            wall=lambda: NOW, ssh_argv=lambda peer: ["ssh", peer["host"]], min_line_secs=0)

    def settle(self, sync):
        for link in sync.links.values():
            for thread in (link.reader, link.handler):
                if thread is not None:
                    thread.join(timeout=5)

    def test_bad_lines_are_dropped_and_good_ones_cached(self):
        too_many = export_line(sessions=[{"tool": "claude", "session_id": f"s{i}", "state": "done"}
                                         for i in range(peers.MAX_SESSIONS + 1)])
        wrong_type = export_line(sessions=[{"tool": "claude", "session_id": "x", "state": "done",
                                            "alive": "yes"}])
        oversized = b'{"v":1,"pad":"' + b"x" * (peers.MAX_LINE_BYTES + 10) + b'"}'
        lines = [b"not json", too_many, wrong_type, oversized, export_line(machine_id=OTHER_ID),
                 export_line(v=2), export_line()]
        sync = self.make_sync([FakeProc(b"\n".join(lines) + b"\n")])
        sync.tick()
        self.settle(sync)
        cache = peers.read_cache(PEER_ID)
        self.assertEqual(cache["status"], "online")
        self.assertEqual([s["session_id"] for s in cache["sessions"]], ["r1"])
        self.assertEqual(cache["received_at"], peers.now_iso(NOW))
        self.assertEqual(cache["clock_skew_secs"], -1.0)
        self.assertTrue(peers.stamp_path().exists())
        self.assertEqual(sync.links[PEER_ID].lines, 1)

    def test_rejected_lines_record_an_error(self):
        too_many = export_line(sessions=[{"tool": "claude", "session_id": f"s{i}", "state": "done"}
                                         for i in range(peers.MAX_SESSIONS + 1)])
        sync = self.make_sync([FakeProc(export_line() + b"\n" + too_many + b"\n")])
        sync.tick()
        self.settle(sync)
        cache = peers.read_cache(PEER_ID)
        self.assertEqual(cache["status"], "online")
        self.assertEqual(cache["error"], f"its board is too large to sync ({peers.MAX_SESSIONS + 1} "
                                         "sessions); update both Macs")
        # last_seen_at stays at the last good line, so the peer goes offline
        # (its cached sessions stale) while Settings shows the reason.
        self.assertEqual(cache["last_seen_at"], peers.now_iso(NOW))
        self.assertEqual(peers.peer_status(cache, NOW + timedelta(minutes=5))[0], "offline")
        [listed] = peers.remote_entries(peers.load_config(), NOW + timedelta(minutes=5))[1]
        self.assertEqual(listed["error"], cache["error"])
        sync2 = self.make_sync([FakeProc(b'{"v":1,"pad":"' + b"x" * (peers.MAX_LINE_BYTES + 10) + b'"}\n')])
        sync2.tick()
        self.settle(sync2)
        self.assertIn("too large to sync", peers.read_cache(PEER_ID)["error"])

    def test_a_stopped_link_writes_no_cache(self):
        sync = self.make_sync([])
        sync.reload(force=True)
        link = sync.links[PEER_ID]
        peers.remove_peer(PEER_ID)
        sync._stop(link)
        sync.handle_line(link, export_line())
        self.assertIsNone(peers.read_cache(PEER_ID))

    def test_incompatible_version_sets_status(self):
        sync = self.make_sync([FakeProc(export_line(v=99) + b"\n")])
        sync.tick()
        self.settle(sync)
        self.clock["t"] = 1
        sync.tick()
        self.assertEqual(peers.read_cache(PEER_ID)["status"], "incompatible")

    def test_dying_child_is_retried_with_backoff(self):
        sync = self.make_sync([FakeProc(stderr=b"ssh: connect to host mini.local port 22: Connection refused")
                               for _ in range(10)])
        for t in range(0, 130):
            self.clock["t"] = float(t)
            sync.tick()
            self.settle(sync)
            sync.tick()  # reaps the child that just exited
        self.assertEqual(self.spawned[:6], [0.0, 2.0, 6.0, 14.0, 30.0, 62.0])
        self.assertEqual(self.spawned[6], 122.0)  # capped at 60 s
        cache = peers.read_cache(PEER_ID)
        self.assertEqual(cache["status"], "offline")
        self.assertEqual(cache["error"], "Remote Login is off there")

    def test_backoff_resets_after_a_good_connection(self):
        sync = self.make_sync([FakeProc(), FakeProc(), FakeProc(export_line() + b"\n"), FakeProc()])
        for t in range(0, 20):
            self.clock["t"] = float(t)
            sync.tick()
            self.settle(sync)
            sync.tick()
        # 0 fails, 2 fails, 6 delivers a line then closes, retried 2 s later.
        self.assertEqual(self.spawned[:4], [0.0, 2.0, 6.0, 8.0])

    def test_removed_peer_is_stopped(self):
        proc = FakeProc()
        proc.poll = lambda: None
        sync = self.make_sync([proc])
        sync.tick()
        peers.remove_peer(PEER_ID)
        sync.tick()
        self.assertTrue(proc.terminated)
        self.assertEqual(sync.links, {})

    def test_second_instance_exits_on_the_lock(self):
        fd = self.sync_mod._acquire_lock(self.agentboard_home)
        self.assertIsNotNone(fd)
        try:
            self.assertEqual(self.sync_mod.run(spawner=lambda p, a: FakeProc()),
                             self.sync_mod.EXIT_ALREADY_RUNNING)
        finally:
            os.close(fd)

    def test_exits_when_orphaned_or_without_peers(self):
        with mock.patch("signal.signal"):
            self.assertEqual(self.sync_mod.run(spawner=lambda p, a: FakeProc(),
                                               parent_alive=lambda: False, sleep=lambda s: None), 0)
            peers.remove_peer(PEER_ID)
            self.assertEqual(self.sync_mod.run(spawner=lambda p, a: FakeProc(),
                                               parent_alive=lambda: True, sleep=lambda s: None), 0)

    def test_two_home_loopback(self):
        # The "peer" is a second data dir whose gate serves over a pipe, no ssh.
        other_home = self.tmp_path / "mini-home"
        other_ab = self.tmp_path / "mini-ab"
        other_home.mkdir()
        other_ab.mkdir()
        (other_ab / "machine.json").write_text(json.dumps({"id": PEER_ID, "name": "Mini"}))
        (other_ab / "config.json").write_text(json.dumps({"peers": [{
            "id": self.local["id"], "name": "Laptop", "host": "laptop.local", "user": "someone",
            "allow_open": True, "public_key": fake_key(5), "host_key": fake_key(6)}]}))
        from agentboard import db
        conn = db.connect(other_ab / "agentboard.db")
        insert_session(conn, session_id="mini-1", title="On the mini")
        conn.close()
        env = stub_env(self)
        env.update(HOME=str(other_home), AGENTBOARD_HOME=str(other_ab), SSH_ORIGINAL_COMMAND="serve")

        def spawner(peer, argv):
            return subprocess.Popen(cli_argv(self, "peer-gate", self.local["id"]), env=env,
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)

        with mock.patch("signal.signal"):
            rc = self.sync_mod.run(once=True, spawner=spawner, parent_alive=lambda: True)
        self.assertEqual(rc, 0)
        cache = peers.read_cache(PEER_ID)
        self.assertEqual(cache["status"], "online")
        self.assertEqual([s["title"] for s in cache["sessions"]], ["On the mini"])
        self.assertEqual(cache["machine"]["name"], "Mini")


class MergeTests(AgentBoardTestCase):
    def setUp(self):
        super().setUp()
        from agentboard import cli
        self.cli = cli
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        insert_session(self.conn, session_id="r1", updated_at="2026-06-15T11:00:00.000000Z")

    def cache(self, seen=NOW - timedelta(seconds=5), received=None, **extra):
        data = peers.validate_line(export_line(sessions=[
            {"tool": "claude", "session_id": "r1", "state": "running", "title": "Remote work",
             "updated_at": "2026-06-15T11:59:00.000000Z", "alive": True, "tmux": True,
             "remote_open": "tmux", "notes_count": 2},
        ]))
        cache = {"peer_id": PEER_ID, "status": "online", "error": None,
                 "received_at": peers.now_iso(received or seen), "last_seen_at": peers.now_iso(seen),
                 **data, **extra}
        peers.write_cache(PEER_ID, cache)

    def snapshot(self, now=NOW):
        return self.cli.build_snapshot(self.conn, now=now)

    def test_remote_entry_shape_and_duplicate_ids(self):
        self.cache()
        snap = self.snapshot()
        keys = sorted(e["key"] for e in snap["sessions"])
        self.assertEqual(keys, ["claude:r1", f"claude:r1@{PEER_ID}"])
        remote = next(e for e in snap["sessions"] if e["machine"])
        local = next(e for e in snap["sessions"] if not e["machine"])
        self.assertEqual(remote["machine"], {"id": PEER_ID, "name": "Mini"})
        self.assertEqual((remote["stale"], remote["remote_open"], remote["can_focus"]),
                         (False, "tmux", True))
        self.assertIsNone(remote["resume_command"])
        self.assertEqual((local["machine"], local["stale"], local["remote_open"]), (None, False, None))
        self.assertEqual(snap["machine"]["id"], peers.read_machine()["id"])
        [peer] = snap["peers"]
        self.assertEqual((peer["id"], peer["status"], peer["session_count"]), (PEER_ID, "online", 1))
        self.assertEqual(snap["counts"]["running"], 1)
        self.assertEqual(snap["counts"]["notes"], 2)

    def test_stale_after_45_seconds_and_left_out_of_counts(self):
        self.cache(seen=NOW - timedelta(seconds=46))
        snap = self.snapshot()
        remote = next(e for e in snap["sessions"] if e["machine"])
        self.assertTrue(remote["stale"])
        self.assertEqual(snap["peers"][0]["status"], "offline")
        self.assertEqual(snap["peers"][0]["session_count"], 1)
        self.assertEqual(snap["counts"]["running"], 0)
        self.assertEqual(snap["counts"]["notes"], 0)

    def test_old_cache_is_dropped(self):
        self.cache(seen=NOW - timedelta(days=8))
        snap = self.snapshot()
        self.assertEqual([e["key"] for e in snap["sessions"]], ["claude:r1"])
        self.assertEqual(snap["peers"][0]["status"], "expired")
        peers.update_config(lambda d: d.__setitem__("peer_stale_days", 10))
        self.assertEqual(len(self.snapshot()["sessions"]), 2)

    def test_corrupt_cache_is_skipped(self):
        peers.peers_dir().mkdir(exist_ok=True)
        peers.cache_path(PEER_ID).write_text("{oops")
        snap = self.snapshot()
        self.assertEqual([e["key"] for e in snap["sessions"]], ["claude:r1"])
        self.assertEqual(snap["peers"][0]["status"], "never")

    def test_removed_peers_cache_is_ignored(self):
        self.cache()
        peers.update_config(lambda d: d.__setitem__("peers", []))
        snap = self.snapshot()
        self.assertEqual([e["key"] for e in snap["sessions"]], ["claude:r1"])
        self.assertEqual(snap["peers"], [])

    def test_cache_write_updates_the_stamp(self):
        self.cache()
        first = peers.stamp_path().read_text()
        peers.write_cache(PEER_ID, peers.read_cache(PEER_ID), now=NOW + timedelta(seconds=1))
        self.assertNotEqual(peers.stamp_path().read_text(), first)

    def test_export_leaves_out_peer_sessions(self):
        self.cache()
        data = peers.build_export(self.conn, "full", now=NOW)
        self.assertEqual([s["session_id"] for s in data["sessions"]], ["r1"])
        self.assertEqual(len(data["sessions"]), 1)

    def test_snapshot_opens_no_socket_and_spawns_nothing(self):
        self.cache()
        boom = AssertionError("network or process in snapshot")
        with mock.patch("subprocess.run", side_effect=boom), \
                mock.patch("agentboard.peer_address.candidates", side_effect=boom), \
                mock.patch("subprocess.Popen", side_effect=boom), \
                mock.patch("socket.socket", side_effect=boom), \
                mock.patch("socket.create_connection", side_effect=boom):
            snap = self.snapshot()
        self.assertEqual(len(snap["sessions"]), 2)


class DisplayNameTests(AgentBoardTestCase):
    """A paired Mac's name: its alias here, else the name its sync sends, else
    the name saved at pairing."""

    def setUp(self):
        super().setUp()
        from agentboard import cli
        self.cli = cli
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")

    def cache(self, name="Mac mini", seen=None):
        seen = seen or datetime.now(timezone.utc)
        data = peers.validate_line(export_line(machine={"id": PEER_ID, "name": name}))
        peers.write_cache(PEER_ID, {"peer_id": PEER_ID, "status": "online", "error": None,
                                    "received_at": peers.now_iso(seen),
                                    "last_seen_at": peers.now_iso(seen), **data})

    def names(self):
        """(session machine.name, peers[].name, own_name, alias) from the snapshot."""
        snap = self.cli.build_snapshot(self.conn)
        remote = next(e for e in snap["sessions"] if e["machine"])
        [peer] = snap["peers"]
        return remote["machine"]["name"], peer["name"], peer["own_name"], peer["alias"]

    def test_the_synced_name_wins_over_the_paired_one(self):
        self.cache("Mac mini")
        self.assertEqual(self.names(), ("Mac mini", "Mac mini", "Mac mini", None))

    def test_no_cache_shows_the_paired_name(self):
        _entries, [peer] = peers.remote_entries(peers.load_config(), NOW)
        self.assertEqual((peer["name"], peer["own_name"], peer["alias"]), ("Mini", "Mini", None))

    def test_a_synced_name_clean_name_rejects_falls_back(self):
        self.cache("Mac mini")
        cache = peers.read_cache(PEER_ID)
        cache["machine"]["name"] = "bad\nname"
        peers.write_cache(PEER_ID, cache)
        self.assertEqual(self.names()[:3], ("Mini", "Mini", "Mini"))

    def test_alias_wins_and_clearing_goes_back_to_the_synced_name(self):
        self.cache("Mac mini")
        peers.set_peer(PEER_ID, alias="  Studio ")
        self.assertEqual(self.names(), ("Studio", "Studio", "Mac mini", "Studio"))
        # A later sync line rewrites the cache; the alias stays.
        self.cache("Renamed mini")
        self.assertEqual(self.names(), ("Studio", "Studio", "Renamed mini", "Studio"))
        self.assertEqual(peers.find_peer(peers.load_config(), PEER_ID)["alias"], "Studio")
        peers.set_peer(PEER_ID, clear_alias=True)
        self.assertEqual(self.names(), ("Renamed mini", "Renamed mini", "Renamed mini", None))
        self.assertNotIn("alias", peers.load_config()["peers"][0])

    def test_a_bad_alias_is_refused(self):
        for bad in ("", "   ", "a" * 65, "tab\there"):
            with self.assertRaises(peers.PeerError):
                peers.set_peer(PEER_ID, alias=bad)
        self.assertIsNone(peers.find_peer(peers.load_config(), PEER_ID)["alias"])

    def test_a_malformed_alias_in_config_is_ignored(self):
        self.cache("Mac mini")
        for bad in (5, "", "x\u0000y", ["Studio"]):
            peers.update_config(lambda d: d["peers"][0].__setitem__("alias", bad))
            self.assertEqual(self.names(), ("Mac mini", "Mac mini", "Mac mini", None))

    def test_pairing_again_keeps_the_alias(self):
        peers.set_peer(PEER_ID, alias="Studio")
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        self.assertEqual(peers.find_peer(peers.load_config(), PEER_ID)["alias"], "Studio")

    def test_add_with_a_name_of_its_own_sets_the_alias(self):
        # Before aliases, `add --name` was the name shown for good; a sync
        # sending the Mac's own name must not replace it.
        peers.add_peer(make_code(), name="Custom", bin_path="/x/agentboard")
        self.cache("Mac mini")
        self.assertEqual(self.names(), ("Custom", "Custom", "Mac mini", "Custom"))
        # The code's own name is not a rename: the alias set above is kept.
        peers.add_peer(make_code(), name="Mini", bin_path="/x/agentboard")
        self.assertEqual(self.names()[3], "Custom")
        peers.set_peer(PEER_ID, clear_alias=True)
        peers.add_peer(make_code(), name="Mini", bin_path="/x/agentboard")
        self.assertIsNone(self.names()[3])

    def test_errors_name_the_displayed_name(self):
        from agentboard import peer_cli
        self.cache("Mac mini", seen=datetime.now(timezone.utc) - timedelta(minutes=5))
        with self.assertRaisesRegex(peer_cli.PeerUnavailable, "^Mac mini is offline"):
            peer_cli._remote_target(PEER_ID, "claude", "r1")
        peers.set_peer(PEER_ID, alias="Studio")
        with self.assertRaisesRegex(peer_cli.PeerUnavailable, "^Studio is offline"):
            peer_cli._remote_target(PEER_ID, "claude", "r1")


BANNER = "***********\n  Authorized use only\n\n  All activity is logged\n***********\n"


class RemoteActionTests(AgentBoardTestCase):
    def setUp(self):
        super().setUp()
        from agentboard import cli, peer_cli
        self.cli, self.peer_cli = cli, peer_cli
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        fake_ssh_files()
        self.calls = []

    def write_cache(self, remote_open, seen=None):
        seen = seen or datetime.now(timezone.utc)
        sessions = [{"tool": "claude", "session_id": "r1", "state": "running",
                     "remote_open": remote_open}]
        peers.write_cache(PEER_ID, {
            "peer_id": PEER_ID, "status": "online", "received_at": peers.now_iso(seen),
            "last_seen_at": peers.now_iso(seen), "sessions": sessions})

    def run_fake(self, argv, **kwargs):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def args(self, **kw):
        import argparse
        base = dict(tool="claude", session_id="r1", machine=PEER_ID, print=False)
        base.update(kw)
        return argparse.Namespace(**base)

    def test_tmux_opens_a_terminal_on_peer_open(self):
        self.write_cache("tmux")
        rc = self.cli.cmd_focus(self.args(), run_osascript=self.run_fake)
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls[0], ["open", "-Ra", "iTerm"])
        script_call = self.calls[1]
        self.assertEqual(script_call[:3], ["osascript", "-e", self.cli._ITERM_NEW_WINDOW_APPLESCRIPT])
        self.assertTrue(script_call[3].endswith(f"peer-open --machine {PEER_ID} --verb attach claude r1"))

    def test_resume_uses_resume_verb_and_terminal_without_iterm(self):
        self.write_cache("resume")

        def run(argv, **kwargs):
            self.calls.append(argv)
            rc = 1 if argv[:2] == ["open", "-Ra"] else 0
            return subprocess.CompletedProcess(argv, rc, "", "")

        rc = self.cli.cmd_resume(self.args(), run_osascript=run)
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls[1][2], self.cli._TERMINAL_RESUME_APPLESCRIPT)
        self.assertIn("--verb resume claude r1", self.calls[1][3])

    def test_screen_falls_back_to_vnc(self):
        self.write_cache("screen")
        rc = self.cli.cmd_focus(self.args(), run_osascript=self.run_fake)
        self.assertEqual(rc, 0)
        lookup, ssh, vnc = self.calls  # the name resolves to nothing: no nettop
        self.assertEqual(lookup[0], "dscacheutil")
        self.assertEqual(ssh[0], "/usr/bin/ssh")
        self.assertEqual(ssh[-1], "focus claude r1")
        self.assertEqual(vnc, ["open", "vnc://someone@mini.local"])

    def test_offline_or_unknown_peer_fails_fast(self):
        self.write_cache("tmux", seen=datetime.now(timezone.utc) - timedelta(minutes=5))
        with mock.patch("sys.stderr"):
            self.assertEqual(self.cli.cmd_focus(self.args(), run_osascript=self.run_fake),
                             peers.EXIT_PEER_UNAVAILABLE)
            self.assertEqual(self.cli.cmd_focus(self.args(machine=OTHER_ID), run_osascript=self.run_fake),
                             peers.EXIT_PEER_UNAVAILABLE)
        self.assertEqual(self.calls, [])

    def test_not_allowed_fails(self):
        self.write_cache(None)
        with mock.patch("sys.stderr"):
            self.assertEqual(self.cli.cmd_focus(self.args(), run_osascript=self.run_fake), 1)

    def test_mark_builds_a_bounded_ssh_call(self):
        self.write_cache("tmux")
        seen = {}

        def run(argv, **kwargs):
            seen.update(kwargs)
            self.calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")

        rc = self.cli.cmd_mark(self.args(action="snooze", hours=2.0, note=None), run=run)
        self.assertEqual(rc, 0)
        [argv] = self.calls
        self.assertEqual(argv[-1], "mark claude r1 snooze 2")
        self.assertIn("BatchMode=yes", argv)
        self.assertIn(f"HostKeyAlias=agentboard-{PEER_ID}", argv)
        self.assertIn(f'UserKnownHostsFile="{peers.known_hosts_path()}"', argv)
        self.assertEqual(argv[argv.index("--") + 1], "mini.local")
        self.assertEqual(seen.get("timeout"), self.peer_cli.REMOTE_CALL_TIMEOUT_SECS)

    def _failed_mark(self, stderr, rc):
        import io
        self.write_cache("tmux")
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            code = self.cli.cmd_mark(
                self.args(action="done", hours=None, note=None),
                run=lambda argv, **kw: subprocess.CompletedProcess(argv, rc, "", stderr))
        return code, err.getvalue()

    def test_mark_names_a_failed_key_exchange(self):
        code, text = self._failed_mark(
            "Unable to negotiate with 192.0.2.1 port 22: no matching key exchange method found. "
            "Their offer: curve25519-sha256", 255)
        self.assertNotEqual(code, 0)
        self.assertIn("Mini", text)
        self.assertIn("post-quantum key exchange", text)
        self.assertNotIn("refused the mark", text)
        self.assertNotIn("Unable to negotiate", text)

    def test_mark_shows_a_gate_refusal_without_the_server_banner(self):
        refusal = "agentboard: refused: unknown session\n"
        plain = self._failed_mark(refusal, 2)
        self.assertEqual(plain, (1, f"Mini refused the mark: {refusal}"))
        self.assertEqual(self._failed_mark(BANNER + refusal, 2), plain)

    def test_mark_hours_are_formatted_as_the_gate_checks(self):
        self.write_cache("tmux")
        rc = self.cli.cmd_mark(self.args(action="snooze", hours=0.3333, note=None), run=self.run_fake)
        self.assertEqual(rc, 0)
        self.assertEqual(self.calls[-1][-1], "mark claude r1 snooze 0.333")
        from agentboard import peer_gate
        self.assertEqual(peer_gate.parse_command(self.calls[-1][-1])[1]["hours"], 0.333)
        self.calls.clear()
        with mock.patch("sys.stderr"):
            for hours in (1234567.0, -1.0):
                rc = self.cli.cmd_mark(self.args(action="snooze", hours=hours, note=None),
                                       run=self.run_fake)
                self.assertEqual(rc, 1)
        self.assertEqual(self.calls, [])

    def test_peer_open_execs_ssh_with_a_tty(self):
        import argparse
        calls = []
        rc = self.peer_cli.cmd_peer_open(
            argparse.Namespace(machine=PEER_ID, verb="attach", tool="claude", session_id="r1"),
            execv=lambda path, argv: calls.append(argv))
        self.assertEqual(rc, 0)
        self.assertEqual(calls[0][1], "-tt")
        self.assertEqual(calls[0][-1], "attach claude r1")


class RemoteControlTests(AgentBoardTestCase):
    URL = "https://claude.ai/code/session_01KVjE5EzNMnQ54BKG8zNp3J"

    def test_url_comes_from_the_registry_for_a_live_session(self):
        from agentboard import cli
        entry = {"bridgeSessionId": "session_01KVjE5EzNMnQ54BKG8zNp3J"}
        self.assertEqual(cli._remote_control_url(entry, True), self.URL)
        self.assertIsNone(cli._remote_control_url(entry, False))
        self.assertIsNone(cli._remote_control_url({"bridgeSessionId": "../evil"}, True))
        self.assertIsNone(cli._remote_control_url(None, True))

    def test_snapshot_reads_it_from_the_registry(self):
        from agentboard import cli
        pid = os.getpid()
        registry = self.fake_home / ".claude" / "sessions"
        registry.mkdir()
        (registry / f"{pid}.json").write_text(json.dumps({
            "sessionId": "s1", "pid": pid, "status": "busy", "kind": "interactive",
            "bridgeSessionId": "session_01KVjE5EzNMnQ54BKG8zNp3J",
            "updatedAt": 1781600000000}))
        insert_session(self.conn, session_id="s1", pid=pid, last_event="UserPromptSubmit")
        entry = cli.build_snapshot(self.conn, include_all=True)["sessions"][0]
        self.assertTrue(entry["alive"])
        self.assertEqual(entry["remote_control_url"], self.URL)

    def test_export_prefers_remote_control_over_screen_at_full_only(self):
        entry = {"alive": True, "tmux": False, "remote_control_url": self.URL}
        self.assertEqual(peers.remote_open_for(entry, True, "full"), "remote-control")
        self.assertEqual(peers.remote_open_for(entry, True, "titles"), "screen")
        self.assertEqual(peers.remote_open_for(dict(entry, tmux=True), True, "full"), "tmux")
        exported = peers.export_entry(dict(entry, tool="claude", session_id="x", state="running"),
                                      "titles", True)
        self.assertNotIn("remote_control_url", exported)

    def test_received_urls_are_checked(self):
        def session(url):
            return {"tool": "claude", "session_id": "r1", "state": "running", "alive": True,
                    "remote_open": "remote-control", "remote_control_url": url}
        good = peers.validate_line(export_line(sessions=[session(self.URL)]))["sessions"][0]
        self.assertEqual((good["remote_open"], good["remote_control_url"]), ("remote-control", self.URL))
        for bad in ("https://evil.example/code/session_01KVjE5EzNMnQ54BKG8zNp3J",
                    "file:///etc/passwd", "https://claude.ai/code/session_x;rm"):
            got = peers.validate_line(export_line(sessions=[session(bad)]))["sessions"][0]
            self.assertEqual((got["remote_open"], got["remote_control_url"]), ("screen", None))

    def test_click_opens_the_desktop_app(self):
        import argparse
        from agentboard import cli
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        now = datetime.now(timezone.utc)
        peers.write_cache(PEER_ID, {
            "peer_id": PEER_ID, "status": "online", "received_at": peers.now_iso(now),
            "last_seen_at": peers.now_iso(now), "sessions": [
                {"tool": "claude", "session_id": "r1", "state": "running",
                 "remote_open": "remote-control", "remote_control_url": self.URL}]})
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")

        args = argparse.Namespace(tool="claude", session_id="r1", machine=PEER_ID, print=False)
        self.assertEqual(cli.cmd_focus(args, run_osascript=run), 0)
        self.assertEqual(calls[0][0], "dscacheutil")  # no address: no nettop
        self.assertEqual(calls[1:], [["open", "-b", "com.anthropic.claudefordesktop",
                                      "claude://claude.ai/code/session_01KVjE5EzNMnQ54BKG8zNp3J"]])


class ClickOrderTests(AgentBoardTestCase):
    """What a click on a Screen Sharing or Remote Control row of another Mac
    runs, given the peer's focus result and the local Screen Sharing link."""
    URL = RemoteControlTests.URL
    CLAUDE_LINK = "claude://claude.ai/code/session_01KVjE5EzNMnQ54BKG8zNp3J"
    PEER_ADDR = "100.64.0.7"
    DESKTOP = ["open", "-b", "com.anthropic.claudefordesktop", CLAUDE_LINK]
    ACTIVATE = ["open", "-b", "com.apple.ScreenSharing"]
    VNC = ["open", "vnc://someone@mini.local"]
    LOOKUP = ["dscacheutil", "-q", "host", "-a", "name", "mini.local"]

    def setUp(self):
        super().setUp()
        from agentboard import cli
        self.cli = cli
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        fake_ssh_files()
        self.calls = []

    def write_cache(self, remote_open, url=None):
        now = datetime.now(timezone.utc)
        session = {"tool": "claude", "session_id": "r1", "state": "running",
                   "remote_open": remote_open}
        if url:
            session["remote_control_url"] = url
        peers.write_cache(PEER_ID, {
            "peer_id": PEER_ID, "status": "online", "received_at": peers.now_iso(now),
            "last_seen_at": peers.now_iso(now), "sessions": [session]})

    def click(self, link=None, focus_rc=0, desktop_rc=0, activate_rc=0, **kw):
        nettop = {"outgoing": f"tcp4 10.0.0.2:51234<->{self.PEER_ADDR}:5900,utun4,Established,\n",
                  "incoming": f"tcp4 10.0.0.2:5900<->{self.PEER_ADDR}:60001,utun4,Established,\n",
                  None: ""}[link]

        def run(argv, **kwargs):
            self.calls.append(argv)
            out, rc = "", 0
            if argv[0] == "/usr/bin/ssh":
                rc = focus_rc
            elif argv[0] == "dscacheutil":
                out = f"name: mini.local\nip_address: {self.PEER_ADDR}\n"
            elif argv[0] == "nettop":
                out = ",interface,state,\n" + nettop
            elif argv[:3] == ["open", "-b", "com.anthropic.claudefordesktop"]:
                if desktop_rc is None:
                    raise subprocess.TimeoutExpired(argv, 1)
                rc = desktop_rc
            elif argv == self.ACTIVATE:
                rc = activate_rc
            return subprocess.CompletedProcess(argv, rc, out, "")

        import argparse
        args = argparse.Namespace(tool="claude", session_id="r1", machine=PEER_ID,
                                  **{"print": False, "via": None, **kw})
        with mock.patch("sys.stderr"):
            return self.cli.cmd_focus(args, run_osascript=run)

    def kinds(self):
        return [c[0] if c[0] != "open" else c for c in self.calls]

    def test_screen_focus_ok_outgoing_link_activates_only(self):
        self.write_cache("screen")
        self.assertEqual(self.click(link="outgoing"), 0)
        # Screen Sharing comes forward before the ssh round trip, not after it.
        self.assertEqual(self.kinds(), ["dscacheutil", "nettop", self.ACTIVATE, "/usr/bin/ssh"])

    def test_screen_focus_ok_no_link_opens_vnc(self):
        self.write_cache("screen")
        self.assertEqual(self.click(link=None), 0)
        self.assertEqual(self.kinds(), ["dscacheutil", "nettop", "/usr/bin/ssh", self.VNC])

    def test_screen_focus_failed_opens_vnc(self):
        for link in ("outgoing", "incoming", None):
            self.calls.clear()
            self.write_cache("screen")
            self.assertEqual(self.click(link=link, focus_rc=1), 0)
            self.assertEqual(self.kinds()[-1], self.VNC, link)

    def test_screen_incoming_link_opens_nothing(self):
        # AgentBoard on this Mac is being used from the peer over Screen Sharing.
        self.write_cache("screen")
        self.assertEqual(self.click(link="incoming"), 0)
        self.assertEqual(self.kinds(), ["dscacheutil", "nettop", "/usr/bin/ssh"])

    def test_remote_control_with_link_uses_screen_sharing(self):
        self.write_cache("remote-control", self.URL)
        self.assertEqual(self.click(link="outgoing"), 0)
        self.assertEqual(self.kinds(), ["dscacheutil", "nettop", self.ACTIVATE, "/usr/bin/ssh"])
        self.assertEqual(self.calls[3][-1], "focus claude r1")

    def test_screen_activate_failure_still_succeeds_without_vnc(self):
        self.write_cache("screen")
        with mock.patch("agentboard.diag.info") as info:
            self.assertEqual(self.click(link="outgoing", activate_rc=1), 0)
        self.assertEqual(self.kinds(), ["dscacheutil", "nettop", self.ACTIVATE, "/usr/bin/ssh"])
        logged = [c.kwargs for c in info.call_args_list if c.args[1:] == ("remote_open",)]
        self.assertEqual(logged[-1]["opened"], "activate_failed")

    def test_remote_control_incoming_link_focuses_on_the_peer_only(self):
        # The peer is viewing this Mac (PR #39 owner review): the session comes
        # forward on the peer and the desktop app does not open here.
        self.write_cache("remote-control", self.URL)
        self.assertEqual(self.click(link="incoming"), 0)
        self.assertEqual(self.kinds(), ["dscacheutil", "nettop", "/usr/bin/ssh"])
        self.assertEqual(self.calls[2][-1], "focus claude r1")

    def test_remote_control_incoming_link_but_focus_failed_opens_desktop(self):
        self.write_cache("remote-control", self.URL)
        self.assertEqual(self.click(link="incoming", focus_rc=1), 0)
        self.assertEqual(self.kinds(), ["dscacheutil", "nettop", "/usr/bin/ssh", self.DESKTOP])

    def test_remote_control_desktop_timeout_opens_browser(self):
        self.write_cache("remote-control", self.URL)
        self.assertEqual(self.click(link=None, desktop_rc=None), 0)
        self.assertEqual(self.kinds(), ["dscacheutil", "nettop", self.DESKTOP, ["open", self.URL]])

    def test_remote_control_link_but_focus_failed_opens_desktop(self):
        self.write_cache("remote-control", self.URL)
        self.assertEqual(self.click(link="outgoing", focus_rc=1), 0)
        self.assertEqual(self.kinds(), ["dscacheutil", "nettop", self.ACTIVATE, "/usr/bin/ssh",
                                        self.DESKTOP])

    def test_remote_control_no_link_opens_desktop(self):
        self.write_cache("remote-control", self.URL)
        self.assertEqual(self.click(link=None), 0)
        self.assertEqual(self.kinds(), ["dscacheutil", "nettop", self.DESKTOP])

    def test_remote_control_without_desktop_app_opens_browser(self):
        self.write_cache("remote-control", self.URL)
        self.assertEqual(self.click(link=None, desktop_rc=1), 0)
        self.assertEqual(self.kinds(), ["dscacheutil", "nettop", self.DESKTOP, ["open", self.URL]])

    def test_via_browser_opens_the_https_url_only(self):
        self.write_cache("remote-control", self.URL)
        self.assertEqual(self.click(link="outgoing", via="browser"), 0)
        self.assertEqual(self.calls, [["open", self.URL]])

    def test_via_screen_always_opens_vnc(self):
        for how, url in (("screen", None), ("remote-control", self.URL)):
            self.calls.clear()
            self.write_cache(how, url)
            self.assertEqual(self.click(link="outgoing", via="screen"), 0)
            self.assertEqual(self.kinds(), ["/usr/bin/ssh", self.VNC], how)

    def test_via_is_ignored_for_tmux_rows(self):
        self.write_cache("tmux")
        self.assertEqual(self.click(via="screen"), 0)
        self.assertEqual(self.calls[0], ["open", "-Ra", "iTerm"])

    def test_print_is_unchanged(self):
        self.write_cache("remote-control", self.URL)
        with mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(self.click(link="outgoing", print=True), 0)
        self.assertEqual(out.getvalue().strip(), self.URL)
        self.assertEqual(self.calls, [])

    def test_invalid_url_falls_back_to_screen_sharing(self):
        self.write_cache("remote-control", "https://evil.example/code/session_01KVjE5EzNMnQ54BKG8zNp3J")
        self.assertEqual(self.click(link=None), 0)
        self.assertEqual(self.kinds(), ["dscacheutil", "nettop", "/usr/bin/ssh", self.VNC])


SHIM = Path(__file__).resolve().parents[1] / "bin" / "agentboard"


_CLI_DRIVER = '''
import sys
from pathlib import Path
core, tmp = sys.argv[1:3]
sys.path.insert(0, core)
from agentboard import cli, peers
peers.pq_capable = lambda run=None: False
peers.inbound_capable = lambda run=None: False
peers._pq_host_key_served = lambda key, run=None, connect=None: "ok"
peers.PQ_HOST_KEY_PATH = Path(tmp) / "no pq host key.pub"
old, peers.HOST_KEY_PATH = peers.HOST_KEY_PATH, Path(tmp) / "no host key.pub"
for fn in vars(peers).values():
    if getattr(fn, "__defaults__", None):
        fn.__defaults__ = tuple(peers.HOST_KEY_PATH if d is old else d for d in fn.__defaults__)
sys.exit(cli.main(sys.argv[3:]))
'''


def cli_argv(test, *args) -> list:
    """The CLI in a child process that can't see this Mac's ssh: the test's
    patches don't reach a child, and the shipped code has no switch for it
    (what ssh can do and the host keys decide who is trusted)."""
    driver = test.tmp_path / "cli_driver.py"
    driver.write_text(_CLI_DRIVER)
    return [sys.executable, str(driver), str(SHIM.parents[1]), str(test.tmp_path), *args]


def stub_env(test) -> dict:
    bindir = test.tmp_path / "stub-bin"
    bindir.mkdir(exist_ok=True)
    stub = bindir / "python3"
    stub.write_text(f'#!/bin/bash\nexec "{sys.executable}" "$@"\n')
    stub.chmod(0o755)
    env = dict(os.environ)
    env["PATH"] = f"{bindir}:{env.get('PATH', '')}"
    env["HOME"] = str(test.fake_home)
    env["AGENTBOARD_HOME"] = str(test.agentboard_home)
    env.pop("AGENTBOARD_CORE_DIR", None)
    return env


class PeersCliTests(AgentBoardTestCase):
    def run_shim(self, *args, env=None):
        return subprocess.run(cli_argv(self, *args), env=env or stub_env(self),
                              capture_output=True, text=True, timeout=60)

    def test_the_shim_runs_a_peers_command(self):
        result = subprocess.run([str(SHIM), "peers", "set-self", "--name", "Laptop"],
                                env=stub_env(self), capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["machine"]["name"], "Laptop")

    def test_the_driver_shows_no_capability_and_makes_no_pq_key(self):
        listing = json.loads(self.run_shim("peers", "list", "--json").stdout)
        self.assertIs(listing["pq"]["capable"], False)
        self.assertEqual(listing["pq"]["key"], False)
        self.assertFalse(peers.pq_key_path().exists())

    def test_add_list_set_remove_through_the_shim(self):
        result = self.run_shim("peers", "add", "--code", make_code(), "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        preview = json.loads(result.stdout)
        self.assertEqual((preview["name"], preview["own"], preview["known"]), ("Mini", False, False))
        self.assertFalse((self.agentboard_home / "config.json").exists())

        result = self.run_shim("peers", "add", "--code", make_code())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["id"], PEER_ID)
        self.assertEqual(peers.authorized_ids(), {PEER_ID})

        result = self.run_shim("peers", "set", "--id", PEER_ID, "--host", "mini.vpn",
                               "--allow-open", "off")
        self.assertEqual(result.returncode, 0, result.stderr)
        peer = peers.find_peer(peers.load_config(), PEER_ID)
        self.assertEqual((peer["host"], peer["allow_open"]), ("mini.vpn", False))
        line = (self.fake_home / ".ssh" / "authorized_keys").read_text()
        self.assertNotIn("pty", line)

        result = self.run_shim("peers", "set-self", "--name", "Laptop", "--share", "titles")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["share"], "titles")

        result = self.run_shim("peers", "list", "--json")
        self.assertEqual(result.returncode, 0, result.stderr)
        listing = json.loads(result.stdout)
        self.assertEqual(listing["machine"]["name"], "Laptop")
        self.assertEqual(listing["share"], "titles")
        self.assertIn(listing["remote_login"], ("on", "off", "unknown"))
        [item] = listing["peers"]
        self.assertEqual((item["id"], item["status"], item["authorized"]), (PEER_ID, "never", True))
        self.assertEqual((item["name"], item["own_name"], item["alias"]), ("Mini", "Mini", None))

        result = self.run_shim("peers", "set", "--id", PEER_ID, "--alias=Studio")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["alias"], "Studio")
        [item] = json.loads(self.run_shim("peers", "list", "--json").stdout)["peers"]
        self.assertEqual((item["name"], item["own_name"], item["alias"]), ("Studio", "Mini", "Studio"))
        result = self.run_shim("peers", "set", "--id", PEER_ID, "--alias=-x", "--clear-alias")
        self.assertEqual(result.returncode, 2)
        result = self.run_shim("peers", "set", "--id", PEER_ID, "--alias=")
        self.assertEqual(result.returncode, 1)
        result = self.run_shim("peers", "set", "--id", PEER_ID, "--clear-alias")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(json.loads(result.stdout)["alias"])

        result = self.run_shim("peers", "remove", "--id", PEER_ID)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(peers.authorized_ids(), set())
        self.assertEqual(json.loads(self.run_shim("peers", "list", "--json").stdout)["peers"], [])

    def test_bad_code_and_unknown_peer_fail_cleanly(self):
        result = self.run_shim("peers", "add", "--code", "nonsense")
        self.assertEqual(result.returncode, 1)
        self.assertIn("not an AgentBoard pairing code", result.stderr)
        result = self.run_shim("peers", "set", "--id", PEER_ID, "--name", "x")
        self.assertEqual(result.returncode, 1)
        result = self.run_shim("peers", "remove")
        self.assertEqual(result.returncode, 2)


class SecurityReviewTests(AgentBoardTestCase):
    """Follow-ups from the security re-review of the peer-sync PR."""

    def ak(self) -> Path:
        return self.fake_home / ".ssh" / "authorized_keys"

    # (a) trailing newlines never pass a pattern
    def test_a_field_ending_in_a_newline_is_rejected(self):
        for field, value in (("id", PEER_ID), ("key", fake_key(1)), ("host_key", fake_key(2)),
                             ("host", "mini.local"), ("user", "someone")):
            with self.subTest(field=field):
                with self.assertRaises(peers.PeerError):
                    peers.parse_code(make_code(**{field: value + "\n"}))

    def test_add_then_remove_leaves_authorized_keys_byte_identical(self):
        self.ak().parent.mkdir(mode=0o700)
        before = b"ssh-ed25519 AAAAother me@laptop\n# comment\n"
        self.ak().write_bytes(before)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        self.assertEqual(self.ak().read_bytes().count(b"\n"), 3)
        peers.remove_peer(PEER_ID)
        self.assertEqual(self.ak().read_bytes(), before)

    def test_gate_and_sender_patterns_refuse_a_trailing_newline(self):
        from agentboard import peer_gate
        for command in ("serve\n", "mark claude s1 done\n", "mark claude s1 snooze 3\n"):
            with self.subTest(command=command):
                with self.assertRaises(peer_gate.Refused):
                    peer_gate.parse_command(command)
        self.assertIsNone(peer_gate._HOURS_RE.match("3\n"))
        self.assertIsNone(peers._REMOTE_CONTROL_URL_RE.match(
            "https://claude.ai/code/session_01KVjE5EzNMnQ54BKG8zNp3J\n"))

    def test_authorized_line_refuses_a_quote_or_control_character_in_the_path(self):
        for path in ("/a'b/agentboard", "/a\tb/agentboard", "/a\nb/agentboard", "/a\\b/x"):
            with self.subTest(path=path):
                with self.assertRaises(peers.PeerError):
                    peers.authorized_line(PEER_ID, fake_key(1), True, bin_path=path)
        line = peers.authorized_line(PEER_ID, fake_key(1), True, bin_path="/a b/agentboard")
        self.assertIn("command=\"'/a b/agentboard' peer-gate ", line)

    # (b) ssh ignores the user's ssh_config and forwards nothing
    def test_ssh_argv_reads_no_config_and_forwards_nothing(self):
        from agentboard import peer_cli
        peer = {"id": PEER_ID, "user": "someone", "host": "mini.local"}
        fake_ssh_files()
        argv = peer_cli.ssh_argv(peer, "serve")
        self.assertEqual(argv[argv.index("-F") + 1], "none")
        self.assertLess(argv.index("-F"), argv.index("--"))
        options = {argv[i + 1] for i, a in enumerate(argv) if a == "-o"}
        for option in ("ForwardAgent=no", "ForwardX11=no", "IdentitiesOnly=yes",
                       "IdentityAgent=none", "VerifyHostKeyDNS=no"):
            self.assertIn(option, options)

    # (c) received-line hardening
    def test_lone_surrogates_are_replaced(self):
        line = export_line(sessions=[{"tool": "claude", "session_id": "r1", "state": "running",
                                      "title": "a\ud800b", "notes": [{"text": "x\udfffy"}]}])
        self.assertIn(b"\\ud800", line)
        [session] = peers.validate_line(line)["sessions"]
        self.assertEqual(session["title"], "a?b")
        self.assertEqual(session["notes"][0]["text"], "x?y")
        json.dumps(session).encode("utf-8")  # no surrogate left to fail encoding

    def test_session_ids_starting_with_a_dash_or_ending_in_a_newline_are_rejected(self):
        for bad in ("-h", "--print", "s1\n"):
            with self.subTest(session_id=bad):
                with self.assertRaises(peers.LineRejected):
                    peers.validate_line(export_line(sessions=[
                        {"tool": "claude", "session_id": bad, "state": "done"}]))
        from agentboard import peer_gate
        with self.assertRaises(peer_gate.Refused):
            peer_gate.parse_command("mark claude -h done")

    def test_deeply_nested_line_is_rejected_not_raised(self):
        with self.assertRaises(peers.LineRejected) as caught:
            peers.validate_line(b"[" * 200000)
        self.assertEqual(str(caught.exception), "not json")

    def test_duplicate_sessions_in_one_line_keep_the_first(self):
        line = export_line(sessions=[
            {"tool": "claude", "session_id": "r1", "state": "running", "title": "first"},
            {"tool": "claude", "session_id": "r1", "state": "done", "title": "second"},
            {"tool": "codex", "session_id": "r1", "state": "done"},
        ])
        sessions = peers.validate_line(line)["sessions"]
        self.assertEqual([(s["tool"], s.get("title")) for s in sessions],
                         [("claude", "first"), ("codex", None)])

    def test_export_leaves_out_a_session_id_the_receiver_would_refuse(self):
        peers.ensure_machine(run=no_scutil)
        snapshot = {"sessions": [{"tool": "claude", "session_id": "-odd", "state": "done"},
                                 {"tool": "claude", "session_id": "ok1", "state": "done"}]}
        export = peers.build_export(None, "state", snapshot=snapshot)
        self.assertEqual([s["session_id"] for s in export["sessions"]], ["ok1"])
        peers.validate_line(peers.encode_export(export))

    # fingerprint covers every field
    def test_fingerprint_covers_every_field_and_is_96_bits(self):
        base = peers.parse_code(make_code())["fingerprint"]
        self.assertEqual(len(base.replace("-", "")) * 4, 96)
        for field, value in (("id", OTHER_ID), ("key", fake_key(7)), ("host_key", fake_key(8)),
                             ("host", "evil.local"), ("user", "other"), ("name", "Other")):
            with self.subTest(field=field):
                self.assertNotEqual(peers.parse_code(make_code(**{field: value}))["fingerprint"], base)

    def test_listed_fingerprint_is_the_codes_after_a_host_edit(self):
        added = peers.add_peer(make_code(), bin_path="/x/agentboard")
        peers.set_peer(PEER_ID, host="mini.vpn")
        self.assertEqual(peers.find_peer(peers.load_config(), PEER_ID)["fingerprint"],
                         added["fingerprint"])

    def test_a_lone_surrogate_in_a_timestamp_is_rejected(self):
        bad = "2026-01-01\ud80012:00:00"
        self.assertIsNone(peers.parse_ts(bad))
        for field in ("started_at", "updated_at", "ended_at", "turn_finished_at", "context_at"):
            with self.subTest(field=field):
                with self.assertRaises(peers.LineRejected):
                    peers.validate_line(export_line(sessions=[
                        {"tool": "claude", "session_id": "r1", "state": "done", field: bad}]))
        with self.assertRaises(peers.LineRejected):
            peers.validate_line(export_line(sessions=[
                {"tool": "claude", "session_id": "r1", "state": "snoozed",
                 "triage": {"state": "snoozed", "until": bad}}]))
        with self.assertRaises(peers.LineRejected):
            peers.validate_line(export_line(generated_at=bad))

    def test_add_reports_an_unwritable_authorized_keys_and_lists_nothing(self):
        peers.ensure_machine(run=no_scutil)
        self.ak().parent.mkdir(mode=0o700)
        self.ak().mkdir()  # a directory where the file should be
        with self.assertRaises(peers.PeerError) as caught:
            peers.add_peer(make_code(), bin_path="/x/agentboard")
        self.assertIn("authorized_keys", str(caught.exception))
        self.assertIsNone(peers.find_peer(peers.load_config(), PEER_ID))

    def test_config_rewrite_holds_a_lock_on_the_data_directory(self):
        import fcntl
        import threading
        fd = os.open(self.agentboard_home, os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX)
        done = threading.Event()
        worker = threading.Thread(target=lambda: (peers.set_share("titles"), done.set()))
        worker.start()
        try:
            self.assertFalse(done.wait(0.3))
        finally:
            os.close(fd)
        worker.join(timeout=5)
        self.assertTrue(done.is_set())
        self.assertEqual(peers.load_config()["peer_share"], "titles")

    def test_concurrent_config_changes_are_all_kept(self):
        import threading
        names = [f"k{i}" for i in range(20)]
        threads = [threading.Thread(target=peers.update_config,
                                    args=(lambda data, n=n: data.__setitem__(n, True),))
                   for n in names]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertTrue(all(peers.load_config().get(n) for n in names))

    # (e) a symlinked authorized_keys stays a symlink
    def test_symlinked_authorized_keys_is_written_through(self):
        self.ak().parent.mkdir(mode=0o700)
        target = self.tmp_path / "dotfiles" / "authorized_keys"
        target.parent.mkdir()
        target.write_bytes(b"keep\n")
        os.symlink(target, self.ak())
        peers.authorize(PEER_ID, fake_key(1), True, bin_path="/x/agentboard")
        self.assertTrue(self.ak().is_symlink())
        self.assertIn(b"agentboard-peer:" + PEER_ID.encode(), target.read_bytes())
        peers.deauthorize(PEER_ID)
        self.assertTrue(self.ak().is_symlink())
        self.assertEqual(target.read_bytes(), b"keep\n")

    def test_rewrite_holds_a_lock_on_the_ssh_directory(self):
        import fcntl
        import threading
        self.ak().parent.mkdir(mode=0o700)
        fd = os.open(self.ak().parent, os.O_RDONLY)
        fcntl.flock(fd, fcntl.LOCK_EX)
        done = threading.Event()
        worker = threading.Thread(target=lambda: (
            peers.authorize(PEER_ID, fake_key(1), True, bin_path="/x/agentboard"), done.set()))
        worker.start()
        try:
            self.assertFalse(done.wait(0.3))  # waits for our lock
        finally:
            os.close(fd)
        worker.join(timeout=5)
        self.assertTrue(done.is_set())

    # minor hardening
    def test_allow_open_is_on_only_when_true_or_missing(self):
        base = {"id": PEER_ID, "host": "h", "user": "u"}
        self.assertTrue(peers._clean_peer(base)["allow_open"])
        self.assertTrue(peers._clean_peer(dict(base, allow_open=True))["allow_open"])
        for value in ("off", 0, 1, "true", None):
            with self.subTest(value=value):
                self.assertFalse(peers._clean_peer(dict(base, allow_open=value))["allow_open"])

    def test_link_identity_changes_with_the_keys(self):
        from agentboard import peer_sync
        peer = {"id": PEER_ID, "host": "h", "user": "u", "allow_open": True,
                "public_key": fake_key(1), "host_key": fake_key(2)}
        self.assertNotEqual(peer_sync.Link(peer).identity(),
                            peer_sync.Link(dict(peer, public_key=fake_key(3))).identity())

    def test_receiver_handles_at_most_one_line_a_second_and_only_the_newest(self):
        from agentboard import peer_sync
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        sleeps, handled = [], []
        box = peer_sync._Latest()

        def line_sleep(secs):
            sleeps.append(secs)
            box.put(export_line(sessions=[], generated_at="2026-06-15T11:59:59.000004Z"))

        sync = peer_sync.PeerSync(spawner=lambda p, a: None, wall=lambda: NOW,
                                  ssh_argv=lambda p: ["ssh"], line_sleep=line_sleep)
        sync.reload(force=True)
        link = sync.links[PEER_ID]
        real_handle = sync.handle_line

        def handle(link_, raw, generation=None):
            handled.append(json.loads(raw)["generated_at"][-2:])
            if len(handled) == 1:  # a burst arrives while the first is handled
                for n in (2, 3):
                    box.put(export_line(generated_at=f"2026-06-15T11:59:59.00000{n}Z"))
            else:
                box.close()
            return real_handle(link_, raw, generation)

        sync.handle_line = handle
        box.put(export_line(generated_at="2026-06-15T11:59:59.000001Z"))
        sync._handle(link, box, link.generation)
        # 1 handled; 2 replaced by 3; 3 replaced by 4 during the one-second wait.
        self.assertEqual(handled, ["1Z", "4Z"])
        self.assertEqual(len(sleeps), 1)
        self.assertTrue(0.5 < sleeps[0] <= 1.0, sleeps)
        self.assertEqual(peers.read_cache(PEER_ID)["sessions"], [])

    def test_rejected_and_oversized_lines_are_paced_too(self):
        from agentboard import peer_sync
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        sleeps = []
        sync = peer_sync.PeerSync(spawner=lambda p, a: None, wall=lambda: NOW,
                                  ssh_argv=lambda p: ["ssh"], line_sleep=sleeps.append)
        sync.reload(force=True)
        link = sync.links[PEER_ID]
        box = peer_sync._Latest(keep_all=True)
        for item in (peer_sync.TOO_LARGE, peer_sync.TOO_LARGE, b"not json", peer_sync.TOO_LARGE):
            box.put(item)
        box.close()
        sync._handle(link, box, link.generation)
        self.assertEqual(len(sleeps), 3)

    def test_reader_keeps_only_the_newest_line_of_a_backlog(self):
        from agentboard import peer_sync
        box = peer_sync._Latest()
        oversized = b"x" * (peers.MAX_LINE_BYTES + 10)
        proc = FakeProc(b"\n".join([export_line()] * 50 + [oversized, b"last"]) + b"\n")
        sync = peer_sync.PeerSync(spawner=lambda p, a: None, wall=lambda: NOW, ssh_argv=lambda p: [])
        sync._read(peer_sync.Link({"id": PEER_ID}), proc, box)
        self.assertEqual(box.take(), b"last")
        self.assertIsNone(box.take())
        self.assertEqual(box.replaced, 51)

    def test_a_superseded_connection_writes_nothing(self):
        from agentboard import peer_sync
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        sync = peer_sync.PeerSync(spawner=lambda p, a: None, wall=lambda: NOW,
                                  ssh_argv=lambda p: ["ssh"], min_line_secs=0)
        sync.reload(force=True)
        link = sync.links[PEER_ID]
        old = link.generation
        link.generation += 1  # what _reap and _start do
        sync.handle_line(link, export_line(), old)
        self.assertIsNone(peers.read_cache(PEER_ID))
        box = peer_sync._Latest(keep_all=True)
        box.put(export_line())
        box.close()
        sync._handle(link, box, old)
        self.assertIsNone(peers.read_cache(PEER_ID))
        sync.handle_line(link, export_line(), link.generation)
        self.assertEqual(peers.read_cache(PEER_ID)["status"], "online")

    def test_serve_wait_does_not_spin_on_a_flooded_stdin(self):
        from agentboard import peer_gate
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        os.write(w, b"x" * 10000)
        slept = []
        with open(r, "rb", closefd=False) as stdin:
            self.assertFalse(peer_gate._stdin_closed(stdin, 1.0, sleep=slept.append))
        self.assertEqual(len(slept), 1)
        self.assertGreater(slept[0], 0.5)

    # (d) an open attach or resume ends when the peer goes
    def _gate_setup(self):
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        from agentboard import peer_gate
        return peer_gate

    def test_open_session_ends_when_the_peer_is_removed(self):
        gate = self._gate_setup()
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: child.poll() is None and child.kill())
        checks = []

        def allowed():
            checks.append(1)
            if len(checks) == 2:
                peers.remove_peer(PEER_ID)
            return gate.open_allowed(PEER_ID)

        rc = gate.supervise(PEER_ID, ["unused"], allowed=allowed, spawn=lambda argv: child,
                            poll_secs=0.05)
        self.assertEqual(rc, gate.EXIT_REFUSED)
        self.assertIsNotNone(child.poll())
        self.assertEqual(len(checks), 2)

    def test_open_session_ends_when_opening_is_turned_off(self):
        gate = self._gate_setup()
        self.assertTrue(gate.open_allowed(PEER_ID))
        # The real path without a terminal: own session, signals to all of it.
        script = "import subprocess, time; subprocess.Popen(['sleep', '60']); time.sleep(60)"
        flipped = []

        def allowed():
            flipped.append(1)
            if len(flipped) == 2:  # the first call is the check before starting
                peers.set_peer(PEER_ID, allow_open=False, bin_path="/x/agentboard")
            return gate.open_allowed(PEER_ID)

        started = []
        real_popen = subprocess.Popen

        def spawn_recording(argv, **kwargs):
            if argv[0] == "/bin/ps":  # the session walk
                return real_popen(argv, **kwargs)
            self.assertEqual(kwargs, {"start_new_session": True})
            proc = real_popen(argv, **kwargs)
            started.append(proc)
            return proc

        with mock.patch.object(gate.subprocess, "Popen", side_effect=spawn_recording):
            rc = gate.supervise(PEER_ID, [sys.executable, "-c", script], allowed=allowed,
                                poll_secs=0.2)
        self.assertEqual(rc, gate.EXIT_REFUSED)
        [proc] = started
        self.assertIsNotNone(proc.poll())
        self.assertEqual(gate._session_members(proc.pid), set())  # the grandchild went too

    def test_ending_a_session_kills_group_members_that_ignore_sighup(self):
        gate = self._gate_setup()
        # The child starts a member that ignores SIGHUP and SIGTERM (nohup and
        # worse), then the child itself goes on SIGHUP.
        script = ("import signal, subprocess, sys, time\n"
                  "subprocess.Popen([sys.executable, '-c', 'import signal, time; "
                  "signal.signal(signal.SIGHUP, signal.SIG_IGN); "
                  "signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'])\n"
                  "time.sleep(0.3)\nprint('ready', flush=True)\ntime.sleep(60)\n")
        child = subprocess.Popen([sys.executable, "-c", script], start_new_session=True,
                                 stdout=subprocess.PIPE)
        self.addCleanup(lambda: (child.stdout.close(), _killpg_quietly(child.pid)))
        self.assertEqual(child.stdout.readline().strip(), b"ready")
        self.assertTrue(gate._end_child(child, True, wait_secs=0.5))
        self.assertIsNotNone(child.poll())
        self.assertEqual(gate._session_members(child.pid), set())

    def test_open_is_checked_before_the_child_starts(self):
        gate = self._gate_setup()
        spawned = []
        rc = gate.supervise(PEER_ID, ["unused"], allowed=lambda: False,
                            spawn=lambda argv: spawned.append(argv))
        self.assertEqual(rc, gate.EXIT_REFUSED)
        self.assertEqual(spawned, [])

    def test_pairing_again_with_new_keys_ends_what_the_old_key_opened(self):
        gate = self._gate_setup()
        old_key = peers.find_peer(peers.load_config(), PEER_ID)["public_key"]
        self.assertTrue(gate.open_allowed(PEER_ID, public_key=old_key))
        peers.add_peer(make_code(key=fake_key(9)), bin_path="/x/agentboard")
        self.assertTrue(gate.open_allowed(PEER_ID))
        self.assertFalse(gate.open_allowed(PEER_ID, public_key=old_key))
        # The default launch run() picks passes the key the session started with.
        seen = {}
        with mock.patch.object(gate, "supervise",
                               side_effect=lambda pid, argv, **kw: seen.update(kw) or 0):
            gate._default_launch(PEER_ID, ["x"], public_key=old_key)
        self.assertFalse(seen["allowed"]())

    def test_serve_ends_when_the_peer_is_paired_again_with_new_keys(self):
        import io
        from agentboard import peer_gate
        self._gate_setup()
        insert_session(self.conn, session_id="s1")
        peer = peers.find_peer(peers.load_config(), PEER_ID)
        steps = []

        def wait():
            steps.append(1)
            if len(steps) == 1:
                peers.add_peer(make_code(key=fake_key(9)), bin_path="/x/agentboard")
            return len(steps) > 5

        out = io.StringIO()
        self.assertEqual(peer_gate.serve(peer, out=out, wait=wait,
                                         detect=lambda config: None), 0)
        self.assertEqual(len(out.getvalue().splitlines()), 1)
        self.assertEqual(len(steps), 1)

    def test_open_session_returns_the_childs_exit_code(self):
        gate = self._gate_setup()
        rc = gate.supervise(PEER_ID, [sys.executable, "-c", "raise SystemExit(7)"],
                            allowed=lambda: True, poll_secs=0.05)
        self.assertEqual(rc, 7)

    def test_attach_runs_tmux_under_the_supervisor(self):
        gate = self._gate_setup()
        insert_session(self.conn, session_id="t1", tmux_socket="/tmp/sock", tmux_pane="%1")
        launched = []
        from agentboard import cli
        with mock.patch.object(cli, "_tmux_binary", return_value="/usr/bin/tmux"), \
                mock.patch.object(cli, "_run_tmux", return_value=object()), \
                mock.patch.object(cli, "_parse_tmux_display", return_value=("$1", "main", "@1")):
            rc = gate.run(PEER_ID, command="attach claude t1",
                          launch=lambda peer_id, argv: launched.append((peer_id, argv)) or 0,
                          entry_for=lambda t, s: {"alive": True, "tmux": True})
        self.assertEqual(rc, 0)
        # -u: no LANG/LC_* arrives over ssh -F none, so tmux is told UTF-8.
        self.assertEqual(launched, [(PEER_ID, ["/usr/bin/tmux", "-u", "-S", "/tmp/sock",
                                               "attach-session", "-t", "$1"])])


def require_pq_kex(test):
    """Skip unless /usr/bin/ssh has the key exchange ssh_argv pins."""
    if not os.access("/usr/bin/ssh", os.X_OK):
        test.skipTest("no /usr/bin/ssh")
    result = subprocess.run(["/usr/bin/ssh", "-Q", "kex"], capture_output=True, text=True, timeout=10)
    if peers.PQ_KEX not in result.stdout.split():
        test.skipTest(f"/usr/bin/ssh has no {peers.PQ_KEX}")


class LoopbackSshd:
    """A throwaway sshd on a free loopback port, with its own host keys and
    an AuthorizedKeysFile inside the test's temp HOME. The forced command is
    a stub gate in a folder with a space. Skips the test when sshd can't run
    here, and stops the server afterwards."""

    def __init__(self, test, host_key_types=("ed25519",), config=""):
        require_pq_kex(test)
        self.test, self.config = test, config
        if not os.access("/usr/sbin/sshd", os.X_OK):
            test.skipTest("no sshd")
        self.work = test.tmp_path / "sshd work"
        self.work.mkdir(exist_ok=True)
        self.log = self.work / "log"
        self.host_keys = {kind: self.keygen(f"host key {kind}", kind) for kind in host_key_types}
        self.stub = self.work / "gate bin" / "agentboard"
        self.stub.parent.mkdir(exist_ok=True)
        # With --help it answers as a gate that knows the `pq` word.
        self.stub.write_text('#!/bin/sh\n'
                             'case "$*" in *--help) echo "peer-gate [-h] peer_id [{pq}]"; exit 0;; esac\n'
                             'echo "gate-ok $* $SSH_ORIGINAL_COMMAND home=$HOME"\n')
        self.stub.chmod(0o755)
        self.port = None

    def keygen(self, name, kind):
        """Path of a new private key."""
        path = self.work / name
        subprocess.run(["/usr/bin/ssh-keygen", "-q", "-t", kind, "-N", "", "-f", str(path)],
                       check=True, timeout=20)
        return path

    @staticmethod
    def public(path) -> str:
        return " ".join(Path(f"{path}.pub").read_text().split()[:2])

    def pair(self):
        """Pair with this server by a v1 code. This Mac's own key stands in
        for the peer's: it is authorized under the peer's id."""
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(key=peers.ensure_keypair(), host="127.0.0.1", user=_login(),
                                 host_key=self.public(self.host_keys["ed25519"])),
                       bin_path=str(self.stub), allow_open=False)

    def start(self):
        import socket
        import time
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        config = self.work / "sshd_config"
        keys = "".join(f'HostKey "{path}"\n' for path in self.host_keys.values())
        config.write_text(
            f"{self.config}\nPort {self.port}\nListenAddress 127.0.0.1\n{keys}"
            f"AuthorizedKeysFile \"{peers.authorized_keys_path()}\"\nPidFile none\n"
            "UsePAM no\nStrictModes no\nPasswordAuthentication no\nLogLevel VERBOSE\n"
            "KbdInteractiveAuthentication no\nPermitUserEnvironment no\n"
            # The session gets the temp HOME, so the login shell reads the
            # fake home's (absent) startup files, never the developer's.
            f"SetEnv \"HOME={self.test.fake_home}\" \"ZDOTDIR={self.test.fake_home}\"\n")
        server = subprocess.Popen(["/usr/sbin/sshd", "-f", str(config), "-D", "-E", str(self.log)],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.test.addCleanup(lambda: (server.poll() is None and server.kill(), server.wait()))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if server.poll() is not None:
                self.test.skipTest("sshd would not start here")
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.05)
        self.test.skipTest("sshd did not listen")

    def call(self, command="serve", peer=None, **kwargs):
        """One ssh call with peer_cli.ssh_argv's own argv."""
        from agentboard import peer_cli
        peer = peer or peers.find_peer(peers.load_config(), PEER_ID)
        argv = peer_cli.ssh_argv(peer, command, **kwargs)
        argv[1:1] = ["-p", str(self.port)]
        return subprocess.run(argv, capture_output=True, text=True, timeout=20,
                              env={"HOME": str(self.test.fake_home), "PATH": "/usr/bin:/bin"})

    def accepted(self) -> list:
        """The key-type word of each login in the sshd log."""
        import re
        return re.findall(r"Accepted publickey for .* ssh2: (\S+) SHA256:", self.log.read_text())


class KexPinTests(AgentBoardTestCase):
    """Every call uses the post-quantum key exchange or fails with a message
    that says so."""

    def test_one_exact_key_exchange_and_the_log_level_per_tty(self):
        from agentboard import peer_cli
        fake_ssh_files()
        for tty, level in ((False, "INFO"), (True, "ERROR")):
            argv = peer_cli.ssh_argv({"id": PEER_ID, "user": "someone", "host": "mini.local"},
                                     "serve", tty=tty)
            options = [argv[i + 1] for i, a in enumerate(argv) if a == "-o"]
            self.assertEqual([o for o in options if o.startswith("KexAlgorithms")],
                             ["KexAlgorithms=mlkem768x25519-sha256"])
            self.assertEqual([o for o in options if o.startswith("LogLevel")], [f"LogLevel={level}"])

    def test_a_stock_sshd_negotiates_it_and_stderr_stays_empty(self):
        stock = "/etc/ssh/crypto.conf"
        sshd = LoopbackSshd(self, config=f"Include {stock}" if os.path.exists(stock) else "")
        sshd.pair()
        sshd.start()
        result = sshd.call()
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        self.assertTrue(result.stdout.startswith("gate-ok "))

    def test_a_classical_only_sshd_is_refused_and_named(self):
        from agentboard import peer_sync
        sshd = LoopbackSshd(self, config="KexAlgorithms curve25519-sha256")
        sshd.pair()
        sshd.start()
        result = sshd.call()
        self.assertEqual(result.returncode, 255)
        message, kind = peer_sync._friendly_error(result.stderr)
        self.assertEqual(kind, "kex")
        self.assertIn("post-quantum key exchange", message)


class SshPathTests(AgentBoardTestCase):
    """ssh_argv with the data directory's space in it, as on a default install
    (~/Library/Application Support/AgentBoard), checked by ssh itself."""

    PEER = {"id": PEER_ID, "user": "someone", "host": "mini.local"}

    def setUp(self):
        super().setUp()
        self.assertIn(" ", str(self.agentboard_home))
        from agentboard import peer_cli
        self.peer_cli = peer_cli

    def ssh_g(self, argv):
        """ssh -G: the effective options for argv, no connection made."""
        require_pq_kex(self)
        argv = list(argv)
        argv.insert(1, "-G")
        result = subprocess.run(argv[:-1], capture_output=True, text=True, timeout=10,
                                env={"HOME": str(self.fake_home), "PATH": "/usr/bin:/bin"})
        self.assertEqual(result.returncode, 0, result.stderr)
        options = {}
        for line in result.stdout.splitlines():
            name, _, value = line.partition(" ")
            options.setdefault(name, []).append(value)
        return options

    def test_paths_reach_ssh_whole_and_only_agentboards_key_is_offered(self):
        fake_ssh_files()
        # Personal keys ssh would fall back to if AgentBoard's went missing.
        (self.fake_home / ".ssh").mkdir()
        (self.fake_home / ".ssh" / "id_ed25519").write_text("personal\n")
        argv = self.peer_cli.ssh_argv(self.PEER, "serve")
        options = self.ssh_g(argv)
        self.assertEqual(options["userknownhostsfile"], [str(peers.known_hosts_path())])
        self.assertEqual(options["identityfile"], [str(peers.key_path())])
        # The key going away after the argv was built still offers no other.
        peers.key_path().unlink()
        self.assertEqual(self.ssh_g(argv)["identityfile"], [str(peers.key_path())])

    def test_a_percent_is_doubled_and_a_quote_refused(self):
        self.assertEqual(self.peer_cli._ssh_path_option("UserKnownHostsFile", "/a b/%h"),
                         'UserKnownHostsFile="/a b/%%h"')
        for bad in ('/a"b', "/a\nb"):
            with self.subTest(path=bad):
                with self.assertRaises(self.peer_cli.PeerUnavailable):
                    self.peer_cli._ssh_path_option("IdentityFile", bad)

    def test_a_missing_key_or_known_hosts_refuses_to_run_ssh(self):
        fake_ssh_files()
        for path in (peers.key_path(), peers.known_hosts_path()):
            with self.subTest(missing=path.name):
                path.unlink()
                with self.assertRaises(self.peer_cli.PeerUnavailable):
                    self.peer_cli.ssh_argv(self.PEER, "serve")
                fake_ssh_files()

    def test_sync_and_mark_report_a_missing_key_without_running_ssh(self):
        import argparse
        from agentboard import cli, peer_sync
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        spawned = []
        sync = peer_sync.PeerSync(spawner=lambda p, a: spawned.append(a), wall=lambda: NOW)
        sync.tick()
        self.assertEqual(spawned, [])
        self.assertIn("ssh key is missing", peers.read_cache(PEER_ID)["error"])
        now = datetime.now(timezone.utc)
        peers.write_cache(PEER_ID, {"peer_id": PEER_ID, "status": "online",
                                    "received_at": peers.now_iso(now), "last_seen_at": peers.now_iso(now),
                                    "sessions": [{"tool": "claude", "session_id": "r1",
                                                  "state": "running", "remote_open": "tmux"}]})
        ran = []
        args = argparse.Namespace(tool="claude", session_id="r1", machine=PEER_ID,
                                  action="done", hours=None, note=None, print=False)
        self.assertEqual(cli.cmd_mark(args, run=lambda argv, **kw: ran.append(argv)),
                         peers.EXIT_PEER_UNAVAILABLE)
        self.assertEqual(cli.cmd_focus(args, run_osascript=lambda argv, **kw: ran.append(argv)),
                         peers.EXIT_PEER_UNAVAILABLE)
        self.assertEqual(ran, [])

    def test_a_real_loopback_sshd_accepts_the_pinned_key_under_a_spaced_path(self):
        """The forced command is a stub gate in a folder with a space."""
        sshd = LoopbackSshd(self)
        sshd.pair()
        sshd.start()
        result = sshd.call()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, f"gate-ok peer-gate {PEER_ID} serve home={self.fake_home}\n")


class ThirdPassTests(AgentBoardTestCase):
    """Follow-ups from the third security review of the peer-sync PR."""

    NEW_ID = "77777777-8888-4999-aaaa-bbbbbbbbbbbb"

    def ak(self) -> Path:
        return self.fake_home / ".ssh" / "authorized_keys"

    def marked(self):
        return [l for l in self.ak().read_bytes().splitlines() if b"agentboard-peer:" in l]

    def test_same_key_under_a_new_id_replaces_the_old_entry(self):
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        peers.write_cache(PEER_ID, {"peer_id": PEER_ID, "status": "online", "sessions": []})
        # The same Mac (same key) comes back with a new id.
        peers.add_peer(make_code(id=self.NEW_ID), bin_path="/x/agentboard")
        config = peers.load_config()
        self.assertEqual([p["id"] for p in peers.configured_peers(config)], [self.NEW_ID])
        [line] = self.marked()
        self.assertTrue(line.endswith(("agentboard-peer:" + self.NEW_ID).encode()))
        self.assertFalse(peers.cache_path(PEER_ID).exists())
        # Turning opening off on the new entry now takes effect: no line
        # with that key keeps a pty.
        peers.set_peer(self.NEW_ID, allow_open=False, bin_path="/x/agentboard")
        [line] = self.marked()
        self.assertTrue(line.startswith(b"restrict,command="))
        self.assertEqual(peers.authorized_ids(), {self.NEW_ID})

    def test_authorize_drops_another_ids_line_with_the_same_key(self):
        peers.authorize(PEER_ID, fake_key(1), True, bin_path="/x/agentboard")
        peers.authorize(OTHER_ID, fake_key(3), True, bin_path="/x/agentboard")
        peers.authorize(self.NEW_ID, fake_key(1), False, bin_path="/x/agentboard")
        self.assertEqual(peers.authorized_ids(), {OTHER_ID, self.NEW_ID})
        self.assertEqual(sum(fake_key(1).encode() in l for l in self.marked()), 1)

    def test_a_failed_config_write_takes_the_new_line_back_out(self):
        peers.ensure_machine(run=no_scutil)
        self.ak().parent.mkdir(mode=0o700)
        self.ak().write_bytes(b"ssh-ed25519 AAAAother me@laptop\n")
        before = self.ak().read_bytes()
        peers.config_file().write_text("{not json")
        with self.assertRaises(peers.MalformedConfigError):
            peers.add_peer(make_code(), bin_path="/x/agentboard")
        self.assertEqual(self.ak().read_bytes(), before)
        peers.config_file().unlink()
        with mock.patch.object(peers, "update_config", side_effect=PermissionError(13, "denied")):
            with self.assertRaises(peers.PeerError):
                peers.add_peer(make_code(), bin_path="/x/agentboard")
        self.assertEqual(self.ak().read_bytes(), before)

    def test_a_failed_re_pair_puts_the_previous_line_back(self):
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        peers.set_peer(PEER_ID, allow_open=False, bin_path="/x/agentboard")
        before = self.ak().read_bytes()
        with mock.patch.object(peers, "update_config", side_effect=OSError(30, "read-only")):
            with self.assertRaises(peers.PeerError):
                peers.add_peer(make_code(), bin_path="/x/agentboard")
        self.assertEqual(sorted(self.ak().read_bytes().splitlines()), sorted(before.splitlines()))
        self.assertTrue(self.marked()[0].startswith(b"restrict,command="))

    def test_remove_all_does_not_create_ssh_dir(self):
        ssh_dir = self.fake_home / ".ssh"
        self.assertFalse(ssh_dir.exists())
        self.assertEqual(peers.remove_peer(None), 0)
        self.assertEqual(peers.deauthorize(None, dry_run=True), 0)
        self.assertFalse(ssh_dir.exists())

    def test_a_never_reached_mac_reads_never_not_expired(self):
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        # What peer-sync writes on the first failed connection.
        peers.write_cache(PEER_ID, {"peer_id": PEER_ID, "status": "offline",
                                    "error": "this Mac is not authorized there"})
        _entries, [peer] = peers.remote_entries(peers.load_config(), datetime.now(timezone.utc))
        self.assertEqual(peer["status"], "never")
        self.assertEqual(peer["error"], "this Mac is not authorized there")

    def test_ssh_path_spellings_ssh_rewrites_are_refused(self):
        from agentboard import peer_cli
        for bad in ("/a\\\\b", "/a\\b", "/x/${HOME}/y"):
            with self.subTest(path=bad):
                with self.assertRaises(peer_cli.PeerUnavailable):
                    peer_cli._ssh_path_option("UserKnownHostsFile", bad)
        self.assertEqual(peer_cli._ssh_path_option("IdentityFile", "/a b/$HOME/~"),
                         'IdentityFile="/a b/$HOME/~"')


class _OuterTerminal:
    """A pty standing in for the ssh session's terminal; a thread drains
    what the gate writes to it."""

    def __init__(self, test):
        import pty
        import threading
        self.master, self.slave = pty.openpty()
        self.output = bytearray()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._drain, daemon=True)
        self._thread.start()
        test.addCleanup(self.close)

    def _drain(self):
        import select
        while not self._stop.is_set():
            ready, _, _ = select.select([self.master], [], [], 0.05)
            if ready:
                try:
                    data = os.read(self.master, 4096)
                except OSError:
                    return
                if not data:
                    return
                self.output += data

    def type(self, data):
        os.write(self.master, data)

    def close(self):
        self._stop.set()
        self._thread.join(2)
        for fd in (self.master, self.slave):
            try:
                os.close(fd)
            except OSError:
                pass


def _ignoring_grandchild(pid_file, how):
    """Python source for a child that starts a grandchild ignoring SIGHUP and
    SIGTERM, outside the child's process group (`how`: process_group=0, as
    job control does, or start_new_session=True, as setsid does), writes
    the grandchild's pid to `pid_file`, then sleeps."""
    grandchild = ("import signal, time; signal.signal(signal.SIGHUP, signal.SIG_IGN); "
                  "signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)")
    return (f"import subprocess, sys, time\n"
            f"p = subprocess.Popen([sys.executable, '-c', {grandchild!r}], {how})\n"
            f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
            f"time.sleep(60)\n")


class FourthPassTests(AgentBoardTestCase):
    def setUp(self):
        super().setUp()
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        from agentboard import peer_gate
        self.gate = peer_gate
        # forkpty warns in a threaded process; the gate has no threads, only
        # these tests do (the terminal's drain thread).
        import warnings
        self.enterContext(warnings.catch_warnings())
        warnings.filterwarnings("ignore", "This process .* is multi-threaded",
                                DeprecationWarning)
        self.pid_file = Path(self.agentboard_home) / "grandchild pid"

    def _grandchild(self):
        pid = int(self.pid_file.read_text())
        self.addCleanup(lambda: _kill_quietly(pid))
        return pid

    def _gone(self, pid, secs=5.0):
        import time
        deadline = time.monotonic() + secs
        while time.monotonic() < deadline:
            table = self.gate._process_table()
            if table is not None and pid not in table:
                return True
            time.sleep(0.05)
        return False

    def _flip_when_started(self, change):
        """allowed(): True until the grandchild's pid is written, then
        `change()` once and the real check."""
        state = {"changed": False}

        def allowed():
            if not state["changed"] and self.pid_file.exists() and self.pid_file.read_text():
                state["changed"] = True
                change()
            return self.gate.open_allowed(PEER_ID)
        return allowed

    def test_a_job_control_group_on_the_pty_ends_when_opening_goes_off(self):
        term = _OuterTerminal(self)
        script = _ignoring_grandchild(self.pid_file, "process_group=0")
        allowed = self._flip_when_started(
            lambda: peers.set_peer(PEER_ID, allow_open=False, bin_path="/x/agentboard"))
        rc = self.gate.supervise(PEER_ID, [sys.executable, "-c", script], allowed=allowed,
                                 poll_secs=0.1, tty_fd=term.slave, out_fd=term.slave)
        self.assertEqual(rc, self.gate.EXIT_REFUSED)
        self.assertTrue(self._gone(self._grandchild()))

    def test_bash_job_control_resume_ends_when_the_peer_is_removed(self):
        import shlex
        term = _OuterTerminal(self)
        # bash -i gives the shell job control: the command, not exec'd (a
        # second command follows), runs in a process group of its own.
        script = _ignoring_grandchild(self.pid_file, "process_group=0")
        command = f"{shlex.quote(sys.executable)} -c {shlex.quote(script)}; echo after"
        allowed = self._flip_when_started(lambda: peers.remove_peer(PEER_ID))
        env = {"PATH": "/usr/bin:/bin", "HOME": os.environ["HOME"], "TERM": "dumb",
               "AGENTBOARD_HOME": os.environ["AGENTBOARD_HOME"]}
        with mock.patch.dict(os.environ, env, clear=True):
            rc = self.gate.supervise(
                PEER_ID, ["/bin/bash", "--noprofile", "--norc", "-i", "-c", command],
                allowed=allowed, poll_secs=0.1, tty_fd=term.slave, out_fd=term.slave)
        self.assertEqual(rc, self.gate.EXIT_REFUSED)
        self.assertTrue(self._gone(self._grandchild()))

    def test_a_setsid_descendant_without_a_terminal_ends_too(self):
        script = _ignoring_grandchild(self.pid_file, "start_new_session=True")
        allowed = self._flip_when_started(
            lambda: peers.set_peer(PEER_ID, allow_open=False, bin_path="/x/agentboard"))
        rc = self.gate.supervise(PEER_ID, [sys.executable, "-c", script], allowed=allowed,
                                 poll_secs=0.1)
        self.assertEqual(rc, self.gate.EXIT_REFUSED)
        self.assertTrue(self._gone(self._grandchild()))

    def test_what_a_child_leaves_behind_ends_when_it_exits(self):
        term = _OuterTerminal(self)
        script = _ignoring_grandchild(self.pid_file, "process_group=0").replace(
            "time.sleep(60)\n", "raise SystemExit(3)\n")
        rc = self.gate.supervise(PEER_ID, [sys.executable, "-c", script],
                                 allowed=lambda: True, poll_secs=0.1,
                                 tty_fd=term.slave, out_fd=term.slave)
        self.assertEqual(rc, 3)
        self.assertTrue(self._gone(self._grandchild()))

    def test_a_suspended_child_is_continued_not_left_frozen(self):
        import time
        term = _OuterTerminal(self)
        script = ("import os, signal\nos.kill(os.getpid(), signal.SIGTSTP)\n"
                  "print('resumed', flush=True)\nraise SystemExit(5)\n")
        started = time.monotonic()
        rc = self.gate.supervise(PEER_ID, [sys.executable, "-c", script],
                                 allowed=lambda: True, poll_secs=0.1,
                                 tty_fd=term.slave, out_fd=term.slave)
        self.assertEqual(rc, 5)
        self.assertLess(time.monotonic() - started, 5)
        time.sleep(0.2)
        self.assertIn(b"resumed", bytes(term.output))

    def test_the_relay_carries_keys_in_and_output_out(self):
        import time
        term = _OuterTerminal(self)
        script = "import sys\nline = sys.stdin.readline()\nprint('got:' + line.strip().upper())\n"
        term.type(b"hello\r")
        rc = self.gate.supervise(PEER_ID, [sys.executable, "-c", script],
                                 allowed=lambda: True, poll_secs=0.1,
                                 tty_fd=term.slave, out_fd=term.slave)
        self.assertEqual(rc, 0)
        time.sleep(0.2)
        self.assertIn(b"got:HELLO", bytes(term.output))


class PairingNitTests(AgentBoardTestCase):
    """Fourth pass: a copied identity, what a re-pair keeps, a removed Mac's cache."""

    def setUp(self):
        super().setUp()
        self.local = peers.ensure_machine(run=no_scutil)
        self.host_key_file = Path(self.agentboard_home) / "host key.pub"

    def _with_host_key(self, key):
        self.host_key_file.write_text(key + " root@host\n")
        return self.host_key_file

    def _dry_run(self, code):
        import contextlib
        import io
        import argparse
        from agentboard import peer_cli
        out = io.StringIO()
        args = argparse.Namespace(peers_command="add", code=code, dry_run=True,
                                  host=None, name=None, allow_open=None)
        with contextlib.redirect_stdout(out):
            self.assertEqual(peer_cli.cmd_peers(args), 0)
        return json.loads(out.getvalue())

    def test_a_code_with_this_macs_id_and_another_host_key_is_a_copied_identity(self):
        code = make_code(id=self.local["id"], host_key=fake_key(2))
        with self.assertRaises(peers.PeerError) as caught:
            peers.add_peer(code, bin_path="/x/agentboard",
                           host_key_path=self._with_host_key(fake_key(3)))
        message = str(caught.exception)
        self.assertIn("copied from this one", message)
        self.assertIn("Migration Assistant", message)
        self.assertIn("machine.json", message)
        self.assertEqual(peers.authorized_ids(), set())
        # This Mac's own code (same host key) keeps its own message.
        with self.assertRaises(peers.PeerError) as caught:
            peers.add_peer(code, bin_path="/x/agentboard",
                           host_key_path=self._with_host_key(fake_key(2)))
        self.assertIn("own pairing code", str(caught.exception))

    def test_the_dry_run_names_a_copied_identity(self):
        code = make_code(id=self.local["id"], host_key=fake_key(2))
        with mock.patch.object(peers, "read_host_key", return_value=fake_key(3)):
            preview = self._dry_run(code)
        self.assertEqual((preview["own"], preview["copied_identity"]), (False, True))
        self.assertEqual(preview["error"], peers.COPIED_IDENTITY_ERROR)
        with mock.patch.object(peers, "read_host_key", return_value=fake_key(2)):
            preview = self._dry_run(code)
        self.assertEqual((preview["own"], preview["copied_identity"]), (True, False))

    def test_pairing_again_keeps_allow_open_and_host(self):
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        peers.set_peer(PEER_ID, allow_open=False, host="mini.vpn.example", bin_path="/x/agentboard")
        preview = self._dry_run(make_code())
        self.assertEqual(preview["replaces"], {"id": PEER_ID, "name": "Mini",
                                               "host": "mini.vpn.example", "allow_open": False})
        peer = peers.add_peer(make_code(), bin_path="/x/agentboard")
        self.assertEqual((peer["allow_open"], peer["host"]), (False, "mini.vpn.example"))
        line = [l for l in peers.authorized_keys_path().read_text().splitlines() if PEER_ID in l]
        self.assertEqual(len(line), 1)
        self.assertNotIn("pty", line[0])
        # An explicit switch still wins.
        self.assertTrue(peers.add_peer(make_code(), allow_open=True, bin_path="/x/agentboard")["allow_open"])

    def test_a_key_paired_under_another_id_is_named_and_keeps_its_switch(self):
        peers.add_peer(make_code(id=OTHER_ID, name="Old Mini"), bin_path="/x/agentboard")
        peers.set_peer(OTHER_ID, allow_open=False, bin_path="/x/agentboard")
        preview = self._dry_run(make_code())
        self.assertTrue(preview["known"])
        self.assertEqual((preview["replaces"]["id"], preview["replaces"]["name"],
                          preview["replaces"]["allow_open"]), (OTHER_ID, "Old Mini", False))
        peer = peers.add_peer(make_code(), bin_path="/x/agentboard")
        self.assertFalse(peer["allow_open"])
        self.assertEqual([p["id"] for p in peers.configured_peers(peers.load_config())], [PEER_ID])

    def test_a_new_mac_starts_with_opening_allowed(self):
        preview = self._dry_run(make_code())
        self.assertEqual((preview["known"], preview["replaces"], preview["error"]), (False, None, None))
        self.assertTrue(peers.add_peer(make_code(), bin_path="/x/agentboard")["allow_open"])

    def _sync(self):
        from agentboard import peer_sync
        sync = peer_sync.PeerSync(spawner=lambda p, a: None, wall=lambda: NOW,
                                  ssh_argv=lambda p: ["ssh"], min_line_secs=0)
        sync.reload(force=True)
        return sync

    def test_a_removed_macs_cache_is_not_written_again(self):
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        sync = self._sync()
        link = sync.links[PEER_ID]
        peers.remove_peer(PEER_ID)
        # A line handled before the sync's next reload writes nothing.
        sync.handle_line(link, export_line())
        self.assertIsNone(peers.read_cache(PEER_ID))
        self.assertFalse(peers.cache_path(PEER_ID).exists())

    def test_reload_deletes_a_removed_macs_cache(self):
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        sync = self._sync()
        sync.handle_line(sync.links[PEER_ID], export_line())
        self.assertTrue(peers.cache_path(PEER_ID).exists())
        peers.remove_peer(PEER_ID)
        peers.write_cache(PEER_ID, {"peer_id": PEER_ID, "sessions": []})  # a late write
        sync.reload(force=True)
        self.assertFalse(peers.cache_path(PEER_ID).exists())
        self.assertNotIn(PEER_ID, sync.links)

    def test_a_replaced_ids_cache_is_not_written_again(self):
        peers.add_peer(make_code(id=OTHER_ID), bin_path="/x/agentboard")
        sync = self._sync()
        link = sync.links[OTHER_ID]
        peers.add_peer(make_code(), bin_path="/x/agentboard")  # same key, new id
        sync.handle_line(link, export_line(machine_id=OTHER_ID))
        self.assertFalse(peers.cache_path(OTHER_ID).exists())


def _killpg_quietly(pgid):
    import signal
    try:
        os.killpg(pgid, signal.SIGKILL)
    except OSError:
        pass


def _kill_quietly(pid):
    import signal
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def _login():
    import pwd
    return pwd.getpwuid(os.getuid()).pw_name


class RecordingRun:
    """Records argv; scutil fails, ifconfig and any VPN probe answer from
    canned text, ssh-keygen really runs (into the temp data directory)."""

    def __init__(self, ifconfig="", probe=None):
        self.calls, self.ifconfig, self.probe = [], ifconfig, probe

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        if os.path.basename(argv[0]) == "ssh-keygen":
            return subprocess.run(argv, **kwargs)
        if argv[0].endswith("ifconfig"):
            return subprocess.CompletedProcess(argv, 0, self.ifconfig, "")
        if argv[0].endswith("scutil") or self.probe is None:
            return subprocess.CompletedProcess(argv, 1, "", "")
        return subprocess.CompletedProcess(argv, 0, self.probe, "")

    def detection(self):
        return [c for c in self.calls if os.path.basename(c[0])
                not in ("ssh", "ssh-keygen", "ssh-keyscan", "scutil")]


TUNNEL_IFCONFIG = ("utun3: flags=8051<UP> mtu 1400\n\tinet 10.8.0.2 --> 10.8.0.1 netmask 0xffffff00\n"
                   "en0: flags=8863<UP> mtu 1500\n\tinet 192.168.1.20 netmask 0xffffff00\n")


class AdvertisedAddressTests(AgentBoardTestCase):
    def host_key(self):
        path = self.tmp_path / "host.pub"
        path.write_text(fake_key(9) + " root@mac\n")
        return path

    def test_list_payload_keeps_the_address_when_the_code_fails_and_detects_once(self):
        from agentboard import peer_cli
        run = RecordingRun(ifconfig=TUNNEL_IFCONFIG, probe='{"BackendState": "Stopped"}')
        with mock.patch("agentboard.peer_address.shutil.which", return_value="/x/tailscale"), \
                mock.patch.object(peers, "read_host_key", return_value=None):
            payload = peer_cli._list_payload(run=run, connect=lambda *a, **k: (_ for _ in ()).throw(OSError()))
        self.assertIsNone(payload["code"])
        self.assertIn("Remote Login", payload["code_error"])
        self.assertEqual(payload["address"]["source"], "auto")
        addresses = [c["address"] for c in payload["address_candidates"]]
        self.assertIn("10.8.0.2", addresses)
        self.assertIn("192.168.1.20", addresses)
        # A non-CGNAT tunnel address is offered but not chosen automatically.
        self.assertNotEqual(payload["address"]["address"], "10.8.0.2")
        self.assertEqual(payload["address_automatic"]["address"], payload["address"]["address"])
        detection = run.detection()
        self.assertEqual(sum(c[0].endswith("ifconfig") for c in detection), 1)
        self.assertEqual(sum(c[0] == "/x/tailscale" for c in detection), 1)

    def test_code_round_trip_carries_the_chosen_address(self):
        host_key = self.host_key()
        for address in ("mac.example.net", "192.0.2.10", "fd7a:115c:a1e0::1", "a" * 253):
            with self.subTest(address=address[:20]):
                peers.set_address(address)
                run = RecordingRun()
                built = peers.build_code(run=run, host_key_path=host_key)
                self.assertEqual(built["host"], address)
                self.assertEqual(peers.parse_code(built["code"])["host"], address)
                self.assertEqual(run.detection(), [])  # a chosen address detects nothing

    def test_invalid_stored_address_falls_back_to_automatic(self):
        run = RecordingRun()
        for value in ("-oProxyCommand=x", "", 5, "a b"):
            with self.subTest(value=value):
                chosen = peers.advertised_address({"peer_address": value}, run=run)
                self.assertEqual(chosen["source"], "auto")
        self.assertEqual(peers.advertised_address({"peer_address": "mini.vpn"}, run=run),
                         {"address": "mini.vpn", "source": "config", "kind": "custom"})

    def test_set_address_validates_and_none_clears(self):
        peers.set_address("  mac.vpn ")
        self.assertEqual(peers.load_config()["peer_address"], "mac.vpn")
        before = peers.config_file().read_text()
        for bad in ("-oProxyCommand=x", "", "   ", "a b", "x" * 254):
            with self.subTest(bad=bad[:20]):
                with self.assertRaises(peers.PeerError):
                    peers.set_address(bad)
                self.assertEqual(peers.config_file().read_text(), before)
        peers.set_address(None)
        self.assertNotIn("peer_address", peers.load_config())

    def test_pre_change_codes_still_parse(self):
        parsed = peers.parse_code(make_code())
        self.assertEqual(parsed["host"], "mini.local")

    def test_cli_set_self_address_list_and_dry_run(self):
        run = lambda *args: subprocess.run(cli_argv(self, *args), env=stub_env(self),
                                           capture_output=True, text=True, timeout=60)
        self.assertEqual(run("peers", "add", "--code", make_code()).returncode, 0)
        peers.set_peer(PEER_ID, host="mini.vpn")
        result = run("peers", "set-self", "--address", "192.0.2.10")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["address"],
                         {"address": "192.0.2.10", "source": "config", "kind": "custom"})
        # Existing pairings keep the address they saved.
        self.assertEqual(peers.find_peer(peers.load_config(), PEER_ID)["host"], "mini.vpn")
        listing = json.loads(run("peers", "list", "--json").stdout)
        self.assertEqual(listing["address"]["source"], "config")
        self.assertIsInstance(listing["address_candidates"], list)
        self.assertIn("address_automatic", listing)
        if listing["code"] is not None:
            self.assertEqual(listing["host"], "192.0.2.10")
        else:
            self.assertTrue(listing["code_error"])
        plain = run("peers", "list")
        self.assertIn("address 192.0.2.10 (set by you)", plain.stdout)
        result = run("peers", "set-self", "--address=-bad")
        self.assertEqual(result.returncode, 1)
        self.assertIn("invalid address", result.stderr)
        self.assertEqual(run("peers", "set-self", "--address", "x", "--auto-address").returncode, 2)
        result = run("peers", "set-self", "--auto-address")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["address"]["source"], "auto")
        self.assertNotIn("peer_address", peers.load_config())
        preview = json.loads(run("peers", "add", "--code", make_code(), "--dry-run").stdout)
        self.assertEqual(preview["current_host"], "mini.vpn")
        other = make_code(id=OTHER_ID, key=fake_key(5), host_key=fake_key(6))
        self.assertIsNone(json.loads(run("peers", "add", "--code", other, "--dry-run").stdout)["current_host"])

    def test_vnc_url_brackets_ipv6(self):
        from agentboard import peer_cli
        self.assertEqual(peer_cli.vnc_url("u", "mini.local"), "vnc://u@mini.local")
        self.assertEqual(peer_cli.vnc_url("u", "192.0.2.1"), "vnc://u@192.0.2.1")
        self.assertEqual(peer_cli.vnc_url("u", "fd7a::1"), "vnc://u@[fd7a::1]")
        self.assertEqual(peer_cli.vnc_url("u", "fe80::1%en0"), "vnc://u@[fe80::1%25en0]")


class ErrorKindTests(AgentBoardTestCase):
    def test_every_ssh_error_row_has_its_kind(self):
        from agentboard import peer_sync
        expected = {
            "Host key verification failed": "host_key",
            "REMOTE HOST IDENTIFICATION HAS CHANGED": "host_key",
            "Permission denied": "auth",
            "Could not resolve hostname": "address",
            "Connection refused": "remote_login",
            "Operation timed out": "unreachable",
            "Connection timed out": "unreachable",
            "No route to host": "unreachable",
            "refused:": "refused",
            "no matching key exchange method found": "kex",
            "Bad SSH2 KexAlgorithms": "kex",
            "no matching host key type found": "host_key",
        }
        self.assertEqual({needle: kind for needle, _m, kind in peer_sync._SSH_ERRORS}, expected)
        for needle, kind in expected.items():
            message, got = peer_sync._friendly_error(f"ssh: {needle} blah")
            self.assertEqual(got, kind)
            self.assertIn(kind, peers.ERROR_KINDS)
        self.assertEqual(peer_sync._friendly_error("ssh: Could not resolve hostname x"),
                         ("its address can't be found; change the address", "address"))
        self.assertEqual(peer_sync._friendly_error("something else"), ("something else", None))
        self.assertEqual(peer_sync._friendly_error(""), ("the connection closed", None))

    def test_a_server_banner_never_hides_the_error(self):
        """At LogLevel=INFO the other Mac's sshd Banner comes first."""
        from agentboard import peer_sync
        self.assertEqual(peer_sync._friendly_error(
            BANNER + "Connection to 127.0.0.1 closed by remote host.\n"),
            ("Connection to 127.0.0.1 closed by remote host.", None))
        _message, kind = peer_sync._friendly_error(
            BANNER + "Unable to negotiate with 192.0.2.1 port 22: no matching key exchange method "
            "found. Their offer: curve25519-sha256\n")
        self.assertEqual(kind, "kex")


class AddressSyncTests(AgentBoardTestCase):
    """error_kind and the advertised address through peer_sync and remote_entries."""

    def setUp(self):
        super().setUp()
        from agentboard import peer_sync
        self.sync_mod = peer_sync
        peers.ensure_machine(run=no_scutil)
        peers.add_peer(make_code(), bin_path="/x/agentboard")
        fake_ssh_files()
        self.clock = {"t": 0.0}
        self.spawned = []

    make_sync = SyncTests.make_sync
    settle = SyncTests.settle

    def listed(self):
        [item] = peers.remote_entries(peers.load_config(), NOW)[1]
        return item

    def test_error_kind_reaches_remote_entries_and_clears(self):
        sync = self.make_sync([FakeProc(stderr=b"ssh: Could not resolve hostname mini.local")])
        sync.tick()
        self.settle(sync)
        self.clock["t"] = 1
        sync.tick()
        self.assertEqual(peers.read_cache(PEER_ID)["error_kind"], "address")
        self.assertEqual(self.listed()["error_kind"], "address")
        sync._rejected(sync.links[PEER_ID], "not json")
        self.assertIsNone(peers.read_cache(PEER_ID)["error_kind"])
        self.assertIsNone(self.listed()["error_kind"])

    def test_an_unknown_error_kind_is_dropped(self):
        peers.write_cache(PEER_ID, {"peer_id": PEER_ID, "sessions": [], "error": "x", "error_kind": "evil"})
        self.assertIsNone(self.listed()["error_kind"])

    def test_export_carries_the_advertised_address(self):
        self.assertEqual(peers.build_export(None, "state", snapshot={"sessions": []},
                                            address="mac.vpn")["advertised_address"], "mac.vpn")
        self.assertNotIn("advertised_address", peers.build_export(None, "state", snapshot={"sessions": []}))
        self.assertNotIn("advertised_address", peers.build_export(None, "state", snapshot={"sessions": []},
                                                                  address="-bad"))

    def test_a_differing_valid_address_is_suggested_never_applied(self):
        lines = [export_line(advertised_address="mini.vpn")]
        sync = self.make_sync([FakeProc(b"\n".join(lines) + b"\n")])
        sync.tick()
        self.settle(sync)
        self.assertEqual(peers.read_cache(PEER_ID)["suggested_address"], "mini.vpn")
        self.assertEqual(self.listed()["suggested_address"], "mini.vpn")
        self.assertEqual(peers.find_peer(peers.load_config(), PEER_ID)["host"], "mini.local")
        # Dismiss hides that address, not the next one.
        peers.set_peer(PEER_ID, dismiss_address="mini.vpn")
        self.assertIsNone(self.listed()["suggested_address"])
        cache = peers.read_cache(PEER_ID)
        peers.write_cache(PEER_ID, {**cache, "suggested_address": "mini2.vpn"})
        self.assertEqual(self.listed()["suggested_address"], "mini2.vpn")
        # Using it (the app's explicit host edit) ends the suggestion.
        peers.set_peer(PEER_ID, host="mini2.vpn")
        self.assertIsNone(self.listed()["suggested_address"])
        # A cached suggestion differing only in case or a trailing dot is the same host.
        peers.write_cache(PEER_ID, {**cache, "suggested_address": "MINI2.vpn"})
        self.assertIsNone(self.listed()["suggested_address"])
        peers.write_cache(PEER_ID, {**cache, "suggested_address": "Mini.VPN"})
        self.assertIsNone(self.listed()["suggested_address"])
        self.assertTrue(peers.same_host("mini.local.", "Mini.local"))
        self.assertFalse(peers.same_host("mini.local", None))

    def test_an_equal_invalid_or_missing_address_is_not_suggested(self):
        for line in (export_line(advertised_address="mini.local"),
                     export_line(advertised_address="Mini.local"),  # case differs only
                     export_line(advertised_address="-oProxyCommand=x"),
                     export_line(advertised_address=["a"]),
                     export_line()):
            with self.subTest(line=line[-60:]):
                sync = self.make_sync([])
                sync.reload(force=True)
                sync.handle_line(sync.links[PEER_ID], line)
                self.assertIsNone(peers.read_cache(PEER_ID)["suggested_address"])
                self.assertIsNone(self.listed()["suggested_address"])
        self.assertIsNone(peers.validate_line(export_line(advertised_address=7))["advertised_address"])

    def test_dismiss_address_is_validated(self):
        with self.assertRaises(peers.PeerError):
            peers.set_peer(PEER_ID, dismiss_address="-x")
        peers.update_config(lambda d: d["peers"][0].__setitem__("dismissed_address", "-x"))
        self.assertIsNone(peers.find_peer(peers.load_config(), PEER_ID)["dismissed_address"])


if __name__ == "__main__":
    unittest.main()


# -- post-quantum keys ------------------------------------------------------------

def pq_key(seed: int, kind=None, body=1344) -> str:
    """A well-formed ssh-mldsa44-ed25519 public key (or one off by `kind` or
    `body`), built here so no test needs an OpenSSH that has the type."""
    import struct
    name = (kind or peers.PQ_KEY_TYPE).encode()
    blob = struct.pack(">I", len(name)) + name + struct.pack(">I", body) + bytes([seed]) * body
    return f"{peers.PQ_KEY_TYPE} {base64.b64encode(blob).decode()}"


GATE = "/x/agentboard"
V1_FINGERPRINT = "9460-82B0-8DFF-E248-8018-9099"


def done(argv, rc=0, out="", err=""):
    return subprocess.CompletedProcess(argv, rc, out, err)


class PqCase(AgentBoardTestCase):
    """A Mac whose ssh and sshd have the key type, and whose gate takes the
    `pq` word; both can be turned off."""

    def setUp(self):
        super().setUp()
        self.can(True)
        self.patch(peers, "gate_takes_pq", lambda argv, run=None: True)
        self.local = peers.ensure_machine(run=no_scutil)

    def can(self, capable, inbound="same"):
        self.patch(peers, "pq_capable", lambda run=None: capable)
        self.patch(peers, "inbound_capable",
                   lambda run=None: capable if inbound == "same" else inbound)

    @property
    def ak(self) -> Path:
        return self.fake_home / ".ssh" / "authorized_keys"

    def files(self):
        """The bytes of the three files that decide who is trusted."""
        return tuple(p.read_bytes() if p.exists() else None
                     for p in (peers.config_file(), self.ak, peers.known_hosts_path()))

    def entry(self, peer_id=PEER_ID):
        return peers.find_peer(peers.load_config(), peer_id)

    def edit(self, peer_id=PEER_ID, **fields):
        def mutate(data):
            for p in data["peers"]:
                if p["id"] == peer_id:
                    p.update(fields)
                    for name in [k for k, v in fields.items() if v is None]:
                        del p[name]
        peers.update_config(mutate)

    def add(self, **overrides):
        return peers.add_peer(make_code(**overrides), bin_path=GATE)

    def add_v2(self, **overrides):
        return self.add(**{"v": 2, "pq_key": pq_key(1), "pq_host_key": pq_key(2), **overrides})

    def add_other(self, **overrides):
        return self.add(**{"id": OTHER_ID, "name": "Studio", "key": fake_key(5),
                           "host_key": fake_key(6), **overrides})

    def lines(self, peer_id=PEER_ID):
        """[(key, `pq` word)] authorized for a Mac."""
        return peers.marked_keys(peer_id)

    def log(self) -> str:
        path = self.agentboard_home / "agentboard.log"
        return path.read_text() if path.exists() else ""


class PqKeyTests(PqCase):
    """Capability, key creation, validation, codes, which keys count, argv."""

    def setUp(self):
        self.real = {name: getattr(peers, name) for name in
                     ("pq_capable", "inbound_capable", "gate_takes_pq", "_pq_host_key_served")}
        super().setUp()

    # capability
    def test_capability_needs_the_exact_name_and_an_answer(self):
        probe = self.real["pq_capable"]
        answer = lambda out, rc=0: lambda argv, **kw: done(argv, rc, out)
        self.assertIs(probe(answer("ssh-ed25519\nssh-mldsa44-ed25519\n")), True)
        self.assertIs(probe(answer("ssh-ed25519\nssh-mldsa44-ed25519@openssh.com\n")), False)

        def timeout(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 5)

        for run in (answer(""), answer("ssh-mldsa44-ed25519\n", rc=1), timeout):
            self.assertIsNone(probe(run))
        self.assertEqual(peers._pq_capable_cache, {})

    def test_inbound_capability_follows_sshds_own_settings(self):
        inbound = self.real["inbound_capable"]
        sshd = lambda out, rc=0: lambda argv, **kw: done(argv, rc, out)
        self.assertIs(inbound(sshd("pubkeyacceptedalgorithms ssh-ed25519,ssh-mldsa44-ed25519\n")), True)
        self.assertIs(inbound(sshd("PubkeyAcceptedAlgorithms ssh-ed25519,ssh-mldsa44-ed25519-cert\n")), False)
        self.assertIs(inbound(sshd("", rc=1)), True)
        self.assertIn("sshd_config_unread", self.log())
        for value in (False, None):
            self.can(value)
            self.assertIs(inbound(sshd("pubkeyacceptedalgorithms ssh-mldsa44-ed25519\n")), value)

    def test_the_gate_probe_asks_for_help_and_never_logs_in(self):
        probe, seen = self.real["gate_takes_pq"], []

        def run(argv, **kw):
            seen.append(argv)
            return done(argv, 0, "usage: agentboard peer-gate [-h] peer_id [{pq}]")

        self.assertTrue(probe(["/a b/agentboard", "peer-gate", PEER_ID, "pq"], run))
        self.assertEqual(seen, [["/a b/agentboard", "peer-gate", "--help"]])
        self.assertFalse(probe([GATE, "peer-gate"], lambda a, **k: done(a, 0, "peer-gate [-h] peer_id")))
        self.assertFalse(probe([GATE, "peer-gate"], lambda a, **k: done(a, 2, "[{pq}]")))
        self.assertFalse(probe([GATE, "peer-gate"], mock.Mock(side_effect=OSError)))

    def test_the_real_shim_says_it_takes_the_word(self):
        env = stub_env(self)
        run = lambda argv, **kw: subprocess.run(argv, **{**kw, "env": env, "timeout": 60})
        self.assertTrue(self.real["gate_takes_pq"]([str(SHIM), "peer-gate"], run))

    # validation
    def test_only_a_whole_key_of_the_final_type_is_valid(self):
        good = pq_key(1)
        self.assertEqual(len(good.split()[1]), 1828)
        self.assertTrue(peers.valid_pq_key(good))
        self.assertFalse(peers.valid_key(good))
        experimental = peers.PQ_EXPERIMENTAL_TYPE
        word, b64 = good.split()
        for bad in (None, 5, "", fake_key(1), good + "\n", f"{good} comment", f"{word}  {b64}",
                    f"{experimental} {b64}", pq_key(1, kind=experimental),
                    pq_key(1, kind="ssh-mldsa44-ed25518"), pq_key(1, body=1343), pq_key(1, body=1347),
                    f"{word} {b64[:-1]}=", f"{word} {b64[:-1]}*", f"{word} " + "A" * 1828,
                    "x" * 2 ** 20):
            with self.subTest(bad=str(bad)[:60]):
                self.assertFalse(peers.valid_pq_key(bad))

    def test_the_fingerprint_is_ssh_keygens(self):
        self.assertIsNone(peers.key_fingerprint("nonsense"))
        path = self.tmp_path / "k.pub"
        path.write_text(fake_key(1) + "\n")
        shown = subprocess.run(["/usr/bin/ssh-keygen", "-l", "-f", str(path)], capture_output=True, text=True)
        self.assertEqual(peers.key_fingerprint(fake_key(1)), shown.stdout.split()[1])

    # codes
    def _host_key_file(self):
        path = self.tmp_path / "host.pub"
        path.write_text(fake_key(9) + " root@mac\n")
        return path

    def _build(self, **own):
        base = {"capable": True, "key": None, "host_key": None, "host_key_state": "missing"}
        with mock.patch.object(peers, "ensure_keypair", return_value=fake_key(1)), \
                mock.patch.object(peers, "ensure_pq_keypair"), \
                mock.patch.object(peers, "login_name", return_value="someone"):
            return peers.build_code(run=no_scutil, host_key_path=self._host_key_file(),
                                    address="mini.local", own={**base, **own})

    def test_without_pq_keys_the_code_is_version_1_byte_for_byte(self):
        peers._atomic_write(self.agentboard_home / "machine.json",
                            json.dumps({"id": PEER_ID, "name": "Mini"}).encode())
        built = self._build(capable=False)
        raw = (b'{"host":"mini.local","host_key":"%s","id":"%s","key":"%s","name":"Mini",'
               b'"user":"someone","v":1}' % (fake_key(9).encode(), PEER_ID.encode(), fake_key(1).encode()))
        self.assertEqual(built["code"],
                         "agentboard-pair:" + base64.urlsafe_b64encode(raw).decode().rstrip("="))
        # A value from before post-quantum keys: an older Mac shows the same one.
        self.assertEqual(peers.fingerprint({
            "v": 1, "id": PEER_ID, "name": "Mini", "user": "someone", "host": "mini.local",
            "key": fake_key(1), "host_key": fake_key(9)}), built["fingerprint"])
        self.assertEqual(built["fingerprint"], V1_FINGERPRINT)

    def test_version_2_round_trips_with_one_key_or_both(self):
        for own in ({"key": pq_key(1)}, {"host_key": pq_key(2), "host_key_state": "ok"},
                    {"key": pq_key(1), "host_key": pq_key(2), "host_key_state": "ok"}):
            with self.subTest(own=sorted(own)):
                built = self._build(**own)
                self.assertLess(len(built["code"]), peers.MAX_CODE_CHARS)
                parsed = peers.parse_code(built["code"])
                self.assertEqual(parsed["pq_public_key"], own.get("key"))
                self.assertEqual(parsed["pq_host_key"], own.get("host_key"))
                self.assertEqual(parsed["fingerprint"], built["fingerprint"])

    def test_no_code_leaves_out_a_key_it_could_not_check(self):
        with self.assertRaisesRegex(peers.PeerError, "ssh host key; try again"):
            self._build(key=pq_key(1), host_key_state="unknown")
        with mock.patch.object(peers, "own_pq_key", return_value=pq_key(1)), \
                self.assertRaisesRegex(peers.PeerError, "check this Mac's OpenSSH"):
            self._build(capable=None)

    def test_codes_with_the_wrong_fields_are_refused(self):
        both = {"pq_key": pq_key(1), "pq_host_key": pq_key(2)}
        self.assertEqual(peers.parse_code(make_code(v=2, **both))["pq_public_key"], pq_key(1))
        for bad in (dict(v=2), dict(pq_key=pq_key(1)), dict(v=2, extra="x", **both), dict(v=3, **both),
                    dict(v=True), dict(v=2, pq_key=fake_key(1)), dict(v=2, pq_host_key=pq_key(1) + "\n"),
                    dict(v=2, name="x" * 9000, **both)):
            with self.subTest(bad=sorted(bad)), self.assertRaises(peers.PeerError):
                peers.parse_code(make_code(**bad))

    def test_the_v2_fingerprint_covers_both_new_keys(self):
        shown = {peers.parse_code(make_code(v=2, pq_key=pq_key(a), pq_host_key=pq_key(b)))["fingerprint"]
                 for a, b in ((1, 2), (3, 2), (1, 3))}
        shown.add(peers.parse_code(make_code(v=2, pq_key=pq_key(1)))["fingerprint"])
        shown.add(peers.parse_code(make_code())["fingerprint"])
        self.assertEqual(len(shown), 5)

    # this Mac's own key
    def _keygen(self, seeds, calls=None):
        """ssh-keygen: each new pair takes the next of `seeds`. A private
        file holds its public key, which is what `-y` prints."""
        import itertools
        seeds = iter(seeds) if not isinstance(seeds, int) else itertools.repeat(seeds)

        def run(argv, **kw):
            if calls is not None:
                calls.append(argv)
            path = Path(argv[-1])
            if "-y" in argv:
                text = path.read_text()
                return done(argv, 0, text) if peers.valid_pq_key(text) else done(argv, 255)
            if "mldsa44-ed25519" not in argv:
                return no_scutil(argv, **kw)
            key = pq_key(next(seeds))
            path.write_text(key)
            Path(f"{path}.pub").write_text(key + " agentboard\n")
            return done(argv)
        return run

    def _pair(self):
        path = peers.pq_key_path()
        return path.read_bytes(), path.with_suffix(".pub").read_bytes()

    def test_the_key_is_made_once_with_safe_modes(self):
        self.assertEqual(peers.ensure_pq_keypair(run=self._keygen([1])), pq_key(1))
        before, calls = self._pair(), []
        for path in (peers.pq_key_path(), peers.pq_key_path().with_suffix(".pub")):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(sorted(p.name for p in peers.keys_dir().iterdir()),
                         ["id_mldsa44_ed25519", "id_mldsa44_ed25519.pub"])
        peers._verified_pq_pairs.clear()  # as in another process
        self.assertEqual(peers.ensure_pq_keypair(run=self._keygen([2], calls)), pq_key(1))
        self.assertEqual(self._pair(), before)
        self.assertTrue(all("-y" in argv for argv in calls))

    def test_no_key_without_the_capability_or_when_keygen_fails(self):
        self.assertIsNone(peers.ensure_pq_keypair(run=lambda argv, **kw: done(argv, 1)))
        self.assertIn("pq_key_failed", self.log())
        self.assertFalse(peers.pq_key_path().exists())
        for value in (False, None):
            self.can(value)
            self.assertIsNone(peers.ensure_pq_keypair(run=mock.Mock(side_effect=AssertionError)))

    def test_an_experimental_pair_is_replaced(self):
        private = peers.pq_key_path()
        private.parent.mkdir(parents=True)
        private.write_text("old private")
        private.with_suffix(".pub").write_text(
            f"{peers.PQ_EXPERIMENTAL_TYPE} {pq_key(7, kind=peers.PQ_EXPERIMENTAL_TYPE).split()[1]}\n")
        self.assertIsNone(peers.own_pq_key())
        self.assertEqual(peers.ensure_pq_keypair(run=self._keygen([1])), pq_key(1))

    def test_a_public_file_of_another_private_key_is_repaired_not_published(self):
        peers.ensure_pq_keypair(run=self._keygen([1]))
        private = self._pair()[0]
        peers.pq_key_path().with_suffix(".pub").write_text(pq_key(9) + "\n")
        self.assertEqual(peers.ensure_pq_keypair(run=self._keygen([2])), pq_key(1))
        self.assertEqual(peers.own_pq_key(), pq_key(1))
        self.assertEqual(self._pair()[0], private)
        self.assertIn("pq_key_repaired", self.log())
        # A missing .pub too, and a check that gave no answer replaces nothing.
        peers.pq_key_path().with_suffix(".pub").unlink()
        self.assertIsNone(peers.ensure_pq_keypair(run=mock.Mock(side_effect=OSError)))
        self.assertEqual(peers.ensure_pq_keypair(run=self._keygen([2])), pq_key(1))

    def test_two_creators_end_with_one_matching_pair(self):
        import threading
        keygen, keys = self._keygen(range(1, 9)), []
        threads = [threading.Thread(target=lambda: keys.append(peers.ensure_pq_keypair(run=keygen)))
                   for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(len(keys), 4)
        self.assertEqual(len(set(keys)), 1)
        self.assertEqual(peers.own_pq_key(), keys[0])
        self.assertEqual(peers.pq_key_path().read_text(), keys[0])

    # this Mac's host key
    def test_host_key_states(self):
        path = self.tmp_path / "pq host.pub"
        self.assertEqual(peers.read_pq_host_key(path), (None, "missing"))
        path.write_text(f"{peers.PQ_EXPERIMENTAL_TYPE} AAAA root@mac\n")
        self.assertEqual(peers.read_pq_host_key(path), (None, "experimental"))
        path.write_text("ssh-mldsa44-ed25519 AAAA\n")
        self.assertEqual(peers.read_pq_host_key(path), (None, "invalid"))
        path.write_text(pq_key(2) + " root@mac\n")
        self.assertEqual(peers.read_pq_host_key(path), (pq_key(2), "ok"))
        for state in ("not_served", "unknown"):
            self.patch(peers, "_pq_host_key_served", lambda key, run=None, connect=None: state)
            self.assertEqual(peers.read_pq_host_key(path), (None, state))

    def test_the_served_check_tells_a_partial_scan_from_a_complete_one(self):
        served = self.real["_pq_host_key_served"]
        banner, old = "# 127.0.0.1:22 SSH-2.0-OpenSSH_10.6\n", f"127.0.0.1 {fake_key(1)}\n"
        new = f"127.0.0.1 {pq_key(2)}\n"
        scans = {
            (banner + old + banner + new, "", 0): "ok",
            (banner + new, "write (127.0.0.1): Broken pipe", 0): "ok",
            (banner + old + banner + f"127.0.0.1 {pq_key(3)}\n", "", 0): "not_served",
            (banner + old + banner, "", 0): "not_served",
            (banner + old, "", 0): "unknown",
            (banner + old, "Connection reset by peer", 0): "unknown",
            (banner + old + banner, "Connection reset by peer", 0): "unknown",
            (banner + old + banner, "", 1): "unknown",
            ("", "write (127.0.0.1): Broken pipe", 1): "unknown",
        }
        up = lambda *a, **k: mock.Mock()
        for (out, err, rc), state in scans.items():
            with self.subTest(out=out[-40:], err=err, rc=rc):
                self.assertEqual(served(pq_key(2), lambda a, **k: done(a, rc, out, err), up), state)
        never = mock.Mock(side_effect=AssertionError)
        self.assertEqual(served(pq_key(2), never, mock.Mock(side_effect=ConnectionRefusedError)), "ok")
        self.assertEqual(served(pq_key(2), never, mock.Mock(side_effect=TimeoutError)), "unknown")

    # pairing
    def test_a_v2_code_authorizes_and_pins_only_the_new_keys(self):
        self.add()
        peers.set_peer(PEER_ID, host="mini.vpn", allow_open=False, alias="Studio", bin_path=GATE)
        others = b"ssh-ed25519 AAAAother me@laptop\r\n# a comment\n"
        marked = peers.authorized_line(OTHER_ID, fake_key(8), True, GATE).encode()
        self.ak.write_bytes(others + marked + b"\n" + self.ak.read_bytes() + b"ssh-rsa AAAAB3 x")
        self.add_v2()
        data = self.ak.read_bytes()
        self.assertTrue(data.startswith(others + marked + b"\nssh-rsa AAAAB3 x\n"))
        self.assertEqual(self.lines(), [(pq_key(1), True)])
        self.assertIn(f'restrict,command="{GATE} peer-gate {PEER_ID} pq" ssh-mldsa44-ed25519 '.encode(), data)
        self.assertEqual(peers.known_hosts_path().read_text(), f"agentboard-{PEER_ID} {pq_key(2)}\n")
        entry = self.entry()
        self.assertEqual((entry["host"], entry["alias"], entry["allow_open"]), ("mini.vpn", "Studio", False))
        self.assertEqual((entry["pq_key_source"], entry["pq_host_source"]), ("code", "code"))
        self.assertFalse(entry["pq_key_pending"] or entry["pq_host_pending"])
        self.assertIsNotNone(entry["pq_key_at"])
        peers.set_peer(PEER_ID, allow_open=True, bin_path=GATE)
        self.assertEqual(self.lines(), [(pq_key(1), True)])
        self.assertIn(b"restrict,pty,command=", self.ak.read_bytes())

    def test_a_code_without_a_key_takes_it_out_of_the_entry(self):
        self.add_v2()
        self.add()
        self.assertFalse([k for k in peers.load_config()["peers"][0] if k.startswith("pq_")])
        self.assertEqual(self.lines(), [(fake_key(1), False)])
        self.assertEqual(peers.known_host_keys(PEER_ID), [fake_key(2)])

    def test_a_new_id_with_the_same_login_key_replaces_the_old_one(self):
        self.add()
        before = self.files()
        with mock.patch.object(peers, "update_config", side_effect=OSError(28, "No space left")), \
                self.assertRaises(peers.PeerError):
            self.add_v2(id=OTHER_ID)
        self.assertEqual(self.files(), before)
        self.add_v2(id=OTHER_ID)
        self.assertEqual(self.ak.read_bytes().count(b"agentboard-peer:"), 1)
        self.assertEqual(self.lines(OTHER_ID), [(pq_key(1), True)])
        self.assertEqual([p["id"] for p in peers.load_config()["peers"]], [OTHER_ID])
        # The same for an equal post-quantum key alone.
        self.add_v2(key=fake_key(7))
        self.assertEqual([p["id"] for p in peers.load_config()["peers"]], [PEER_ID])

    def test_an_unknown_capability_changes_no_trust(self):
        self.add_v2()
        self.add_other(v=2, pq_key=pq_key(5), pq_host_key=pq_key(6))
        before = self.files()
        self.can(None)
        self.assertFalse(peers.reconcile_trust())
        with self.assertRaisesRegex(peers.PeerError, "try again"):
            self.add(id="77777777-7777-4777-8777-777777777777", key=fake_key(7))
        with self.assertRaisesRegex(peers.PeerError, "try again"):
            peers.set_peer(PEER_ID, allow_open=True, bin_path=GATE)
        self.assertEqual(self.files(), before)
        self.assertIn("pq_probe_failed", self.log())
        kept = [l for l in before[2].splitlines(keepends=True) if OTHER_ID.encode() in l]
        self.assertEqual(peers.remove_peer(PEER_ID), 1)
        self.assertEqual(peers.known_hosts_path().read_bytes(), b"".join(kept))
        self.assertIsNone(self.entry())

    def test_an_older_installed_gate_is_never_given_the_word(self):
        self.add()
        before = self.files()
        self.patch(peers, "gate_takes_pq", lambda argv, run=None: False)
        with self.assertRaisesRegex(peers.PeerError, "run scripts/install.sh"):
            self.add_v2()
        self.assertEqual(self.files(), before)

    # turning "allow opening" off
    def test_opening_goes_off_whatever_the_checks_say(self):
        from agentboard import peer_gate
        no_answer = lambda: self.can(None)
        old_gate = lambda: self.patch(peers, "gate_takes_pq", lambda argv, run=None: False)
        for name, fail in (("capability unknown", no_answer), ("gate too old", old_gate)):
            with self.subTest(name):
                self.can(True)
                self.patch(peers, "gate_takes_pq", lambda argv, run=None: True)
                peers.remove_peer(PEER_ID)
                self.add()
                self.edit(pq_public_key=pq_key(1), pq_key_pending=True)
                self.assertTrue(peers.reconcile_trust())
                lines, data = self.lines(), self.ak.read_bytes()
                self.assertEqual(lines, [(fake_key(1), False), (pq_key(1), True)])
                self.assertTrue(peer_gate.open_allowed(PEER_ID))
                fail()
                with self.assertRaises(peers.PeerError):  # on keeps its checks
                    peers.set_peer(PEER_ID, allow_open=True, bin_path=GATE)
                self.assertFalse(peers.set_peer(PEER_ID, allow_open=False, bin_path=GATE)["allow_open"])
                self.assertFalse(self.entry()["allow_open"])
                self.assertFalse(peer_gate.open_allowed(PEER_ID))
                self.assertEqual(self.lines(), lines)
                self.assertEqual(self.ak.read_bytes(), data.replace(b"restrict,pty,", b"restrict,"))

    def test_opening_goes_off_even_when_the_lines_cannot_be_written(self):
        from agentboard import peer_gate
        self.add_v2()
        before = self.ak.read_bytes()
        with mock.patch.object(peers, "_atomic_write", side_effect=self._deny_authorized_keys(peers._atomic_write)), \
                self.assertRaisesRegex(peers.PeerError, "opening is off now, but couldn't update"):
            peers.set_peer(PEER_ID, allow_open=False, bin_path=GATE)
        self.assertFalse(self.entry()["allow_open"])
        self.assertFalse(peer_gate.open_allowed(PEER_ID))
        self.assertEqual(self.ak.read_bytes(), before)

    def _deny_authorized_keys(self, real):
        def write(path, *args):
            if Path(path).name == "authorized_keys":
                raise OSError(13, "Permission denied")
            return real(path, *args)
        return write

    def test_only_the_pty_option_goes_and_only_from_that_macs_lines(self):
        self.add()
        mark = f"{fake_key(1)} agentboard-peer:{PEER_ID}"
        own = f"restrict,pty {fake_key(8)} me\n"
        for options, left in (
                ('restrict,pty,command="x"', 'restrict,command="x"'),
                ('from="a,pty,b",PTY,command="say \\"hi, pty\\" x"',
                 'from="a,pty,b",command="say \\"hi, pty\\" x",no-pty'),
                ('restrict,command="x"', 'restrict,command="x"'),
                # sshd permits a terminal by default, so without `restrict` it is refused by name.
                ('  command="x y",pty', '  command="x y",no-pty'),
                ('command="x, restrict"', 'command="x, restrict",no-pty'),
                ('pty', 'no-pty'),
                ('No-Pty,pty,command="x"', 'No-Pty,command="x"'),
                # Nothing is added to a line that is no key line to sshd.
                ('#command="x"', '#command="x"'),
                ('#', '#'),
                ('command="x', 'command="x')):
            with self.subTest(options=options):
                self.ak.write_text(f"{own}{options} {mark}\n# pty\n")
                peers.set_peer(PEER_ID, allow_open=False)
                self.assertEqual(self.ak.read_text(), f"{own}{left} {mark}\n# pty\n")
        self.ak.write_text(mark)  # no options and no newline
        for _ in range(2):  # the second time changes nothing
            peers.set_peer(PEER_ID, allow_open=False)
            self.assertEqual(self.ak.read_text(), f"no-pty {mark}")
        self.ak.write_text(own)  # its line was taken out by hand: none is added
        peers.set_peer(PEER_ID, allow_open=False)
        self.assertEqual(self.ak.read_text(), own)

    def test_turning_opening_on_again_gives_the_terminal_back(self):
        self.add()
        own = f"no-pty {fake_key(8)} me\n"
        mark = f"{fake_key(1)} agentboard-peer:{PEER_ID}\n"
        self.ak.write_text(f'{own}command="{GATE} peer-gate {PEER_ID}",pty {mark}')
        peers.set_peer(PEER_ID, allow_open=False)
        off = f'{own}command="{GATE} peer-gate {PEER_ID}",no-pty {mark}'
        self.assertEqual(self.ak.read_text(), off)
        self.assertTrue(peers.reconcile_trust())  # the line is this Mac's still, and stays so
        self.assertEqual(self.ak.read_text(), off)
        peers.set_peer(PEER_ID, allow_open=True, bin_path=GATE)
        self.assertEqual(self.ak.read_text(),
                         own + peers.authorized_line(PEER_ID, fake_key(1), True, GATE) + "\n")

    # going back to Ed25519
    def test_a_confirmed_key_going_back_to_ed25519_is_logged_once_per_change(self):
        self.add_v2()
        again = lambda: [l for l in self.log().splitlines() if "pq_ed25519_again" in l]
        self.can(True, inbound=False)
        for _ in range(3):
            self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.lines(), [(fake_key(1), False)])
        self.assertEqual(len(again()), 1)
        for part in (PEER_ID, "which=key", "capability=inbound_capable"):
            self.assertIn(part, again()[0])
        self.can(False)
        for _ in range(3):
            self.assertTrue(peers.reconcile_trust())
        self.assertEqual(peers.known_host_keys(PEER_ID), [fake_key(2)])
        self.assertEqual(len(again()), 2)
        self.assertIn("which=host_key", again()[1])
        self.assertIn("capability=pq_capable", again()[1])
        self.can(True)
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.lines(), [(pq_key(1), True)])
        self.assertEqual(len(again()), 2)
        self.can(False)
        self.assertTrue(peers.reconcile_trust())  # a second change: both halves again
        self.assertEqual(len(again()), 4)

    def test_going_back_is_logged_from_a_hand_made_change_and_not_for_a_pending_key(self):
        self.add_v2()
        self.can(False)
        peers.set_peer(PEER_ID, allow_open=True, bin_path=GATE)
        self.assertEqual(self.lines(), [(fake_key(1), False)])
        self.assertEqual(self.log().count("pq_ed25519_again"), 1)
        self.can(True)
        self.edit(pq_key_pending=True, pq_host_pending=True)
        self.assertTrue(peers.reconcile_trust())
        self.can(False)
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.lines(), [(fake_key(1), False)])
        self.assertEqual(self.log().count("pq_ed25519_again"), 1)

    def test_one_failed_config_read_changes_no_trust(self):
        self.add_v2()
        before, real, calls = self.files(), peers._read_config, []

        def fails_once(home=None):
            calls.append(1)
            if len(calls) == 1:
                raise OSError(5, "I/O error")
            return real(home)

        with mock.patch.object(peers, "_read_config", fails_once):
            self.assertFalse(peers.reconcile_trust())
            self.assertEqual(self.files(), before)
            self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.files(), before)
        self.assertIn("reconcile_failed", self.log())

    def test_a_key_stored_during_a_reconcile_waits_for_the_next(self):
        self.add_v2()
        before, real, calls = self.files(), peers._read_config, []

        def none_yet(home=None):
            calls.append(1)
            return {} if len(calls) == 1 else real(home)

        with mock.patch.object(peers, "_read_config", none_yet):
            self.assertFalse(peers.reconcile_trust())
        self.assertEqual(self.files(), before)

    # reconcile_trust
    def test_an_os_update_moves_both_files_and_a_second_run_changes_nothing(self):
        self.can(False)
        self.add_v2()
        self.assertEqual(self.lines(), [(fake_key(1), False)])
        self.assertEqual(peers.known_host_keys(PEER_ID), [fake_key(2)])
        self.add_other()
        self.can(True)
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.lines(), [(pq_key(1), True)])
        self.assertEqual(peers.known_host_keys(PEER_ID), [pq_key(2)])
        self.assertEqual(self.lines(OTHER_ID), [(fake_key(5), False)])
        before, stamps = self.files(), [p.stat().st_mtime_ns for p in (self.ak, peers.known_hosts_path())]
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.files(), before)
        self.assertEqual([p.stat().st_mtime_ns for p in (self.ak, peers.known_hosts_path())], stamps)

    def test_a_mac_without_a_line_gets_none(self):
        self.add_v2()
        self.ak.write_bytes(b"ssh-ed25519 AAAAother me\n")
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.ak.read_bytes(), b"ssh-ed25519 AAAAother me\n")

    def test_an_interrupted_pairing_goes_back_to_what_the_config_says(self):
        self.add()
        before = self.files()
        peers.authorize(PEER_ID, [pq_key(1)], True, GATE)
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.files(), before)

    def test_an_edited_line_keeps_its_options_gate_and_place(self):
        self.add()
        line = (f"from=\"192.0.2.0/24\",restrict,command=\"'/other dir/agentboard' peer-gate {PEER_ID}\" "
                f"{fake_key(1)} agentboard-peer:{PEER_ID}")
        self.ak.write_text(f"# first\n{line}\nssh-rsa AAAAB3 last")
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.ak.read_text(), f"# first\n{line}\nssh-rsa AAAAB3 last")
        self.edit(pq_public_key=pq_key(1))
        self.assertTrue(peers.reconcile_trust())
        new = line.replace(fake_key(1), pq_key(1)).replace(f'{PEER_ID}"', f'{PEER_ID} pq"')
        self.assertEqual(self.ak.read_text(), f"# first\n{new}\nssh-rsa AAAAB3 last")
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.ak.read_text(), f"# first\n{new}\nssh-rsa AAAAB3 last")

    def test_a_line_removed_just_before_the_rewrite_is_not_put_back(self):
        self.add()
        self.edit(pq_public_key=pq_key(1))
        rewrite = peers._rewrite_authorized_keys

        def race(*args, **kwargs):
            self.ak.write_bytes(b"# mine\n")
            return rewrite(*args, **kwargs)

        with mock.patch.object(peers, "_rewrite_authorized_keys", race):
            peers.reconcile_trust()
        self.assertEqual(self.ak.read_bytes(), b"# mine\n")

    def test_a_damaged_config_changes_nothing(self):
        self.add_v2()
        peers.config_file().write_text("{ not json")
        before = self.files()
        self.assertFalse(peers.reconcile_trust())
        self.assertEqual(self.files(), before)

    def test_sshd_settings_that_leave_the_type_out_keep_the_ed25519_login(self):
        self.can(True, inbound=False)
        self.add()
        self.add_v2()
        self.assertEqual(self.lines(), [(fake_key(1), False)])
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.lines(), [(fake_key(1), False)])
        self.assertEqual(peers.known_host_keys(PEER_ID), [pq_key(2)])
        self.assertEqual(self.row()["auth"], "mixed")

    # argv
    def _options(self, capable=True, key_file=True, **kw):
        from agentboard import peer_cli
        fake_ssh_files()
        if key_file:
            peers.pq_key_path().write_text("stand-in\n")
        else:
            peers.pq_key_path().unlink(missing_ok=True)
        peer = {"id": PEER_ID, "user": "someone", "host": "mini.local", **kw.pop("peer", {})}
        argv = peer_cli.ssh_argv(peer, "serve", capable=capable, **kw)
        return [argv[i + 1] for i, a in enumerate(argv) if a == "-o"]

    def _named(self, options, name):
        return [o.split("=", 1)[1].strip('"') for o in options if o.startswith(f"{name}=")]

    def test_argv_offers_both_keys_and_pins_one_host_key_type(self):
        both = [str(peers.pq_key_path()), str(peers.key_path())]
        for peer, trial, host_type in (
                ({}, False, "ssh-ed25519"), ({"pq_host_key": pq_key(2)}, False, "ssh-mldsa44-ed25519"),
                ({"pq_host_key": pq_key(2), "pq_host_pending": True}, False, "ssh-ed25519"),
                ({"pq_host_key": pq_key(2), "pq_host_pending": True}, True, "ssh-mldsa44-ed25519")):
            with self.subTest(peer=sorted(peer), trial=trial):
                options = self._options(peer=peer, trial=trial)
                self.assertEqual(self._named(options, "IdentityFile"), both)
                self.assertEqual(self._named(options, "PubkeyAcceptedAlgorithms"),
                                 ["ssh-mldsa44-ed25519,ssh-ed25519"])
                self.assertEqual(self._named(options, "HostKeyAlgorithms"), [host_type])
        options = self._options(key_file=False, peer={"pq_host_key": pq_key(2)})
        self.assertEqual(self._named(options, "IdentityFile"), both[1:])
        self.assertEqual(self._named(options, "HostKeyAlgorithms"), ["ssh-mldsa44-ed25519"])

    def test_argv_never_names_the_type_to_an_ssh_without_it(self):
        from agentboard import peer_cli
        options = self._options(capable=False, peer={"pq_host_key": pq_key(2)})
        self.assertFalse([o for o in options if "mldsa" in o])
        self.assertEqual(self._named(options, "HostKeyAlgorithms"), ["ssh-ed25519"])
        self.can(None)
        with self.assertRaises(peer_cli.PeerUnavailable):
            self._options(capable=None, peer={"pq_host_key": pq_key(2)})
        for peer in ({}, {"pq_host_key": pq_key(2), "pq_host_pending": True}):
            self.assertFalse([o for o in self._options(capable=None, peer=peer) if "mldsa" in o])

    # the gate
    def test_a_stream_ends_when_the_login_keys_change(self):
        from agentboard import peer_gate
        self.add()
        peer, steps = self.entry(), []

        def wait():
            steps.append(1)
            if len(steps) == 1:
                self.edit(pq_public_key=pq_key(1), pq_key_pending=True)
            return len(steps) > 5

        out = io.StringIO()
        self.assertEqual(peer_gate.serve(peer, out=out, wait=wait, detect=lambda c: None,
                                         own_keys=lambda: {"capable": False, "key": None, "host_key": None}), 0)
        self.assertEqual(len(steps), 1)

    def test_what_ends_a_window(self):
        from agentboard.peer_gate import open_allowed
        self.add()
        old = {"public_key": fake_key(1)}
        for change in ({"pq_public_key": pq_key(1), "pq_key_pending": True}, {"pq_key_pending": None},
                       {"pq_public_key": pq_key(3)}):
            self.edit(**change)
            self.assertTrue(open_allowed(PEER_ID, **old), change)
        new = {**old, "pq_public_key": pq_key(3)}
        self.assertTrue(open_allowed(PEER_ID, **new))
        self.edit(pq_public_key=pq_key(4))
        self.assertFalse(open_allowed(PEER_ID, **new))
        self.assertTrue(open_allowed(PEER_ID, **old))
        new["pq_public_key"] = pq_key(4)
        for change, back in (({"allow_open": False}, {"allow_open": True}),
                             ({"public_key": fake_key(9)}, {"public_key": fake_key(1)})):
            self.edit(**change)
            self.assertFalse(open_allowed(PEER_ID, **old))
            self.assertFalse(open_allowed(PEER_ID, **new))
            self.edit(**back)
        peers.remove_peer(PEER_ID)
        self.assertFalse(open_allowed(PEER_ID, **old) or open_allowed(PEER_ID, **new))

    def test_a_stream_sends_a_key_that_appears_later(self):
        from agentboard import peer_gate
        self.add()
        clock, own = {"t": 0.0}, {"capable": True, "key": None, "host_key": None, "host_key_state": "unknown"}
        steps = iter((
            lambda: own.update(key=pq_key(1), host_key=pq_key(2), host_key_state="ok"),
            lambda: own.update(host_key=None, host_key_state="unknown"),
            lambda: own.update(capable=None, key=None),
            lambda: own.update(capable=False),
        ))

        def wait():
            clock["t"] += peer_gate.ADDRESS_REFRESH_SECS
            step = next(steps, None)
            if step:
                step()
            return step is None

        out = io.StringIO()
        peer_gate.serve(self.entry(), out=out, wait=wait, clock=lambda: clock["t"],
                        detect=lambda c: None, own_keys=lambda: dict(own), count_windows=lambda i: 0)
        sent = [json.loads(line)["pq"] for line in out.getvalue().splitlines()]
        self.assertEqual([(s["key"], s["host_key"]) for s in sent],
                         [(None, None)] + [(pq_key(1), pq_key(2))] * 3 + [(None, None)])

    # what Settings shows
    def row(self):
        from agentboard import peer_cli
        found = self.entry()
        auth, pq, again = peer_cli._peer_pq(found, peers.pq_capable(), peers.inbound_capable(),
                                            peers.read_cache(PEER_ID))
        return {"auth": auth, "key": pq["key"]["state"], "host": pq["host_key"]["state"],
                "again": again, "pq": pq}

    def shown(self):
        row = self.row()
        return row["auth"], row["key"], row["host"]

    def test_the_listed_state_for_each_combination(self):
        self.add()
        self.assertEqual(self.shown(), ("ed25519", "none", "none"))
        self.edit(pq_public_key=pq_key(1), pq_key_pending=True, pq_host_key=pq_key(2), pq_host_pending=True)
        peers.reconcile_trust()
        self.assertEqual(self.shown(), ("mixed", "pending", "pending"))
        self.edit(pq_key_pending=None, pq_host_pending=None)
        self.assertEqual(self.shown(), ("mixed", "cleanup", "cleanup"))
        peers.reconcile_trust()
        self.assertEqual(self.shown(), ("pq", "active", "active"))
        self.assertEqual(self.row()["pq"]["key"]["fingerprint"], peers.key_fingerprint(pq_key(1)))
        self.edit(pq_host_key=None)
        peers.reconcile_trust()
        self.assertEqual(self.shown(), ("mixed", "active", "none"))
        for field in ("conflict", "refused"):
            peers.write_cache(PEER_ID, {"sessions": [], "pq": {field: ["key"], "offered": {"key": True}}})
            row = self.row()
            self.assertTrue(row["again"])
            self.assertEqual(row["pq"][field], ["key"])
            self.assertEqual(row["pq"]["offered"], {"key": True, "host_key": False})
        peers.write_cache(PEER_ID, {"sessions": [], "pq": "nonsense"})
        self.assertFalse(self.row()["again"])

    def test_keys_this_mac_cannot_use_are_unusable_never_cleanup(self):
        self.add_v2()
        self.can(False)
        peers.reconcile_trust()
        self.assertEqual(self.shown(), ("ed25519", "unusable", "unusable"))
        self.can(True, inbound=False)
        peers.reconcile_trust()
        self.assertEqual(self.shown(), ("mixed", "unusable", "active"))
        self.can(None)
        self.assertEqual(self.shown()[1:], ("unknown", "unknown"))

    def test_list_payload_and_preview_carry_the_new_fields(self):
        import argparse
        import contextlib
        from agentboard import peer_cli
        self.add_v2()
        self.patch(peers, "ensure_pq_keypair", lambda home=None, run=None: pq_key(3))
        self.patch(peers, "own_pq_key", lambda home=None: pq_key(3))
        payload = peer_cli._list_payload(run=RecordingRun(), connect=mock.Mock(side_effect=OSError))
        self.assertEqual(payload["pq"], {
            "capable": True, "key": True, "host_key": "missing",
            "key_fingerprint": peers.key_fingerprint(pq_key(3)), "host_key_fingerprint": None})
        [row] = payload["peers"]
        self.assertEqual((row["auth"], row["pair_again"], row["old_windows"]), ("pq", False, []))
        for code, auth in ((make_code(), "ed25519"), (make_code(v=2, pq_key=pq_key(1)), "mixed"),
                           (make_code(v=2, pq_key=pq_key(1), pq_host_key=pq_key(2)), "pq")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(peer_cli.cmd_peers(argparse.Namespace(
                    peers_command="add", code=code, dry_run=True)), 0)
            self.assertEqual(json.loads(out.getvalue())["auth"], auth)


class LiveProc:
    """An ssh child that stays up: `send` a line, `end` it, or be terminated."""

    def __init__(self, argv):
        import queue
        self.argv, self.rc, self.terminated = argv, None, False
        self.queue, self.stdout, self.stderr = queue.Queue(), self, io.BytesIO()

    def readline(self, _limit):
        return self.queue.get(timeout=20)

    def send(self, line):
        self.queue.put(line + b"\n")

    def end(self, stderr=b"", rc=255):
        self.stderr, self.rc = io.BytesIO(stderr), rc
        self.queue.put(b"")

    def terminate(self):
        self.terminated = True
        self.end(rc=-15)

    def poll(self):
        return self.rc

    def wait(self, timeout=None):
        return self.rc

    kill = terminate

    @property
    def host_type(self):
        return next(a.split("=")[1] for a in self.argv if a.startswith("HostKeyAlgorithms="))


class PqSyncCase(PqCase):
    """PeerSync with the real argv, fake ssh children and a fake clock."""

    def setUp(self):
        super().setUp()
        from agentboard import peer_gate, peer_sync
        self.sync_mod, self.gate_mod = peer_sync, peer_gate
        self.clock = {"t": 0.0}
        self.procs, self.windows = [], []
        self.made = []

        def ensure(home=None, run=None):
            self.made.append(1)
            peers.pq_key_path().write_text("stand-in\n")
            return pq_key(90)

        self.patch(peers, "ensure_pq_keypair", ensure)

    def start(self, ticks=1, **kw):
        fake_ssh_files()

        def spawn(peer, argv):
            self.procs.append(LiveProc(argv))
            return self.procs[-1]

        self.sync = self.sync_mod.PeerSync(
            spawner=spawn, clock=lambda: self.clock["t"],
            wall=lambda: NOW + timedelta(seconds=self.clock["t"]), min_line_secs=0,
            scan_windows=lambda: self.windows, **kw)
        self.addCleanup(self.sync.stop_all)
        for _ in range(ticks):
            self.sync.tick()

    @property
    def proc(self):
        return self.procs[-1]

    def link(self, peer_id=PEER_ID):
        return self.sync.links[peer_id]

    def wait_for(self, condition):
        import time
        deadline = time.monotonic() + 10
        while not condition():
            self.assertLess(time.monotonic(), deadline, "timed out")
            time.sleep(0.002)

    def line(self, key=None, host_key=None, machine_id=PEER_ID, windows=None, **overrides):
        return export_line(machine_id=machine_id, **{
            "pq": {"key": key, "host_key": host_key, "old_key_windows": windows}, **overrides})

    def deliver(self, *args, raw=None, **kwargs):
        """One line through the newest child, handled."""
        link = next(l for l in self.sync.links.values() if l.proc is self.proc)
        before = link.lines
        self.proc.send(raw if raw is not None else self.line(*args, **kwargs))
        self.wait_for(lambda: link.lines > before)

    def finish(self, stderr=b"", rc=255):
        """End the newest child and let the next tick see it."""
        link = next(l for l in self.sync.links.values() if l.proc is self.proc)
        reader = link.reader
        self.proc.end(stderr, rc)
        reader.join(timeout=5)

    def advance(self, secs):
        self.clock["t"] += secs
        self.sync.tick()

    def cache(self, peer_id=PEER_ID):
        return peers.read_cache(peer_id) or {}

    def accept(self, key=None, host_key=None, capable=True, peer_id=PEER_ID, link_peer=None):
        return peers.accept_pq_keys(link_peer or self.entry(peer_id), {"key": key, "host_key": host_key},
                                    capable=capable)

    def gate(self, command, via=None, peer_id=PEER_ID):
        with mock.patch("sys.stderr"):
            return self.gate_mod.run(peer_id, command=command, via=via, launch=lambda *a: 0)


class PqStartTests(PqSyncCase):
    """What peer-sync does before its first connection."""

    def test_the_key_exists_before_the_first_link_starts(self):
        self.add()
        self.start()
        self.assertEqual(len(self.made), 1)
        self.assertIn(str(peers.pq_key_path()), " ".join(self.proc.argv))
        self.advance(1000)
        self.assertEqual(len(self.made), 1)

    def test_a_failed_key_generation_is_tried_again(self):
        self.add()
        keys = [None, pq_key(90)]
        self.patch(peers, "ensure_pq_keypair", lambda home=None, run=None: self.made.append(1) or keys.pop(0))
        self.start()
        self.assertEqual(len(self.made), 1)
        self.advance(1)                               # not on every tick
        self.assertEqual(len(self.made), 1)
        for _ in range(3):
            self.advance(self.sync_mod.RECONCILE_SECS)
        self.assertEqual(len(self.made), 2)           # and not once there is a key

    def test_a_mac_that_cannot_make_a_key_is_asked_once(self):
        self.add()
        self.can(False)
        self.patch(peers, "ensure_pq_keypair", lambda home=None, run=None: self.made.append(1))
        self.start()
        self.advance(self.sync_mod.RECONCILE_SECS)
        self.assertEqual(len(self.made), 1)

    def test_an_unknown_capability_holds_back_only_what_needs_it(self):
        self.can(False)
        self.add_v2()
        self.add_other()
        self.can(None)
        self.start()
        self.assertEqual(self.made, [])
        self.assertEqual([p.argv[-2] for p in self.procs], ["mini.local"])  # OTHER_ID only: Ed25519
        self.assertEqual(peers.known_host_keys(PEER_ID), [fake_key(2)])
        self.can(True)
        self.advance(self.sync_mod.BACKOFF_MAX_SECS)
        self.assertEqual(self.lines(), [(pq_key(1), True)])
        self.assertEqual(peers.known_host_keys(PEER_ID), [pq_key(2)])
        self.assertEqual([p.host_type for p in self.procs], ["ssh-ed25519", "ssh-mldsa44-ed25519"])

    def test_no_link_starts_before_its_pin_is_written(self):
        self.can(False)
        self.add_v2()
        self.can(True)
        real = peers._write_if_changed
        with mock.patch.object(peers, "_write_if_changed", side_effect=OSError(13, "denied")):
            self.start(ticks=3)
        self.assertEqual(self.procs, [])
        self.assertEqual(self.lines(), [(pq_key(1), True)])  # the other file was not held up
        self.assertIs(peers._write_if_changed, real)
        self.advance(self.sync_mod.BACKOFF_MAX_SECS)
        self.assertEqual(peers.known_host_keys(PEER_ID), [pq_key(2)])
        self.assertEqual([p.host_type for p in self.procs], ["ssh-mldsa44-ed25519"])

    def test_a_v2_code_on_a_mac_that_cannot_use_it_yet(self):
        self.can(False)
        self.add_v2()
        self.assertEqual(self.lines(), [(fake_key(1), False)])
        self.assertEqual(peers.known_host_keys(PEER_ID), [fake_key(2)])
        self.assertEqual((self.entry()["pq_public_key"], self.entry()["pq_host_key"]), (pq_key(1), pq_key(2)))
        self.start()
        self.assertEqual(self.proc.host_type, "ssh-ed25519")
        self.deliver()
        self.assertEqual(self.cache()["status"], "online")
        self.can(True)
        self.start()
        self.assertEqual(self.lines(), [(pq_key(1), True)])
        self.assertEqual(self.proc.host_type, "ssh-mldsa44-ed25519")


class PqRotationTests(PqSyncCase):
    """The automatic switch of Macs that are already paired."""

    def setUp(self):
        super().setUp()
        self.add()

    def store_both(self):
        self.accept(pq_key(1), pq_key(2))
        self.assertTrue(peers.reconcile_trust())

    # the wire
    def test_an_export_carries_the_keys_at_every_share_level(self):
        pq = {"key": pq_key(1), "host_key": None, "old_key_windows": 2}
        for level in peers.SHARE_LEVELS:
            line = peers.encode_export(peers.build_export(self.conn, level, now=NOW, pq=pq))
            self.assertEqual(json.loads(line)["pq"], pq)
        self.assertNotIn("pq", peers.build_export(self.conn, "full", now=NOW))

    def test_what_this_mac_sends(self):
        self.patch(peers, "own_pq_key", lambda home=None: pq_key(1))
        host = lambda value: self.patch(peers, "read_pq_host_key", lambda **kw: value)
        host((pq_key(2), "ok"))
        own = peers.own_pq_keys()
        self.assertEqual((own["key"], own["host_key"]), (pq_key(1), pq_key(2)))
        host((None, "not_served"))
        self.assertIsNone(peers.own_pq_keys()["host_key"])
        self.can(False)
        self.assertIsNone(peers.own_pq_keys()["key"])

    def test_a_malformed_key_is_dropped_and_named_and_the_line_kept(self):
        experimental = peers.PQ_EXPERIMENTAL_TYPE
        for bad in (5, ["x"], f"{experimental} {pq_key(1).split()[1]}", pq_key(1, kind=experimental),
                    "ssh-mldsa44-ed25519 not-base64", pq_key(1, body=1000), pq_key(1) + "\n",
                    fake_key(1), "x" * 2 ** 20):
            with self.subTest(bad=str(bad)[:50]):
                data = peers.validate_line(self.line(key=bad, host_key=pq_key(2)))
                self.assertEqual(data["pq"]["key"], None)
                self.assertEqual(data["pq"]["host_key"], pq_key(2))
                self.assertEqual(data["pq_invalid"], ["key"])
                self.assertEqual(len(data["sessions"]), 1)
        self.assertTrue(peers.validate_line(self.line())["pq_present"])
        for raw in (export_line(), export_line(pq=None), export_line(pq="x"), export_line(pq=[1])):
            self.assertFalse(peers.validate_line(raw)["pq_present"])

    def test_the_old_window_count_is_a_small_number_or_nothing(self):
        for value, kept in ((0, 0), (1000, 1000), (-1, None), (True, None), ("3", None), (1001, None),
                            (1.0, None)):
            self.assertEqual(peers.validate_line(self.line(windows=value))["pq"]["old_key_windows"], kept)

    # storing
    def test_new_keys_are_stored_as_pending_once(self):
        result = self.accept(pq_key(1), pq_key(2))
        self.assertEqual(result, {"offered": {"key": True, "host_key": True}, "conflict": [],
                                  "refused": [], "invalid": []})
        entry = self.entry()
        self.assertEqual((entry["pq_public_key"], entry["pq_host_key"]), (pq_key(1), pq_key(2)))
        self.assertTrue(entry["pq_key_pending"] and entry["pq_host_pending"])
        self.assertEqual((entry["pq_key_source"], entry["pq_host_source"]), ("sync", "sync"))
        self.assertIsNone(entry["pq_key_at"] or entry["pq_host_at"])
        self.assertIn(peers.key_fingerprint(pq_key(1)), self.log())
        stamp = peers.config_file().stat().st_mtime_ns
        self.accept(pq_key(1), pq_key(2))
        self.assertEqual(peers.config_file().stat().st_mtime_ns, stamp)

    def _unchanged(self, key=None, host_key=None, **expected):
        before = self.files()
        result = self.accept(key, host_key)
        self.assertEqual(self.files(), before)
        self.assertEqual({k: result[k] for k in ("conflict", "refused")},
                         {"conflict": [], "refused": [], **expected})

    def test_a_stored_key_is_never_replaced(self):
        self.accept(pq_key(1), pq_key(2))
        self._unchanged(pq_key(3), conflict=["key"])                       # still pending
        self._unchanged(None, pq_key(3), conflict=["host_key"])
        self.edit(pq_key_pending=None, pq_host_pending=None)
        self._unchanged(pq_key(3), pq_key(4), conflict=["key", "host_key"])  # confirmed
        self.add_v2()
        self._unchanged(pq_key(3), pq_key(4), conflict=["key", "host_key"])  # from a code
        self.assertIn("pq_key_conflict", self.log())

    def test_a_key_that_is_not_the_senders_is_refused(self):
        self.add_other(v=2, pq_key=pq_key(5), pq_host_key=pq_key(6))
        for claimed in (pq_key(5), pq_key(6)):
            self._unchanged(claimed, refused=["key"])
            self._unchanged(None, claimed, refused=["host_key"])
        self._unchanged(pq_key(7), pq_key(7), refused=["key", "host_key"])
        self.patch(peers, "own_pq_key", lambda home=None: pq_key(8))
        own_host = self.tmp_path / "own host.pub"
        own_host.write_text(pq_key(9) + " root@mac\n")
        self.patch(peers, "PQ_HOST_KEY_PATH", own_host)
        self._unchanged(pq_key(8), pq_key(9), refused=["key", "host_key"])
        self.accept(pq_key(1))
        self._unchanged(None, pq_key(1), refused=["host_key"])  # one key as both, in two lines
        self.assertIn("pq_key_refused", self.log())

    def test_a_login_key_another_authorized_keys_line_holds_is_refused(self):
        marked = self.ak.read_text()
        for line in (f"{pq_key(1)} me@laptop", f'from="a b,c",no-pty  {pq_key(1).replace(" ", "  ")}',
                     f"{pq_key(1)}\r", peers.authorized_line(OTHER_ID, pq_key(1), True, GATE)):
            for text in (f"{marked}{line}", f"{line}\n{marked}"):
                with self.subTest(line=line[:30]):
                    self.ak.write_bytes(text.encode())
                    self._unchanged(pq_key(1), refused=["key"])
        self.assertIn("found_in=authorized_keys", self.log())
        # This Mac's own marked line doesn't count, nor does another key's.
        self.ak.write_text(f"{pq_key(3)} me\n{marked}" + peers.authorized_line(PEER_ID, pq_key(1), True, GATE))
        self.assertEqual(self.accept(pq_key(1))["refused"], [])
        self.assertEqual(self.entry()["pq_public_key"], pq_key(1))

    def test_authorized_keys_is_read_again_under_the_config_lock(self):
        real = peers.update_config

        def line_added_first(mutate, home=None):
            with self.ak.open("a") as f:
                f.write(f"{pq_key(1)} me\n")
            return real(mutate, home)

        config = peers.config_file().read_bytes()
        with mock.patch.object(peers, "update_config", line_added_first):
            self.assertEqual(self.accept(pq_key(1))["refused"], ["key"])
        self.assertEqual(peers.config_file().read_bytes(), config)

    def test_an_unreadable_authorized_keys_stores_nothing(self):
        config = peers.config_file().read_bytes()
        self.ak.unlink()
        self.ak.mkdir()
        self.accept(pq_key(1))
        self.assertEqual(peers.config_file().read_bytes(), config)
        self.assertIn("pq_store_failed", self.log())

    def test_a_repeated_warning_is_logged_once(self):
        self.accept(pq_key(1))
        for _ in range(3):
            self.accept(pq_key(3))
        self.assertEqual(self.log().count("pq_key_conflict"), 1)

    def test_nothing_is_stored_without_the_capability(self):
        before = self.files()
        for capable in (False, None):
            result = self.accept(pq_key(1), capable=capable)
            self.assertEqual(result["offered"], {"key": True, "host_key": False})
        self.assertEqual(self.files(), before)

    def test_a_mac_paired_again_meanwhile_stores_nothing(self):
        link_peer = self.entry()
        for change in ({"key": fake_key(8)}, {"host_key": fake_key(8)}):
            self.add(**change)
            before = self.files()
            self.accept(pq_key(1), pq_key(2), link_peer=link_peer)
            self.assertEqual(self.files(), before)

    def test_another_macs_line_never_reaches_the_store(self):
        self.add_other()
        self.start()
        before = self.files()
        with mock.patch.object(peers, "accept_pq_keys", side_effect=AssertionError):
            self.assertFalse(self.sync.handle_line(self.link(), self.line(pq_key(1), machine_id=OTHER_ID)))
        self.assertEqual(self.files(), before)

    def test_the_gate_stores_nothing_from_a_command(self):
        self.assertEqual(self.gate_mod.VERBS, ("serve", "mark", "attach", "resume", "focus"))
        before = self.files()
        for command in (f"serve {pq_key(1)}", "pq", pq_key(1), "serve pq"):
            self.assertEqual(self.gate(command), self.gate_mod.EXIT_REFUSED)
        self.assertEqual(self.files(), before)

    def test_two_macs_offering_one_key_at_once_get_it_for_one(self):
        import threading
        self.add_other()
        for _ in range(5):
            results, barrier = {}, threading.Barrier(2)

            def offer(peer_id):
                peer = self.entry(peer_id)
                barrier.wait()
                results[peer_id] = self.accept(pq_key(1), link_peer=peer)

            threads = [threading.Thread(target=offer, args=(i,)) for i in (PEER_ID, OTHER_ID)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10)
            holders = [i for i in (PEER_ID, OTHER_ID) if self.entry(i)["pq_public_key"]]
            self.assertEqual(len(holders), 1)
            self.assertEqual([i for i, r in results.items() if r["refused"]],
                             [i for i in (PEER_ID, OTHER_ID) if i not in holders])
            self.edit(holders[0], pq_public_key=None, pq_key_pending=None, pq_key_source=None)

    def test_a_key_claimed_by_another_mac_can_be_freed(self):
        self.add_other()
        self.accept(pq_key(5), peer_id=PEER_ID)  # really OTHER_ID's key
        line = self.lines(OTHER_ID)
        self.assertEqual(self.accept(pq_key(5), peer_id=OTHER_ID)["refused"], ["key"])
        self.assertEqual(self.lines(OTHER_ID), line)
        peers.remove_peer(PEER_ID)
        self.accept(pq_key(5), peer_id=OTHER_ID)
        self.assertEqual(self.entry(OTHER_ID)["pq_public_key"], pq_key(5))

    # the two lines
    def test_a_pending_key_has_a_second_line_and_a_confirmed_one_the_only_line(self):
        first = self.ak.read_text().rstrip("\n")
        line = first.replace("restrict,", 'from="192.0.2.0/24",restrict,').replace(GATE, "/other/agentboard")
        self.ak.write_text(f"# a\n{line}\n# b")
        self.accept(pq_key(1), pq_key(2))
        self.assertTrue(peers.reconcile_trust())
        new = line.replace(fake_key(1), pq_key(1)).replace(f'{PEER_ID}"', f'{PEER_ID} pq"')
        self.assertEqual(self.ak.read_text(), f"# a\n{line}\n{new}\n# b")
        self.assertEqual(peers.known_host_keys(PEER_ID), [fake_key(2), pq_key(2)])
        before = self.files()
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.files(), before)
        self.edit(pq_key_pending=None, pq_host_pending=None)
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.ak.read_text(), f"# a\n{new}\n# b")
        self.assertEqual(peers.known_host_keys(PEER_ID), [pq_key(2)])

    def test_a_line_whose_command_was_edited_is_left_alone(self):
        self.accept(pq_key(1))
        self.ak.write_text(self.ak.read_text().replace(f'{PEER_ID}"', f'{PEER_ID} --mine"', 1))
        before = self.ak.read_bytes()
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.ak.read_bytes(), before)
        self.assertIn("pq_line_unrecognised", self.log())

    def test_a_mac_without_a_line_gets_neither(self):
        self.ak.write_bytes(b"# none\n")
        self.accept(pq_key(1))
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.ak.read_bytes(), b"# none\n")

    def test_allow_opening_changes_both_lines_of_a_pending_mac(self):
        self.store_both()
        peers.set_peer(PEER_ID, allow_open=False, bin_path=GATE)
        self.assertEqual(self.lines(), [(fake_key(1), False), (pq_key(1), True)])
        self.assertNotIn(b"pty", self.ak.read_bytes())
        peers.set_peer(PEER_ID, allow_open=True, bin_path=GATE)
        self.assertEqual(self.ak.read_bytes().count(b"restrict,pty,"), 2)

    # proof of the client key
    def test_a_login_under_the_pq_line_confirms_the_key(self):
        self.accept(pq_key(1))
        self.gate("nonsense", via="pq")  # no such line yet
        self.assertTrue(self.entry()["pq_key_pending"])
        peers.reconcile_trust()
        self.gate("nonsense")  # the Ed25519 line
        self.assertTrue(self.entry()["pq_key_pending"])
        self.assertEqual(self.gate("nonsense", via="pq"), self.gate_mod.EXIT_REFUSED)
        entry = self.entry()
        self.assertFalse(entry["pq_key_pending"])
        self.assertIsNotNone(entry["pq_key_at"])
        self.assertIn("pq_key_confirmed", self.log())
        stamp = peers.config_file().stat().st_mtime_ns
        self.gate("nonsense", via="pq")
        self.assertEqual(peers.config_file().stat().st_mtime_ns, stamp)

    def test_a_pq_line_with_another_key_proves_nothing(self):
        self.store_both()
        self.ak.write_text(self.ak.read_text().replace(pq_key(1), pq_key(3)))
        self.gate("serve x", via="pq")
        self.assertTrue(self.entry()["pq_key_pending"])

    def test_an_unwritable_config_never_stops_the_verb(self):
        self.store_both()
        insert_session(self.conn, session_id="s1")
        with mock.patch.object(peers, "update_config", side_effect=OSError(28, "full")), \
                mock.patch.object(self.gate_mod, "_mark", return_value=0):
            self.assertEqual(self.gate("mark claude s1 done", via="pq"), 0)
        self.assertTrue(self.entry()["pq_key_pending"])

    def _serve_until(self, change):
        """How many waits a `serve` without the word lasts (6: to the end)."""
        steps = []

        def wait():
            steps.append(1)
            if len(steps) == 2:
                change()
                os.utime(peers.config_file())
            return len(steps) > 5

        self.gate_mod.serve(self.entry(), out=io.StringIO(), wait=wait, detect=lambda c: None,
                            own_keys=lambda: {"capable": False, "key": None, "host_key": None})
        return len(steps)

    def test_a_stream_ends_once_when_its_pq_line_appears(self):
        self.accept(pq_key(1))
        self.assertEqual(self._serve_until(peers.reconcile_trust), 2)
        self.assertEqual(self._serve_until(lambda: None), 6)  # the line was there from the start

    # proof of the host key
    def test_the_host_key_is_confirmed_by_a_trial_that_delivers_a_line(self):
        from agentboard import peer_cli
        self.start()
        self.assertEqual(self.proc.host_type, "ssh-ed25519")
        self.deliver(pq_key(1), pq_key(2))
        self.sync.tick()
        self.assertEqual([p.host_type for p in self.procs], ["ssh-ed25519", "ssh-mldsa44-ed25519"])
        self.assertTrue(self.procs[0].terminated)
        self.assertIn("HostKeyAlgorithms=ssh-ed25519", peer_cli.ssh_argv(self.entry(), "mark x"))
        self.deliver(pq_key(1), pq_key(2))
        entry = self.entry()
        self.assertFalse(entry["pq_host_pending"])
        self.assertIsNotNone(entry["pq_host_at"])
        self.sync.tick()
        self.assertEqual(peers.known_host_keys(PEER_ID), [pq_key(2)])
        self.assertEqual(len(self.procs), 2)  # confirming restarts nothing
        self.assertEqual(self.cache()["status"], "online")
        # From here on a failure is an ordinary one, with no way back to Ed25519.
        self.finish(b"Unable to negotiate with 192.0.2.1 port 22: no matching host key type found. "
                    b"Their offer: ssh-ed25519")
        self.sync.tick()
        self.assertEqual((self.cache()["status"], self.cache()["error_kind"]), ("offline", "host_key"))
        self.assertEqual(len(self.procs), 2)
        self.advance(5)
        self.assertEqual(self.proc.host_type, "ssh-mldsa44-ed25519")

    def test_a_failed_trial_is_no_outage_and_is_tried_again_later(self):
        for error in (b"no matching host key type found", b"Host key verification failed."):
            with self.subTest(error=error):
                self.add()
                self.procs.clear()
                self.start()
                self.deliver(None, pq_key(2))
                self.sync.tick()
                self.finish(error)
                self.sync.tick()
                self.assertEqual([p.host_type for p in self.procs],
                                 ["ssh-ed25519", "ssh-mldsa44-ed25519", "ssh-ed25519"])
                self.assertEqual(self.cache()["status"], "online")
                self.assertEqual(self.cache()["pq"]["host_trial_error"], "host_key")
                self.assertEqual(self.link().backoff, self.sync_mod.BACKOFF_START_SECS)
                self.deliver(None, pq_key(2))
                self.assertEqual(self.cache()["pq"]["host_trial_error"], "host_key")
                self.advance(self.sync_mod.PQ_TRIAL_RETRY_SECS - 1)
                self.assertEqual(len(self.procs), 3)
                with mock.patch.object(self.sync, "_failed", side_effect=AssertionError):
                    self.advance(1)
                self.sync.tick()
                self.assertEqual(len(self.procs), 4)
                self.assertEqual(self.proc.host_type, "ssh-mldsa44-ed25519")
                self.assertEqual(self.cache()["status"], "online")
                self.deliver(None, pq_key(2))
                self.assertFalse(self.entry()["pq_host_pending"])
                self.assertIsNone(self.cache()["pq"]["host_trial_error"])

    def test_once_makes_no_trial(self):
        self.accept(None, pq_key(2))
        self.start(once=True, ticks=2)
        self.assertEqual([p.host_type for p in self.procs], ["ssh-ed25519"])

    # interruptions
    def test_every_interrupted_step_converges(self):
        both, pins = [(fake_key(1), False), (pq_key(1), True)], [fake_key(2), pq_key(2)]
        self.accept(pq_key(1), pq_key(2))          # stored, no second lines
        self.assertEqual((self.lines(), peers.known_host_keys(PEER_ID)), (both[:1], pins[:1]))
        peers.reconcile_trust()
        self.assertEqual((self.lines(), peers.known_host_keys(PEER_ID)), (both, pins))
        peers.reconcile_trust()                    # no login yet: both stay
        self.assertEqual((self.lines(), peers.known_host_keys(PEER_ID)), (both, pins))
        self.edit(pq_key_pending=None, pq_host_pending=None)  # confirmed, old ones still there
        peers.reconcile_trust()
        self.assertEqual((self.lines(), peers.known_host_keys(PEER_ID)), (both[1:], pins[1:]))

    def test_storing_and_confirming_at_once_lose_neither(self):
        import threading
        self.accept(pq_key(1))
        peers.reconcile_trust()
        peer = self.entry()
        threads = [threading.Thread(target=peers.confirm_pq_login, args=(PEER_ID,)),
                   threading.Thread(target=self.accept, kwargs={"host_key": pq_key(2), "link_peer": peer})]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        entry = self.entry()
        self.assertFalse(entry["pq_key_pending"])
        self.assertEqual((entry["pq_host_key"], entry["pq_host_pending"]), (pq_key(2), True))

    # other Macs
    def test_an_older_agentboard_changes_nothing(self):
        from agentboard import peer_cli
        before = self.files()
        self.start()
        self.deliver(raw=export_line())
        self.sync.tick()
        self.assertEqual(self.files()[:2], before[:2])
        self.assertFalse(peer_cli._peer_pq(self.entry(), True, True, self.cache())[2])

    def test_pairing_again_by_code_wins_over_what_sync_stored(self):
        self.store_both()
        self.add_v2(pq_key=pq_key(3), pq_host_key=pq_key(4))
        entry = self.entry()
        self.assertEqual((entry["pq_public_key"], entry["pq_key_source"], entry["pq_key_pending"]),
                         (pq_key(3), "code", False))
        self.assertEqual(self.lines(), [(pq_key(3), True)])
        self.add()
        self.assertIsNone(self.entry()["pq_public_key"])
        self.accept(pq_key(3))
        self.assertTrue(self.entry()["pq_key_pending"])

    def test_an_older_gate_keeps_the_ed25519_line_until_it_is_updated(self):
        self.accept(pq_key(1))
        before = self.ak.read_bytes()
        self.patch(peers, "gate_takes_pq", lambda argv, run=None: False)
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.ak.read_bytes(), before)
        self.assertIn("pq_gate_too_old", self.log())
        asked = []
        self.patch(peers, "gate_takes_pq", lambda argv, run=None: asked.append(list(argv)) or True)
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(asked, [[GATE, "peer-gate"]])
        self.assertEqual(self.lines(), [(fake_key(1), False), (pq_key(1), True)])

    def test_an_unwritable_authorized_keys_holds_back_neither_link_nor_trial(self):
        self.start()
        with mock.patch.object(peers, "_rewrite_authorized_keys", side_effect=OSError(13, "denied")):
            self.deliver(pq_key(1), pq_key(2))
            self.sync.tick()
            self.assertEqual(self.lines(), [(fake_key(1), False)])
            self.assertEqual(peers.known_host_keys(PEER_ID), [fake_key(2), pq_key(2)])
            self.assertEqual(self.proc.host_type, "ssh-mldsa44-ed25519")
            self.finish(b"no matching host key type found")
            self.sync.tick()
            self.assertEqual(self.proc.host_type, "ssh-ed25519")
            self.deliver(pq_key(1), pq_key(2))
            self.assertEqual(self.cache()["status"], "online")

    def test_an_unknown_capability_with_a_pending_host_key_still_connects(self):
        self.accept(None, pq_key(2))
        self.can(None)
        self.start()
        self.assertEqual(self.proc.host_type, "ssh-ed25519")

    def test_a_failed_store_keeps_the_line_and_is_tried_again(self):
        self.start()
        for error in (OSError(28, "full"), peers.MalformedConfigError("x")):
            with mock.patch.object(peers, "update_config", side_effect=error):
                self.deliver(pq_key(1), pq_key(2))
            self.assertEqual((self.cache()["status"], len(self.cache()["sessions"])), ("online", 1))
            self.assertIsNone(self.cache()["error"])
            self.assertIsNone(self.entry()["pq_public_key"])
        self.deliver(pq_key(1), pq_key(2))
        self.assertEqual(self.entry()["pq_public_key"], pq_key(1))
        self.sync.tick()  # the trial
        with mock.patch.object(peers, "update_config", side_effect=OSError(28, "full")):
            self.deliver(pq_key(1), pq_key(2))
        self.assertTrue(self.entry()["pq_host_pending"])
        self.assertEqual(self.cache()["status"], "online")
        self.deliver(pq_key(1), pq_key(2))
        self.assertFalse(self.entry()["pq_host_pending"])

    def test_a_leftover_line_is_shown_and_dropped_by_the_periodic_check(self):
        from agentboard import peer_cli
        self.store_both()
        self.edit(pq_key_pending=None, pq_host_pending=None)
        self.start()
        self.assertEqual(self.lines(), [(pq_key(1), True)])
        peers.authorize(PEER_ID, [fake_key(1), pq_key(1)], True, GATE)
        auth, pq, _ = peer_cli._peer_pq(self.entry(), True, True, None)
        self.assertEqual((auth, pq["key"]["state"]), ("mixed", "cleanup"))
        self.advance(self.sync_mod.RECONCILE_SECS)
        self.assertEqual(self.lines(), [(pq_key(1), True)])

    # a gate process from before the other Mac's update
    def test_a_line_without_the_field_reopens_the_connection_after_a_while(self):
        self.start()
        self.deliver(raw=export_line())
        self.advance(self.sync_mod.PQ_LEGACY_RECONNECT_SECS - 1)
        self.assertEqual(len(self.procs), 1)
        with mock.patch.object(self.sync, "_failed", side_effect=AssertionError):
            self.advance(1)
            self.sync.tick()
        self.assertEqual(len(self.procs), 2)
        self.assertTrue(self.procs[0].terminated)
        self.assertEqual(self.cache()["status"], "online")
        self.assertEqual(self.link().backoff, self.sync_mod.BACKOFF_START_SECS)
        self.deliver(pq_key(1))
        self.assertEqual(self.entry()["pq_public_key"], pq_key(1))

    def test_a_current_gate_or_an_incapable_mac_reopens_nothing(self):
        self.start()
        self.deliver()  # a `pq` object with nulls
        self.advance(5000)
        self.assertEqual(len(self.procs), 1)
        self.deliver(raw=export_line())
        for value in (False, None):
            self.can(value)
            self.advance(5000)
        self.assertEqual(len(self.procs), 1)

    def test_a_line_of_an_ended_connection_stores_nothing(self):
        self.start()
        link, old = self.link(), self.link().generation
        self.deliver(raw=export_line())
        self.advance(self.sync_mod.PQ_LEGACY_RECONNECT_SECS)
        before = self.files()
        self.assertFalse(self.sync.handle_line(link, self.line(pq_key(1)), old))
        self.assertEqual(self.files(), before)

    # windows still on the old key
    def _table(self, rows):
        out = "".join(f"{pid} {ppid} {stat} {command}\n" for pid, ppid, stat, command in rows)
        return lambda argv, **kw: done(argv, 0, out)

    def test_the_count_of_old_windows_here(self):
        from agentboard import peer_windows
        gate = f"/usr/bin/python3 /x/agentboard peer-gate {PEER_ID}"
        rows = [(10, 1, "Ss", f"zsh -c '/x/agentboard' peer-gate {PEER_ID}"), (11, 10, "S", gate),
                (12, 11, "Ss", "tmux attach"),                         # a window
                (20, 1, "S", gate + " pq"), (21, 20, "Ss", "tmux"),    # on the new key
                (30, 1, "S", gate), (31, 30, "S", "ps"),                # a serve and its probe
                (40, 1, "S", gate.replace(PEER_ID, OTHER_ID)), (41, 40, "Ss", "tmux"),
                (50, 1, "Z", gate), (51, 50, "Ss", "tmux")]
        leads = lambda pid: pid in (12, 21, 41, 51)
        seen = []
        table = self._table(rows)
        run = lambda argv, **kw: seen.append(argv) or table(argv, **kw)
        self.assertEqual(peer_windows.count_old_gates(PEER_ID, run, leads), 1)
        self.assertIn(str(os.getuid()), seen[0])  # this user's processes only
        self.assertIsNone(peer_windows.count_old_gates(PEER_ID, lambda a, **k: done(a, 1), leads))
        self.assertIsNone(peer_windows.count_old_gates(
            PEER_ID, mock.Mock(side_effect=subprocess.TimeoutExpired("ps", 5)), leads))

    def _counts(self, results, via=None):
        """The old_key_windows of each line sent while the count goes through
        `results`, one scan interval apart."""
        clock, results = {"t": 0.0}, iter(results)

        def wait():
            clock["t"] += peers.HEARTBEAT_SECS
            return clock["t"] >= 3 * peers.HEARTBEAT_SECS

        out = io.StringIO()
        self.gate_mod.serve(self.entry(), out=out, wait=wait, clock=lambda: clock["t"],
                            detect=lambda c: None, via="pq", count_windows=lambda i: next(results),
                            own_keys=lambda: {"capable": False, "key": None, "host_key": None})
        return [json.loads(l)["pq"]["old_key_windows"] for l in out.getvalue().splitlines()]

    def test_the_count_is_sent_only_when_the_old_key_is_refused_here(self):
        self.store_both()
        never = iter(())
        self.assertEqual(self._counts(never), [None] * 3)      # pending
        self.edit(pq_key_pending=None)
        self.assertEqual(self._counts(never), [None] * 3)      # the Ed25519 line is still there
        self.can(True, inbound=False)
        peers.reconcile_trust()
        self.assertEqual(self._counts(never), [None] * 3)      # ... on purpose
        self.can(True)
        self.patch(peers, "gate_takes_pq", lambda argv, run=None: False)
        peers.reconcile_trust()
        self.assertEqual(self._counts(never), [None] * 3)
        self.patch(peers, "gate_takes_pq", lambda argv, run=None: True)
        peers.reconcile_trust()
        self.assertEqual(self._counts([None, 2, None]), [None, 2, 2])  # a failed scan repeats

    def _window(self, sid="s1", started=-100, pid=100, verb="attach", pq_host=False, peer_id=PEER_ID):
        return {"peer_id": peer_id, "verb": verb, "tool": "claude", "session_id": sid, "pid": pid,
                "started": peers.now_iso(NOW + timedelta(seconds=started)), "pq_host": pq_host}

    def listed(self):
        return [w["session_id"] for w in self.cache().get("old_windows") or []]

    def test_the_windows_this_mac_has_open(self):
        from agentboard import peer_cli, peer_windows
        fake_ssh_files()
        peers.pq_key_path().write_text("x")
        peer = {**self.entry(), "pq_host_key": pq_key(2)}
        argvs = [peer_cli.ssh_argv(peer, "attach claude new-1", tty=True),
                 # As the version before post-quantum keys built it.
                 [a for a in peer_cli.ssh_argv(peer, "resume codex old-1", tty=True, capable=False)
                  if not a.startswith(("HostKeyAlgorithms", "KexAlgorithms"))],
                 peer_cli.ssh_argv(peer, "serve"), peer_cli.ssh_argv(peer, "focus claude s1"),
                 ["/usr/bin/ssh", "somewhere", "attach claude x"], ["/usr/bin/vim", "notes -- a attach claude x"]]
        self.assertIn(" ", str(peers.key_path()))
        # `-o` pairs whose value was taken out above go with it.
        old = argvs[1]
        argvs[1] = [a for i, a in enumerate(old) if not (a == "-o" and old[i + 1] == "-o")]
        out = "".join(f"  {100 + i} Wed Dec 16 01:0{9 - i}:00 2026     {' '.join(argv)}\n"
                      for i, argv in enumerate(argvs))
        env = {}
        windows = peer_windows.ssh_windows(lambda argv, **kw: env.update(kw["env"]) or done(argv, 0, out))
        self.assertEqual([(w["peer_id"], w["verb"], w["tool"], w["session_id"], w["pid"], w["pq_host"])
                          for w in windows],
                         [(PEER_ID, "resume", "codex", "old-1", 101, False),
                          (PEER_ID, "attach", "claude", "new-1", 100, True)])
        self.assertEqual(windows[1]["started"], "2026-12-16T01:09:00.000000Z")
        self.assertEqual((env["LC_ALL"], env["TZ"]), ("C", "UTC"))
        self.assertIsNone(peer_windows.ssh_windows(lambda argv, **kw: done(argv, 1)))
        self.assertEqual([w["session_id"] for w in peer_windows.old_windows(windows, peer, True, None, None)],
                         ["old-1"])
        for changed in ({"pq_host_pending": True}, {"pq_host_key": None}):
            self.assertEqual(peer_windows.old_windows(windows, {**peer, **changed}, True, None, None), [])
        self.assertEqual(peer_windows.old_windows(windows, peer, False, None, None), [])

    def test_old_windows_are_listed_until_they_close(self):
        self.windows = [self._window("a", -300, 1), self._window("b", -200, 2, "resume"),
                        self._window("c", -100, 3), self._window("x", -400, 4, peer_id=OTHER_ID)]
        self.start()
        self.deliver(windows=2)  # this Mac holds no key of that one: its count alone decides
        self.advance(15)
        self.assertEqual(self.listed(), ["a", "b"])
        self.assertEqual(set(self.cache()["old_windows"][0]), {"verb", "tool", "session_id", "pid", "started"})
        [row] = [p for p in peers.remote_entries(peers.load_config(), NOW)[1]]
        self.assertEqual([w["session_id"] for w in row["old_windows"]], ["a", "b"])
        self.finish()
        self.windows = self.windows[1:]
        self.advance(15)  # offline now
        self.assertEqual(self.cache()["status"], "offline")
        self.assertEqual(self.listed(), ["b", "c"])
        self.windows = None
        self.advance(15)
        self.assertEqual(self.listed(), ["b", "c"])  # ps failed
        self.windows = []
        self.advance(15)
        self.assertEqual(self.listed(), [])

    def test_a_window_opened_again_is_never_listed_however_stale_the_count(self):
        self.windows = [self._window("a", -300, 1)]
        self.start()
        self.deliver(windows=1)
        since = self.cache()["old_key_since"]
        self.advance(15)
        self.assertEqual(self.listed(), ["a"])
        self.windows = [self._window("a", 20, 9)]  # closed and opened again
        for _ in range(3):
            self.advance(15)
            self.deliver(windows=1)
            self.assertEqual(self.listed(), [])
        self.assertEqual(self.cache()["old_key_since"], since)
        self.start()  # peer-sync restarted
        self.deliver(windows=1)
        self.advance(15)
        self.assertEqual((self.cache()["old_key_since"], self.listed()), (since, []))
        self.deliver(raw=export_line())  # no `pq` object: neither changes
        self.assertEqual((self.cache()["old_key_windows"], self.cache()["old_key_since"]), (1, since))
        self.deliver(windows=None)
        self.assertIsNone(self.cache()["old_key_since"])

    def test_a_scan_that_finds_the_same_writes_no_cache_file(self):
        self.windows = [self._window("a")]
        self.start()
        self.deliver(windows=1)
        self.advance(15)
        stamp = peers.cache_path(PEER_ID).stat().st_mtime_ns
        self.advance(15)
        self.assertEqual(peers.cache_path(PEER_ID).stat().st_mtime_ns, stamp)

    def test_no_scan_runs_while_no_window_can_be_old(self):
        self.start()
        self.sync.scan_windows = mock.Mock(side_effect=AssertionError)
        self.deliver(windows=0)
        self.advance(15)
        self.advance(15)

    def test_a_host_key_this_mac_cannot_use_marks_no_window(self):
        self.add_v2()
        self.windows = [self._window("a")]
        self.can(False)
        self.start()
        self.deliver()
        self.advance(15)
        self.assertEqual(self.listed(), [])

    def test_the_snapshot_starts_no_process(self):
        peers.write_cache(PEER_ID, {"sessions": [], "received_at": peers.now_iso(NOW), "old_windows": [
            {k: v for k, v in self._window("a").items() if k not in ("peer_id", "pq_host")},
            {"verb": "serve"}, "x", None]})
        with mock.patch("subprocess.run", side_effect=AssertionError), \
                mock.patch("subprocess.Popen", side_effect=AssertionError):
            [row] = peers.remote_entries(peers.load_config(), NOW)[1]
        self.assertEqual([w["session_id"] for w in row["old_windows"]], ["a"])

    def test_the_count_with_real_processes(self):
        import pty
        import time
        from agentboard import peer_windows
        driver = self.tmp_path / "driver.py"
        driver.write_text(
            "import os, subprocess, sys\n"
            f"sys.path.insert(0, {str(SHIM.parents[1])!r})\n"
            "from agentboard import peer_gate\n"
            "if os.environ['HOW'] == 'plain':\n"
            "    subprocess.run(['/bin/sleep', '60'])\n"
            "else:\n"
            "    peer_gate.supervise(sys.argv[2], ['/bin/sleep', '60'], allowed=lambda: True,\n"
            "                        tty_fd=0 if os.environ['HOW'] == 'pty' else None)\n")

        def count(how, *words):
            master, slave = pty.openpty()
            proc = subprocess.Popen([sys.executable, str(driver), "peer-gate", PEER_ID, *words],
                                    env={**os.environ, "HOW": how}, stdin=slave, stdout=slave,
                                    stderr=slave, start_new_session=True)
            try:
                deadline = time.monotonic() + 10
                while not subprocess.run(["/usr/bin/pgrep", "-P", str(proc.pid), "sleep"],
                                         capture_output=True).stdout:
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.05)
                return peer_windows.count_old_gates(PEER_ID)
            finally:
                kids = subprocess.run(["/usr/bin/pgrep", "-P", str(proc.pid)], capture_output=True, text=True)
                for pid in [int(p) for p in kids.stdout.split()] + [proc.pid]:
                    _kill_quietly(pid)
                proc.wait(timeout=10)
                os.close(master)
                os.close(slave)

        self.assertEqual(count("pty"), 1)
        self.assertEqual(count("no pty"), 1)
        self.assertEqual(count("pty", "pq"), 0)
        self.assertEqual(count("plain"), 0)

    def test_an_open_window_survives_the_switch(self):
        child = subprocess.Popen(["/bin/sleep", "60"])
        self.addCleanup(lambda: (child.poll() is None and child.kill(), child.wait()))
        steps = [lambda: None, lambda: self.store_both(), lambda: peers.confirm_pq_login(PEER_ID),
                 peers.reconcile_trust, lambda: self.assertIsNone(child.poll()),
                 lambda: peers.set_peer(PEER_ID, allow_open=False, bin_path=GATE)]
        done_steps = []

        def allowed():
            if steps:
                steps.pop(0)()
                done_steps.append(self.gate_mod.open_allowed(PEER_ID, public_key=fake_key(1)))
                return done_steps[-1]
            return False

        with mock.patch("sys.stderr"):
            self.gate_mod.supervise(PEER_ID, ["x"], allowed=allowed, spawn=lambda argv: child, poll_secs=0.02)
        self.assertEqual(done_steps, [True] * 5 + [False])
        self.assertEqual(self.lines(), [(pq_key(1), True)])


class PqLoopbackTests(AgentBoardTestCase):
    """The real ssh, sshd and ssh-keygen over loopback, through ssh_argv. As
    in LoopbackSshd.pair, this Mac's own keys stand in for the peer's."""

    def setUp(self):
        real, self.real_inbound = peers.pq_capable, peers.inbound_capable
        super().setUp()
        require_pq_kex(self)
        listed = subprocess.run(["/usr/bin/ssh", "-Q", "key"], capture_output=True, text=True, timeout=10)
        if peers.PQ_KEY_TYPE not in listed.stdout.split():
            self.skipTest(f"/usr/bin/ssh has no {peers.PQ_KEY_TYPE}")
        self.patch(peers, "pq_capable", real)
        self.patch(peers, "inbound_capable", lambda run=None: True)
        peers._verified_pq_pairs.clear()

    def serve(self, *host_key_types):
        """An sshd paired by a v1 code, and this Mac's post-quantum key made."""
        sshd = LoopbackSshd(self, host_key_types=host_key_types)
        sshd.pair()
        sshd.start()
        self.own = peers.ensure_pq_keypair()
        self.assertTrue(peers.valid_pq_key(self.own))
        return sshd

    def both(self):
        return self.serve("ed25519", peers.PQ_KEYGEN_TYPE)

    def host_key(self, sshd):
        return sshd.public(sshd.host_keys[peers.PQ_KEYGEN_TYPE])

    def store(self, **fields):
        def mutate(data):
            data["peers"][0].update(fields)
        peers.update_config(mutate)

    def kind(self, result):
        from agentboard import peer_sync
        self.assertEqual(result.returncode, 255, result.stderr)
        return peer_sync._friendly_error(result.stderr)[1]

    def assert_gate(self, result, pq):
        self.assertEqual((result.returncode, result.stderr), (0, ""))
        word = "pq " if pq else ""
        self.assertEqual(result.stdout, f"gate-ok peer-gate {PEER_ID} {word}serve home={self.fake_home}\n")

    def test_the_real_sshd_settings_are_read(self):
        # Read-only: `sshd -G` prints this Mac's settings and opens no port.
        try:
            shown = subprocess.run([peers.SSHD_BIN, "-G"], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            self.skipTest(f"sshd can't run: {exc}")
        if shown.returncode != 0:
            self.skipTest(f"sshd -G failed: {shown.stderr}")
        # What it prints is this Mac's own choice; the test is that it is read right.
        accepted = re.search(r"(?im)^pubkeyacceptedalgorithms (\S+)$", shown.stdout)
        if accepted is None:
            self.skipTest("sshd -G prints no PubkeyAcceptedAlgorithms")
        self.assertIs(self.real_inbound(), peers.PQ_KEY_TYPE in accepted[1].split(","))
        log = self.agentboard_home / "agentboard.log"
        self.assertNotIn("sshd_config_unread", log.read_text() if log.exists() else "")

    def test_both_sides_post_quantum(self):
        sshd = self.both()
        self.store(pq_public_key=self.own, pq_host_key=self.host_key(sshd))
        self.assertTrue(peers.reconcile_trust())
        self.assert_gate(sshd.call(), pq=True)
        self.assertEqual(sshd.accepted(), ["MLDSA44-ED25519"])

    def test_no_quiet_fall_back_to_the_ed25519_key(self):
        sshd = self.serve("ed25519")
        self.store(pq_public_key=self.own)
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.kind(sshd.call(capable=False)), "auth")
        self.assertEqual(sshd.accepted(), [])

    def test_a_mac_that_authorizes_only_the_ed25519_key(self):
        sshd = self.serve("ed25519")
        self.assert_gate(sshd.call(), pq=False)
        self.assertEqual(sshd.accepted(), ["ED25519"])

    def test_a_pinned_post_quantum_host_key_the_server_lacks(self):
        sshd = self.serve("ed25519")
        self.store(pq_host_key=sshd.public(sshd.keygen("another", peers.PQ_KEYGEN_TYPE)))
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.kind(sshd.call()), "host_key")

    def test_a_v1_entry_and_a_server_with_both_host_keys(self):
        self.assert_gate(self.both().call(), pq=False)

    def test_an_interrupted_pairing_connects_before_and_after_the_repair(self):
        sshd = self.both()
        peers.authorize(PEER_ID, [self.own], False, str(sshd.stub))
        self.assert_gate(sshd.call(), pq=True)
        self.assertTrue(peers.reconcile_trust())
        self.assert_gate(sshd.call(), pq=False)

    def test_the_whole_switch(self):
        from agentboard import peer_sync
        sshd = self.both()
        sync = peer_sync.PeerSync(spawner=lambda peer, argv: FakeProc(), wall=lambda: NOW,
                                  min_line_secs=0, scan_windows=lambda: [])
        sync.reload(force=True)
        link = sync.links[PEER_ID]
        line = export_line(pq={"key": self.own, "host_key": self.host_key(sshd), "old_key_windows": None})
        # The peer's key is this Mac's own here, which is refused otherwise.
        with mock.patch.object(peers, "own_pq_key", return_value=None):
            self.assertTrue(sync.handle_line(link, line))
        self.assertTrue(peers.reconcile_trust())
        self.assert_gate(sshd.call(), pq=True)
        self.assert_gate(sshd.call(capable=False), pq=False)
        peers.confirm_pq_login(PEER_ID)
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.kind(sshd.call(capable=False)), "auth")
        self.assert_gate(sshd.call(trial=True), pq=True)
        peers.confirm_pq_host(PEER_ID, self.host_key(sshd))
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(peers.known_host_keys(PEER_ID), [self.host_key(sshd)])
        self.assert_gate(sshd.call(), pq=True)

    def test_a_pending_host_key_that_is_not_the_servers(self):
        sshd = self.both()
        other = sshd.public(sshd.keygen("another", peers.PQ_KEYGEN_TYPE))
        self.store(pq_host_key=other, pq_host_pending=True)
        self.assertTrue(peers.reconcile_trust())
        self.assertEqual(self.kind(sshd.call(trial=True)), "host_key")
        self.assert_gate(sshd.call(), pq=False)

    def test_the_real_keygen_repairs_a_mismatched_public_file(self):
        key = peers.ensure_pq_keypair()
        private = peers.pq_key_path().read_bytes()
        peers.pq_key_path().with_suffix(".pub").write_text(pq_key(9) + "\n")
        self.assertEqual(peers.ensure_pq_keypair(), key)
        self.assertEqual(peers.own_pq_key(), key)
        self.assertEqual(peers.pq_key_path().read_bytes(), private)
