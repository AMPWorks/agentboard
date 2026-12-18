# SPDX-FileCopyrightText: 2026 AMP Works, LLC
# SPDX-License-Identifier: Apache-2.0

import json
import sqlite3
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agentboard import notes
from tests.helpers import AgentBoardTestCase

CORPUS = Path(__file__).resolve().parent / "fixtures" / "stop-corpus.jsonl"

T1 = "2026-10-20T10:00:00.000000Z"
T2 = "2026-10-20T11:00:00.000000Z"
T3 = "2026-10-20T12:00:00.000000Z"


def open_notes(conn):
    return conn.execute(
        "SELECT * FROM notes WHERE dismissed_at IS NULL ORDER BY id"
    ).fetchall()


class CorpusTests(unittest.TestCase):
    def test_corpus_replay_matches_expected_kinds(self):
        rows = [json.loads(line) for line in CORPUS.read_text().splitlines() if line.strip()]
        self.assertGreaterEqual(len(rows), 40)
        mismatches = []
        for row in rows:
            got = notes.classify(
                row["text"], unattended=row["unattended"],
                seen_refs=set(row.get("seen_refs", ())),
            )
            if got != row["expected"]:
                mismatches.append((row["why"], got, row["expected"]))
        self.assertEqual(mismatches, [])

    def test_corpus_covers_every_outcome(self):
        rows = [json.loads(line) for line in CORPUS.read_text().splitlines() if line.strip()]
        self.assertEqual(
            {row["expected"] for row in rows}, {"needs_you", "update", "error", None}
        )


class ClassifyTests(unittest.TestCase):
    MILESTONE = (
        "Opened PR #31 for the fade task and pushed the follow-up commit. " * 8
    ).strip()

    def test_attended_marker_is_needs_you(self):
        self.assertEqual(
            notes.classify("USER_ACTION: approve the plan", unattended=False), "needs_you"
        )

    def test_attended_long_milestone_is_not_kept(self):
        self.assertGreaterEqual(len(self.MILESTONE), 400)
        self.assertIsNone(notes.classify(self.MILESTONE, unattended=False))

    def test_unattended_long_milestone_is_update(self):
        self.assertEqual(notes.classify(self.MILESTONE, unattended=True), "update")

    def test_bold_api_error_is_error(self):
        self.assertEqual(
            notes.classify("**API Error**: Can't reach the API", unattended=True), "error"
        )
        self.assertEqual(
            notes.classify("API Error: Can't reach the API", unattended=True), "error"
        )

    def test_marker_config_override(self):
        text = "NEEDS HUMAN: rotate the token"
        self.assertIsNone(notes.classify(text, unattended=False))
        config = {"note_markers": ["NEEDS HUMAN:"]}
        self.assertEqual(
            notes.classify(text, markers=notes.markers(config), unattended=False),
            "needs_you",
        )
        # The default marker no longer counts once overridden.
        self.assertIsNone(
            notes.classify("USER_ACTION: x", markers=notes.markers(config), unattended=False)
        )

    def test_empty_marker_list_disables_markers(self):
        self.assertIsNone(
            notes.classify("USER_ACTION: x", markers=notes.markers({"note_markers": []}),
                           unattended=False)
        )

    def test_default_markers_and_prefixes(self):
        self.assertEqual(notes.markers({}), ("USER_ACTION:",))
        self.assertEqual(notes.unattended_prefixes({}), ("# Autonomous loop",))
        self.assertEqual(notes.markers({"note_markers": "bad"}), ("USER_ACTION:",))

    def test_unattended_prefix_override(self):
        prompt = "[cron] nightly sweep"
        self.assertFalse(notes.is_unattended(prompt, notes.unattended_prefixes({})))
        prefixes = notes.unattended_prefixes({"note_unattended_prefixes": ["[cron]"]})
        self.assertTrue(notes.is_unattended(prompt, prefixes))
        self.assertFalse(notes.is_unattended("# Autonomous loop tick", prefixes))

    def test_default_unattended_prefix(self):
        prefixes = notes.unattended_prefixes({})
        self.assertTrue(notes.is_unattended("# Autonomous loop tick (dynamic pacing)\n\nRun", prefixes))
        self.assertFalse(notes.is_unattended("please fix the bug", prefixes))
        self.assertFalse(notes.is_unattended(None, prefixes))


class QuietFormTests(unittest.TestCase):
    QUIET = [
        "Nothing changed this tick.",
        "Nothing changed. PR #5 still needs you to post its review drafts.",
        "Nothing else changed: the plan still needs your approval.",
        "No changes since the last check.",
        "No change since the previous tick.",
        "Quiet tick, backoff window.",
        "Still quiet; nothing to act on.",
        "Still waiting on the human review of PR #9.",
        "Two things are still waiting on you:\n- **PR #5.** Approve it.\n- **Plan.** Approve it.",
        "Both items are still waiting on you: PR #5 and the lifecycle plan.",
        "PR #3 still needs your `/ack-tested` after you test the installed build.",
        "The export plan is still waiting for your approval.",
        "**PR #5 is still waiting on you.** Post its saved review drafts first.",
    ]

    def test_each_quiet_form_is_dropped(self):
        for text in self.QUIET:
            with self.subTest(text=text):
                self.assertIsNone(notes.classify(text, unattended=True))

    def test_long_quiet_restatement_without_news_is_dropped(self):
        text = ("Nothing changed this tick. PR #5 still needs you to post its saved review "
                "drafts, approve it and run the manual checks. " * 4)
        self.assertGreaterEqual(len(text), notes.UPDATE_MIN_CHARS)
        self.assertIsNone(notes.classify(text, unattended=True))

    def test_repair_or_bug_news_is_still_an_update(self):
        repair = ("Nothing changed this tick, but one repair: the cron-id marker had vanished "
                  "again, so I restored it and the handler is back on the local scope for the "
                  "next tick.")
        bug = ("Two things are still waiting on you. Separately I found a bug: the backoff "
               "timer read the wrong marker file, so it never fired on any of the submodule "
               "tasks at all.")
        for text in (repair, bug):
            with self.subTest(text=text):
                self.assertGreaterEqual(len(text), notes.NEWS_MIN_CHARS)
                self.assertEqual(notes.classify(text, unattended=True), "update")

    def test_short_news_word_stays_quiet(self):
        self.assertIsNone(notes.classify("Nothing changed; found nothing new.", unattended=True))

    def test_event_in_the_lead_sentence_is_not_a_restatement(self):
        self.assertEqual(
            notes.classify("Opened PR #12; it is waiting for your review.", unattended=True),
            "update",
        )
        self.assertEqual(
            notes.classify("PR #9 merged. The plan is still waiting on you.", unattended=True),
            "update",
        )

    def test_waiting_phrase_later_in_the_message_does_not_quiet_it(self):
        text = "Opened the export task's plan in Pending. PR #9 is still waiting on you."
        self.assertEqual(notes.classify(text, unattended=True), "update")


class SeenRefsTests(unittest.TestCase):
    def test_refs_normalization(self):
        self.assertEqual(
            notes.refs("PR #5, PRs #6 and #7, acme/Widgets#8, issue #9, abc#x"),
            {"#5", "#6", "#7", "widgets#8", "#9"},
        )
        self.assertEqual(notes.refs("no refs here, 3# or a#"), set())
        self.assertEqual(notes.refs(None), set())

    def test_first_mention_is_update_repeat_is_not(self):
        text = "The builder is still fixing PR #4's review findings."
        self.assertEqual(notes.classify(text, unattended=True), "update")
        self.assertEqual(notes.classify(text, unattended=True, seen_refs=set()), "update")
        self.assertIsNone(notes.classify(text, unattended=True, seen_refs={"#4"}))

    def test_event_word_counts_for_a_seen_ref(self):
        for text in ("PR #4 merged as abc1234.", "Opened PR #4.", "PR #4 is deployed.",
                     "CI went red on PR #4.", "Filed a follow-up for PR #4."):
            with self.subTest(text=text):
                self.assertEqual(
                    notes.classify(text, unattended=True, seen_refs={"#4"}), "update"
                )

    def test_new_ref_among_seen_ones_is_update(self):
        text = "Two subagents are in flight on PR #4 and PR #5."
        self.assertIsNone(notes.classify(text, unattended=True, seen_refs={"#4", "#5"}))
        self.assertEqual(notes.classify(text, unattended=True, seen_refs={"#4"}), "update")

    def test_status_word_with_only_seen_refs_is_dropped(self):
        text = "Tick: scope intact; PR #4 is ready for your review."
        self.assertEqual(notes.classify(text, unattended=True), "update")
        self.assertIsNone(notes.classify(text, unattended=True, seen_refs={"#4"}))
        # Without any reference a status word still counts.
        self.assertEqual(
            notes.classify("The export plan is in Pending.", unattended=True, seen_refs={"#4"}),
            "update",
        )

    def test_url_counts_for_a_seen_ref(self):
        text = "See https://github.com/acme/widgets/pull/4 for PR #4."
        self.assertEqual(notes.classify(text, unattended=True, seen_refs={"#4"}), "update")

    def test_long_message_with_seen_ref_is_still_update(self):
        text = ("The builder is still fixing PR #4's review findings in the sidebar layout. "
                * 5)
        self.assertGreaterEqual(len(text), notes.UPDATE_MIN_CHARS)
        self.assertEqual(notes.classify(text, unattended=True, seen_refs={"#4"}), "update")


class SessionRefsTests(AgentBoardTestCase):
    def test_session_refs_cover_open_and_dismissed_notes_of_that_session(self):
        self.conn.execute("BEGIN")
        notes.record_note(self.conn, "claude", "s1", "update", "Opened PR #4", "stop", T1)
        dismissed = notes.record_note(self.conn, "claude", "s1", "update",
                                      "Pushed acme#7", "stop", T2)
        notes.record_note(self.conn, "claude", "s2", "update", "Opened PR #9", "stop", T1)
        notes.dismiss(self.conn, T3, ids=[dismissed])
        self.conn.execute("COMMIT")
        self.assertEqual(notes.session_refs(self.conn, "claude", "s1"), {"#4", "acme#7"})
        self.assertEqual(notes.session_refs(self.conn, "codex", "s1"), set())


class FingerprintTests(unittest.TestCase):
    def test_same_request_with_different_timestamp_matches(self):
        a = notes.fingerprint("needs_you", "USER_ACTION: plan ready (2026-10-20T10:00:00Z), checked 10:15")
        b = notes.fingerprint("needs_you", "USER_ACTION: plan ready (2026-10-21T04:31:07Z), checked 04:40")
        self.assertEqual(a, b)

    def test_durations_and_tick_counts_are_ignored(self):
        a = notes.fingerprint("update", "Backing off 20 min after 3 ticks; PR #4 merged")
        b = notes.fingerprint("update", "Backing off 45 min after 7 ticks; PR #4 merged")
        self.assertEqual(a, b)

    def test_pr_numbers_stay_distinct(self):
        self.assertNotEqual(
            notes.fingerprint("update", "PR #12 merged"),
            notes.fingerprint("update", "PR #13 merged"),
        )

    def test_kind_is_part_of_the_key(self):
        self.assertNotEqual(
            notes.fingerprint("update", "PR #12 merged"),
            notes.fingerprint("needs_you", "PR #12 merged"),
        )

    def test_error_fingerprints_on_first_line_only(self):
        a = notes.fingerprint("error", "API Error: Can't reach the API. Retrying in 30 seconds.\nfirst detail")
        b = notes.fingerprint("error", "API Error: Can't reach the API. Retrying in 4 seconds.\nother detail")
        self.assertEqual(a, b)

    def test_only_first_200_normalized_chars_count(self):
        head = "x" * 200
        self.assertEqual(
            notes.fingerprint("update", head + " tail one"),
            notes.fingerprint("update", head + " tail two"),
        )


class RecordNoteTests(AgentBoardTestCase):
    def record(self, text="USER_ACTION: approve", kind="needs_you", now=T1, event_id=None,
               source="stop", session="s1"):
        self.conn.execute("BEGIN")
        note_id = notes.record_note(self.conn, "claude", session, kind, text, source, now,
                                    event_id=event_id)
        self.conn.execute("COMMIT")
        return note_id

    def test_insert_returns_id_and_stores_fields(self):
        note_id = self.record(event_id=7)
        (row,) = open_notes(self.conn)
        self.assertEqual(row["id"], note_id)
        self.assertEqual(row["kind"], "needs_you")
        self.assertEqual(row["count"], 1)
        self.assertEqual(row["event_id"], 7)
        self.assertEqual(row["last_event_id"], 7)
        self.assertEqual(row["ts"], T1)
        self.assertEqual(row["last_ts"], T1)
        self.assertEqual(row["source"], "stop")

    def test_repeat_bumps_count_and_last_ts(self):
        first = self.record(event_id=1)
        second = self.record(now=T2, event_id=2)
        self.assertEqual(first, second)
        (row,) = open_notes(self.conn)
        self.assertEqual(row["count"], 2)
        self.assertEqual(row["ts"], T1)
        self.assertEqual(row["last_ts"], T2)
        self.assertEqual(row["event_id"], 1)
        self.assertEqual(row["last_event_id"], 2)

    def test_older_replay_never_moves_note_backwards(self):
        self.record(now=T3, event_id=30)
        self.record(now=T1, event_id=10)
        (row,) = open_notes(self.conn)
        self.assertEqual(row["count"], 2)
        self.assertEqual(row["last_ts"], T3)
        self.assertEqual(row["last_event_id"], 30)
        self.assertEqual(row["ts"], T1)
        self.assertEqual(row["event_id"], 10)

    def test_newer_repeat_refreshes_text_older_replay_keeps_it(self):
        first = "API Error: Can't reach the API. Retrying in 1 seconds (attempt 1/10)"
        newer = "API Error: Can't reach the API. Retrying in 1 seconds (attempt 1/10)\nstill down"
        older = "API Error: Can't reach the API. Retrying in 1 seconds (attempt 1/10)\nolder body"
        self.record(text=first, kind="error", now=T2, event_id=20)
        self.record(text=newer, kind="error", now=T3, event_id=30)
        (row,) = open_notes(self.conn)
        self.assertEqual(row["text"], newer)
        self.record(text=older, kind="error", now=T1, event_id=10)
        (row,) = open_notes(self.conn)
        self.assertEqual(row["count"], 3)
        self.assertEqual(row["text"], newer)

    def test_repeat_without_event_id_keeps_event_ids(self):
        self.record(event_id=5)
        self.record(now=T2, source="cli")
        (row,) = open_notes(self.conn)
        self.assertEqual(row["last_event_id"], 5)
        self.assertEqual(row["event_id"], 5)

    def test_dismissed_then_recur_makes_new_row(self):
        first = self.record()
        self.conn.execute("UPDATE notes SET dismissed_at=? WHERE id=?", (T2, first))
        try:
            second = self.record(now=T3)
        except sqlite3.IntegrityError as exc:  # pragma: no cover - the regression
            self.fail(f"recurring after dismiss raised {exc}")
        self.assertNotEqual(first, second)
        rows = self.conn.execute("SELECT * FROM notes ORDER BY id").fetchall()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["count"], 1)
        self.assertIsNone(rows[1]["dismissed_at"])

    def test_sessions_do_not_share_notes(self):
        self.record(session="a")
        self.record(session="b")
        self.assertEqual(len(open_notes(self.conn)), 2)

    def test_text_is_capped(self):
        self.record(text="USER_ACTION: " + "y" * 5000)
        (row,) = open_notes(self.conn)
        self.assertEqual(len(row["text"]), notes.MAX_TEXT_CHARS)

    def test_rejects_unknown_kind_and_empty_text(self):
        with self.assertRaises(ValueError):
            notes.record_note(self.conn, "claude", "s1", "chatter", "x", "cli", T1)
        with self.assertRaises(ValueError):
            notes.record_note(self.conn, "claude", "s1", "update", "  ", "cli", T1)


class DismissSourcesTests(AgentBoardTestCase):
    def _record(self, source, kind="needs_you", session="s1"):
        return notes.record_note(self.conn, "claude", session, kind, f"USER_ACTION: from {source}",
                                 source, T1)

    def test_sources_narrow_the_dismissal(self):
        self.conn.execute("BEGIN")
        for source in notes.SOURCES:
            self._record(source)
        dismissed = notes.dismiss(self.conn, T2, session=("claude", "s1"), kinds=["needs_you"],
                                  sources=["stop", "backfill"])
        self.conn.execute("COMMIT")
        self.assertEqual(dismissed, 2)
        self.assertEqual(sorted(r["source"] for r in open_notes(self.conn)),
                         ["cli", "inbox", "provider"])

    def test_unknown_or_empty_sources_dismiss_nothing(self):
        self.conn.execute("BEGIN")
        self._record("stop")
        self.assertEqual(notes.dismiss(self.conn, T2, sources=[]), 0)
        self.assertEqual(notes.dismiss(self.conn, T2, sources=["elsewhere"]), 0)
        self.conn.execute("COMMIT")
        self.assertEqual(len(open_notes(self.conn)), 1)

    def test_clear_needs_you_keeps_other_kinds_sessions_and_sources(self):
        self.conn.execute("BEGIN")
        self._record("stop")
        self._record("backfill", kind="update")
        self._record("cli")
        self._record("stop", session="s2")
        cleared = notes.clear_needs_you(self.conn, T2, "claude", "s1")
        self.conn.execute("COMMIT")
        self.assertEqual(cleared, 1)
        self.assertEqual(
            [(r["session_id"], r["kind"], r["source"]) for r in open_notes(self.conn)],
            [("s1", "update", "backfill"), ("s1", "needs_you", "cli"), ("s2", "needs_you", "stop")],
        )

    def test_prompt_clears_needs_you_only_for_human_or_unclassified_text(self):
        self.assertTrue(notes.prompt_clears_needs_you("human", "approved"))
        self.assertTrue(notes.prompt_clears_needs_you(None, "approved"))
        for kind in ("loop", "cron", "injected"):
            self.assertFalse(notes.prompt_clears_needs_you(kind, "tick"))
        self.assertFalse(notes.prompt_clears_needs_you("human", None))
        self.assertFalse(notes.prompt_clears_needs_you("human", ""))


class ConfigTests(AgentBoardTestCase):
    def test_load_config_missing_and_bad(self):
        self.assertEqual(notes.load_config(self.agentboard_home), {})
        (self.agentboard_home / "config.json").write_text("{not json")
        self.assertEqual(notes.load_config(self.agentboard_home), {})
        (self.agentboard_home / "config.json").write_text("[1]")
        self.assertEqual(notes.load_config(self.agentboard_home), {})

    def test_load_markers_reads_config(self):
        (self.agentboard_home / "config.json").write_text(json.dumps({"note_markers": ["ASK:"]}))
        self.assertEqual(notes.load_markers(self.agentboard_home), ("ASK:",))

    def test_is_valid_note(self):
        self.assertTrue(notes.is_valid_note({"kind": "update", "text": "x"}))
        self.assertFalse(notes.is_valid_note({"kind": "chatter", "text": "x"}))
        self.assertFalse(notes.is_valid_note({"kind": "update", "text": ""}))
        self.assertFalse(notes.is_valid_note({"kind": "update", "text": 3}))
        self.assertFalse(notes.is_valid_note(["update", "x"]))


class PromptKindTests(unittest.TestCase):
    def test_default_injected_prefixes(self):
        for text in (
            "<task-notification>\n<task-id>a1</task-id>",
            '<agent-message from="reviewer">done</agent-message>',
            '\n  <cross-session-message from="s2">hi</cross-session-message>',
        ):
            self.assertEqual(notes.prompt_kind(text), "injected", text)

    def test_loop_cron_and_human(self):
        self.assertEqual(notes.prompt_kind("# Autonomous loop tick"), "loop")
        self.assertEqual(notes.prompt_kind("check the queue", cron_prompts=("check the queue",)),
                         "cron")
        self.assertEqual(notes.prompt_kind("please fix the build"), "human")
        self.assertEqual(notes.prompt_kind(None), "human")
        # Case matters, as in the migration's GLOB.
        self.assertEqual(notes.prompt_kind("<Task-Notification>"), "human")

    def test_injected_wins_over_loop(self):
        self.assertEqual(
            notes.prompt_kind("<task-notification># Autonomous loop", unattended=("<task",)),
            "injected",
        )

    def test_config_override(self):
        config = {"prompt_injected_prefixes": ["[bot]"]}
        prefixes = notes.injected_prefixes(config)
        self.assertEqual(prefixes, ("[bot]",))
        self.assertEqual(notes.prompt_kind("[bot] ping", injected=prefixes), "injected")
        self.assertEqual(notes.prompt_kind("<task-notification>", injected=prefixes), "human")
        self.assertEqual(notes.injected_prefixes({}), notes.DEFAULT_INJECTED_PREFIXES)
        self.assertEqual(notes.injected_prefixes({"prompt_injected_prefixes": []}), ())

    def test_prompt_kind_matches_cron_prompt_longer_than_200_chars(self):
        long_prompt = "Run the nightly sweep:\n\n" + ("check every queue and report. " * 50)
        self.assertGreater(len(long_prompt), 1400)
        stored = " ".join(long_prompt.split())[:200]
        respaced = long_prompt.replace(" ", "  ").replace("\n\n", "\n")
        self.assertEqual(notes.prompt_kind(respaced, cron_prompts=(stored,)), "cron")
        self.assertTrue(notes.is_unattended(respaced, (), cron_prompts=(stored,)))
        self.assertFalse(notes.is_unattended("something else", (), cron_prompts=(stored,)))

    def test_kind_is_unattended(self):
        self.assertTrue(notes.kind_is_unattended("loop", "x", ()))
        self.assertTrue(notes.kind_is_unattended("cron", "x", ()))
        self.assertFalse(notes.kind_is_unattended("human", "# Autonomous loop", ("# Autonomous",)))
        self.assertTrue(notes.kind_is_unattended(None, "# Autonomous loop", ("# Autonomous",)))


class ClassifyPromptsTests(AgentBoardTestCase):
    def prompt(self, text, kind=None, session_id="s1", agent_id=None):
        self.conn.execute(
            "INSERT INTO events(ts, tool, session_id, event, agent_id, text, prompt_kind) "
            "VALUES (?, 'claude', ?, 'UserPromptSubmit', ?, ?, ?)",
            (T1, session_id, agent_id, text, kind),
        )

    def kinds(self):
        return [row[0] for row in self.conn.execute("SELECT prompt_kind FROM events ORDER BY id")]

    def test_fills_null_rows(self):
        self.conn.execute(
            "INSERT INTO sessions(tool, session_id, cron_prompts) VALUES ('claude', 's1', ?)",
            (json.dumps(["tick the cron"]),),
        )
        self.prompt("<agent-message>hi</agent-message>")
        self.prompt("# Autonomous loop")
        self.prompt("tick   the cron")
        self.prompt("fix it")
        self.prompt("already set", kind="loop")
        self.prompt("subagent text", agent_id="a1")
        changed = notes.classify_prompts(self.conn, {})
        self.assertEqual(changed, 4)
        self.assertEqual(self.kinds(), ["injected", "loop", "cron", "human", "loop", None])
        self.assertEqual(notes.classify_prompts(self.conn, {}), 0)

    def test_reset_reapplies_prefixes(self):
        self.prompt("[bot] ping", kind="human")
        self.prompt("<task-notification>", kind="injected")
        notes.classify_prompts(self.conn, {"prompt_injected_prefixes": ["[bot]"]}, reset=True)
        self.assertEqual(self.kinds(), ["injected", "human"])

    def test_reset_keeps_hook_recorded_cron_kind(self):
        # The cron that justified "cron" is gone from sessions.cron_prompts.
        self.prompt("check the deploy", kind="cron")
        self.prompt("<agent-message>x</agent-message>", kind="cron")
        notes.classify_prompts(self.conn, {}, reset=True)
        self.assertEqual(self.kinds(), ["cron", "injected"])

    def test_rebuild_ignores_injected_prompts_for_the_unattended_flag(self):
        milestone = ("Opened PR #31 for the fade task and pushed the follow-up commit. " * 8).strip()
        self.prompt("# Autonomous loop tick")
        self.prompt('<agent-message from="x">status?</agent-message>')
        self.conn.execute(
            "INSERT INTO events(ts, tool, session_id, event, text) "
            "VALUES (?, 'claude', 's1', 'Stop', ?)", (T1, milestone),
        )
        notes.rebuild(self.conn, {}, reset=True)
        (note,) = open_notes(self.conn)
        self.assertEqual(note["kind"], "update")
        self.assertEqual(self.kinds()[:2], ["loop", "injected"])



class RebuildClearsNeedsYouTests(AgentBoardTestCase):
    """notes.rebuild replays the hook's prompt clear and `mark`'s
    done/snooze clear, so a reset rebuild does not reopen answered notes."""

    ASK = "USER_ACTION: approve the plan"

    def event(self, event, text, ts, kind=None, session_id="s1", agent_id=None):
        return self.conn.execute(
            "INSERT INTO events(ts, tool, session_id, event, agent_id, text, prompt_kind) "
            "VALUES (?, 'claude', ?, ?, ?, ?, ?)",
            (ts, session_id, event, agent_id, text, kind),
        ).lastrowid

    def stop(self, ts, text=ASK, session_id="s1"):
        return self.event("Stop", text, ts, session_id=session_id)

    def prompt(self, text, ts, kind=None, session_id="s1", agent_id=None):
        return self.event("UserPromptSubmit", text, ts, kind=kind, session_id=session_id,
                          agent_id=agent_id)

    def rows(self):
        return [(r["kind"], r["dismissed_at"], r["last_event_id"])
                for r in self.conn.execute("SELECT * FROM notes ORDER BY id")]

    def test_human_prompt_after_the_request_dismisses_it(self):
        self.stop(T1)
        self.prompt("approved", T2)
        stats = notes.rebuild(self.conn, {}, reset=True)
        self.assertEqual(self.rows(), [("needs_you", T2, 1)])
        self.assertEqual(stats["cleared"], 1)

    def test_unclassified_prompt_dismisses_and_loop_cron_injected_do_not(self):
        self.stop(T1)
        self.prompt("# Autonomous loop tick", T2)
        self.prompt("check the deploy", T2, kind="cron")
        self.prompt("<task-notification>done</task-notification>", T2)
        self.prompt("subagent says hi", T2, agent_id="a1")
        notes.rebuild(self.conn, {}, reset=True)
        self.assertEqual(self.rows(), [("needs_you", None, 1)])
        # A legacy prompt the classifier leaves human (NULL until it runs).
        self.prompt("ok, go", T3)
        notes.rebuild(self.conn, {}, reset=True)
        self.assertEqual([r[1] for r in self.rows()], [T3])

    def test_repeat_after_the_prompt_is_a_new_open_row(self):
        self.stop(T1)
        self.prompt("one question first", T2)
        self.stop(T3)
        notes.rebuild(self.conn, {}, reset=True)
        self.assertEqual(self.rows(), [("needs_you", T2, 1), ("needs_you", None, 3)])

    def test_reset_rebuild_agrees_with_the_hook(self):
        self.stop(T1)
        self.prompt("approved", T2)
        notes.rebuild(self.conn, {}, reset=True)
        first = self.rows()
        notes.rebuild(self.conn, {}, reset=True)
        self.assertEqual(self.rows(), first)

    def test_prompt_in_another_session_or_cli_notes_are_left_alone(self):
        self.stop(T1)
        self.conn.execute("BEGIN")
        notes.record_note(self.conn, "claude", "s1", "needs_you", "USER_ACTION: from cli", "cli", T1)
        self.conn.execute("COMMIT")
        self.prompt("unrelated", T2, session_id="s2")
        notes.rebuild(self.conn, {}, reset=True)
        self.assertEqual(sorted((r["source"], r["dismissed_at"]) for r in self.conn.execute(
            "SELECT * FROM notes")), [("backfill", None), ("cli", None)])

    def test_plain_rebuild_clears_an_older_open_note_at_a_later_prompt(self):
        # An open note from an earlier rebuild (event 3), an older prompt
        # (event 2) that cannot clear it, then a newer one (event 4) that does.
        self.prompt("set it up", T1)
        self.prompt("# Autonomous loop tick", T1)
        self.stop(T2)
        self.prompt("approved", T3)
        self.conn.execute("UPDATE notes_meta SET value=3 WHERE key='hook_from'")
        notes.rebuild(self.conn, {})
        self.assertEqual(self.rows(), [("needs_you", None, 3)])
        self.conn.execute("UPDATE notes_meta SET value=4 WHERE key='hook_from'")
        notes.rebuild(self.conn, {})
        self.assertEqual(self.rows(), [("needs_you", T3, 3)])

    def mark(self, status, at, session_id="s1"):
        self.conn.execute(
            "INSERT INTO triage(tool, session_id, status, until, updated_at) VALUES ('claude', ?, ?, NULL, ?)",
            (session_id, status, at),
        )

    def test_done_or_snoozed_session_has_its_older_requests_dismissed(self):
        self.stop(T1)
        self.stop(T1, session_id="s2")
        self.stop(T1, session_id="s3")
        self.mark("done", T2)
        self.mark("snoozed", T2, session_id="s2")
        self.mark("open", T2, session_id="s3")
        stats = notes.rebuild(self.conn, {}, reset=True)
        got = {r["session_id"]: r["dismissed_at"] for r in self.conn.execute("SELECT * FROM notes")}
        self.assertEqual(got, {"s1": T2, "s2": T2, "s3": None})
        self.assertEqual(stats["cleared"], 2)

    def test_request_after_the_mark_stays_open(self):
        self.stop(T3)
        self.mark("done", T2)
        notes.rebuild(self.conn, {}, reset=True)
        self.assertEqual(self.rows(), [("needs_you", None, 1)])

    def test_repeat_after_the_mark_stays_open_in_either_shape(self):
        # [Stop at T1, mark done at T2, Stop with the same marker at T3].
        self.stop(T1)
        self.stop(T3)
        self.mark("done", T2)
        # Pre-change shape: no row the mark dismissed, so the replay bumps
        # one note to last_ts T3 (count 2), which is after the mark.
        notes.rebuild(self.conn, {}, reset=True)
        rows = self.conn.execute("SELECT count, last_ts, dismissed_at FROM notes").fetchall()
        self.assertEqual([tuple(r) for r in rows], [(2, T3, None)])
        # Post-change shape: the mark dismissed the T1 note and the T3 Stop
        # opened a new one; a reset keeps one dismissed and one open row.
        self.conn.execute("DELETE FROM notes")
        self.conn.execute("BEGIN")
        notes.record_note(self.conn, "claude", "s1", "needs_you", self.ASK, "stop", T1, event_id=1)
        notes.clear_needs_you(self.conn, T2, "claude", "s1")
        notes.record_note(self.conn, "claude", "s1", "needs_you", self.ASK, "stop", T3, event_id=2)
        self.conn.execute("COMMIT")
        notes.rebuild(self.conn, {}, reset=True)
        self.assertEqual(self.rows(), [("needs_you", T2, 1), ("needs_you", None, 2)])

    def test_plain_rebuild_with_nothing_to_replay_still_runs_the_triage_clear(self):
        # A note the hook recorded (not a replayed one), on a session marked
        # done after it, with rebuilt_through already at hook_from.
        event_id = self.stop(T1)
        self.conn.execute("BEGIN")
        notes.record_note(self.conn, "claude", "s1", "needs_you", self.ASK, "stop", T1,
                          event_id=event_id)
        self.conn.execute("COMMIT")
        self.mark("done", T2)
        self.conn.execute("UPDATE notes_meta SET value=0 WHERE key='hook_from'")
        self.conn.execute(
            "INSERT INTO notes_meta(key, value) VALUES ('rebuilt_through', 0) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        stats = notes.rebuild(self.conn, {})
        self.assertEqual((stats["lower"], stats["upper"]), (0, 0))
        self.assertEqual(stats["cleared"], 1)
        self.assertEqual(self.rows(), [("needs_you", T2, event_id)])

    def test_note_without_an_event_id_is_placed_by_its_ts(self):
        # The hook clears every open stop/backfill note at a human prompt;
        # the replay agrees for an event-less note last seen before it and
        # leaves one last seen after it.
        self.conn.execute("BEGIN")
        notes.record_note(self.conn, "claude", "s1", "needs_you", "USER_ACTION: older", "backfill", T1)
        notes.record_note(self.conn, "claude", "s1", "needs_you", "USER_ACTION: newer", "backfill", T3)
        self.conn.execute("COMMIT")
        self.prompt("approved", T2)
        self.conn.execute("UPDATE notes_meta SET value=1 WHERE key='hook_from'")
        stats = notes.rebuild(self.conn, {})
        self.assertEqual(self.rows(), [("needs_you", T2, None), ("needs_you", None, None)])
        self.assertEqual(stats["cleared"], 1)

    def test_event_less_note_keeps_its_session_past_an_id_d_note(self):
        # _clearable_needs_you records math.inf for an event-less note: the
        # T2 prompt is past the id'd note, so a finite maximum would drop the
        # session there and the T4 prompt would never clear the T3 note.
        t4 = "2026-10-20T13:00:00.000000Z"
        self.event("SessionStart", None, T1)  # events.id 1, the id'd note's event
        self.conn.execute("BEGIN")
        notes.record_note(self.conn, "claude", "s1", "needs_you", "USER_ACTION: older", "backfill", T1,
                          event_id=1)
        notes.record_note(self.conn, "claude", "s1", "needs_you", "USER_ACTION: newer", "backfill", T3)
        self.conn.execute("COMMIT")
        self.prompt("approved", T2)
        last = self.prompt("go on", t4)
        self.conn.execute("UPDATE notes_meta SET value=? WHERE key='hook_from'", (last,))
        stats = notes.rebuild(self.conn, {})
        self.assertEqual(self.rows(), [("needs_you", T2, 1), ("needs_you", t4, None)])
        self.assertEqual(stats["cleared"], 2)

    def test_timestamps_compare_as_instants_not_strings(self):
        # A mark without a fraction half a second before a request: as
        # strings "10:00:00.500000Z" <= "10:00:00Z", as instants it is after.
        self.stop("2026-10-20T10:00:00.500000Z")
        self.mark("done", "2026-10-20T10:00:00Z")
        notes.rebuild(self.conn, {}, reset=True)
        self.assertEqual(self.rows(), [("needs_you", None, 1)])
        # And a millisecond mark at the same instant as the request clears it.
        self.conn.execute("UPDATE triage SET updated_at='2026-10-20T10:00:00.500Z'")
        notes.rebuild(self.conn, {}, reset=True)
        self.assertEqual(self.rows(), [("needs_you", "2026-10-20T10:00:00.500Z", 1)])

    def test_ts_at_or_before(self):
        self.assertTrue(notes._ts_at_or_before("2026-10-20T10:00:00Z", "2026-10-20T10:00:00.000000Z"))
        self.assertFalse(notes._ts_at_or_before("2026-10-20T10:00:00Z", "2026-10-20T10:00:00.000000Z",
                                                strict=True))
        self.assertFalse(notes._ts_at_or_before("2026-10-20T10:00:00.5Z", "2026-10-20T10:00:00Z"))
        self.assertFalse(notes._ts_at_or_before(None, T1))
        self.assertFalse(notes._ts_at_or_before(T1, "garbage"))

if __name__ == "__main__":
    unittest.main()
