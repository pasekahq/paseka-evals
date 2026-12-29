"""Compaction eval: the Python mirror of the engine's compactor against the expectations of the
engine's own tests (crates/engine/tests/compress.rs), the variants, session_search, the generator."""

import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "compaction")
sys.path.insert(0, ROOT)

from ceval import engine, gen, llm, metrics, qa  # noqa: E402
from ceval import prompts as P  # noqa: E402
from ceval.search import Index, Search  # noqa: E402

spec = importlib.util.spec_from_file_location("compaction_run", os.path.join(ROOT, "run.py"))
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)

MODEL_SUMMARY = ("## Historical Task Snapshot\nUser asked: 'something else'\n\n## Goal\nKeep the build notes current."
                 "\n\n## Completed Actions\n1. RAN make in /srv/build — ok [tool: terminal]")


def output(n):
    return "ok" if n == 1 else f"step {n:02d} output: " + "x" * (1200 - 17)


def long_session(count):
    msgs = []
    for n in range(1, count + 1):
        msgs += [
            {"role": "user", "content": [{"type": "text", "text": f"Please run step {n}."}]},
            {"role": "assistant", "content": [{"type": "text", "text": f"Running step {n}."},
                                              {"type": "tool_use", "id": f"c{n}", "name": "terminal",
                                               "input": {"command": f"make step{n}"}}]},
            {"role": "user", "content": [{"type": "tool_result", "id": f"c{n}", "content": output(n), "is_error": False}]},
            {"role": "assistant", "content": [{"type": "text", "text": f"Step {n} is done."}]},
        ]
    for i, m in enumerate(msgs):
        m["n"] = 1 + i
    return msgs


class Recorder:
    def __init__(self, answer=MODEL_SUMMARY):
        self.answer, self.prompts = answer, []

    def __call__(self, prompt, max_tokens):
        self.prompts.append(prompt)
        return self.answer


def text_of(m):
    return "\n".join(b.get("text", "") for b in m["content"] if b["type"] == "text")


class RustParity(unittest.TestCase):
    def test_rough_tokens(self):
        e = engine.estimate_tokens_rough
        self.assertEqual(e(""), 0)
        self.assertEqual(e("x" * 1000), 400)
        self.assertEqual(e("я" * 1000), 600)
        self.assertEqual(e("привет " * 100), (600 * 3 + 100 * 2) // 5)

    def test_long_session_is_head_summary_and_tail(self):
        before = long_session(14)
        rec = Recorder()
        comp = engine.Compressor(engine.VARIANTS["A"], rec, today="2027-01-15",
                                 window=engine.Window(200_000, 12_000))
        stored, info = comp.compress(before)
        self.assertEqual(len(rec.prompts), 1)
        text = rec.prompts[0]
        self.assertTrue(text.startswith("You are a summarization agent creating a context checkpoint."))
        self.assertIn("\n\nTURNS TO SUMMARIZE:\n[ASSISTANT]: Step 1 is done.\n\n[USER]: Please run step 2.\n\n"
                      "[ASSISTANT]: Running step 2.\n[Tool calls:\n  terminal({\"command\":\"make step2\"})\n]\n\n"
                      "[TOOL RESULT c2]: ", text)
        self.assertIn("Use this exact structure:\n\n## Historical Task Snapshot\n[THE SINGLE MOST IMPORTANT FIELD.", text)
        self.assertIn("TEMPORAL ANCHORING: The current date is 2027-01-15.", text)
        self.assertIn("[TOOL RESULT c2]: [terminal] ran `make step2` -> exit ?, 1 lines output", text)
        self.assertNotIn(output(2), text)
        strip = lambda ms: [{"role": m["role"], "content": m["content"]} for m in ms]  # noqa: E731
        self.assertEqual(strip(stored[:3]), strip(before[:3]))
        self.assertEqual(stored[3]["role"], "assistant")
        summary = text_of(stored[3])
        self.assertTrue(summary.startswith(f"{P.SUMMARY_PREFIX}\n## Historical Task Snapshot\nUser asked "
                                           "(deterministic, from compacted turns): 'Please run step "), summary)
        self.assertTrue(summary.endswith("## Goal\nKeep the build notes current.\n\n## Completed Actions\n1. RAN make "
                                         f"in /srv/build — ok [tool: terminal]\n\n{P.SUMMARY_END_MARKER}"))
        tail = stored[4:]
        self.assertGreaterEqual(len(tail), 4)
        self.assertEqual(text_of(tail[0]), f"Please run step {14 - len(tail) // 4 + 1}.")
        self.assertEqual(tail[-2]["content"][0]["content"], output(14))

    def test_second_compaction_updates_the_previous_summary(self):
        msgs = long_session(14)
        rec = Recorder()
        comp = engine.Compressor(engine.VARIANTS["A"], rec, window=engine.Window(200_000, 12_000))
        live, _ = comp.compress(msgs)
        more = long_session(20)[56:]
        for i, m in enumerate(more):
            m["n"] = 100 + i
        live, _ = comp.compress(live + more)
        self.assertEqual(len(rec.prompts), 2)
        self.assertIn("You are updating a context compaction summary.", rec.prompts[1])
        self.assertIn("PREVIOUS SUMMARY:\n## Historical Task Snapshot\nUser asked (deterministic", rec.prompts[1])

    def test_the_tail_weighs_cyrillic_text_and_thinking_blocks(self):
        opaque = json.dumps({"type": "thinking", "thinking": "", "signature": "A" * 600}, separators=(",", ":"))
        ex = [{"role": "user", "content": [{"type": "text", "text": "привет " * 57}]},
              {"role": "assistant", "content": [{"type": "thinking", "vendor": "v", "opaque": opaque},
                                                {"type": "text", "text": "ok"}]}]
        msgs = [json.loads(json.dumps(m)) for _ in range(30) for m in ex]
        comp = engine.Compressor(engine.VARIANTS["A"], Recorder(), window=engine.Window(200_000, 10_000))
        kept, _ = comp.compress(msgs)
        self.assertIn(len(kept) - 4, range(8, 13))


class Variants(unittest.TestCase):
    def setUp(self):
        self.d = gen.build_dialog(3, 150_000)
        self.live = [m for m in self.d["messages"]]

    def run_variant(self, name):
        comp = engine.Compressor(engine.VARIANTS[name], Recorder("narrative"), window=engine.Window())
        return comp.compress(self.live)

    def test_b_stubs_the_tail_with_a_pointer_and_c_drops_old_thinking(self):
        a, ia = self.run_variant("A")
        c, ic = self.run_variant("C")
        self.assertLess(ic["tokens_after_rough"], ia["tokens_after_rough"])
        texts = [b.get("content", "") for m in c for b in m["content"] if b["type"] == "tool_result"]
        self.assertTrue(any("full output: session_search(around_message_id=" in t for t in texts))
        last_owner = max(i for i, m in enumerate(c) if m["role"] == "user" and m["content"][0]["type"] == "text")
        self.assertFalse(any(b["type"] == "thinking" for m in c[:last_owner] for b in m["content"]))

    def test_d_summary_keeps_owner_messages_and_points_to_search(self):
        d, info = self.run_variant("D")
        summary = next(text_of(m) for m in d if engine.is_summary_content(text_of(m)))
        self.assertIn("## Owner messages (verbatim, oldest first)", summary)
        self.assertIn(engine.D_SEARCH_LINE, summary)
        self.assertIn("narrative", summary)

    def test_p_is_the_engine_s_structured_summary(self):
        prompts = []

        def summarize(prompt, max_tokens):
            prompts.append((prompt, max_tokens))
            return f"narrative\nnumber {len(prompts)}"
        comp = engine.Compressor(engine.VARIANTS["P"], summarize, today="2027-01-15", window=engine.Window())
        cut = len(self.live) * 2 // 3
        first, _ = comp.compress(self.live[:cut])
        second, info = comp.compress(first + self.live[cut:])
        self.assertIn("The current date is 2027-01-15;", prompts[0][0])
        self.assertNotIn("PREVIOUS SUMMARY", prompts[1][0])
        self.assertEqual(prompts[0][1], 16_384)
        self.assertFalse(info["fallback"])
        summary = next(text_of(m) for m in second if engine.is_summary_content(text_of(m)))
        self.assertIn("] narrative number 1\n\n[2027-01-15, messages ", summary)
        self.assertIn(engine.P.OWNER_HEADING, summary)
        self.assertIn(engine.P.LOOKUP_LINE, summary)
        # unlike C and D, the engine keeps the thinking blocks of the tail
        self.assertTrue(any(b["type"] == "thinking" for m in second for b in m["content"]))

    def test_p_caps_keep_the_newest(self):
        self.assertEqual(engine._newest_within(["aaaa", "bbbb", "cc"], 6), (["bbbb", "cc"], True))
        self.assertEqual(engine._newest_within(["aaaa", "b" * 9], 6, keep_last=True), (["b" * 9], True))
        self.assertEqual(engine._newest(["[#1] a", "[#5] b"], ["[#3] c", "[#1] a"], 2), ["[#3] c", "[#5] b"])


class SearchShape(unittest.TestCase):
    def test_live_messages_are_not_searchable_and_archived_ones_are(self):
        msgs = long_session(6)
        ix = Index(msgs)
        live = msgs[10:]
        s = Search(ix, ix.searchable(live, live_stubs_searchable=False))
        hit = json.loads(s({"query": "step 2", "role_filter": "user,assistant,tool"}))
        self.assertEqual(hit["count"], 1)
        self.assertLess(hit["results"][0]["match_message_id"], 11)
        refused = json.loads(s({"around_message_id": 20}))
        self.assertFalse(refused["success"])
        ok = json.loads(s({"around_message_id": 7, "window": 1}))
        self.assertEqual([m["id"] for m in ok["messages"]], [6, 7, 8])


class Generator(unittest.TestCase):
    def test_deterministic_and_needles_planted(self):
        a, b = gen.build_dialog(11, 120_000), gen.build_dialog(11, 120_000)
        self.assertEqual(json.dumps(a, ensure_ascii=False), json.dumps(b, ensure_ascii=False))
        by_n = {m["n"]: m for m in a["messages"]}
        for nd in a["needles"]:
            self.assertIn(nd["locate"], qa.message_text(by_n[nd["n"]]))
        roles = [m["role"] for m in a["messages"]]
        self.assertTrue(all(x != y for x, y in zip(roles, roles[1:])))

    def test_exact_grading(self):
        q = {"kind": "pr", "match": "4127"}
        self.assertTrue(qa.exact_hit(q, "Это PR #4127."))
        self.assertFalse(qa.exact_hit(q, "PR #41270"))
        q = {"kind": "id", "match": "JU 728"}
        self.assertTrue(qa.exact_hit(q, "рейс JU728"))

    def test_sample_is_stratified_and_stable_across_compactions(self):
        d = gen.build_dialog(11, 290_000)
        ends = [s["after_n"] for s in d["statuses"]]
        early, late = qa.questions_at(d, ends[len(ends) // 2]), qa.questions_at(d, ends[-1])
        a, b = qa.sample(early, 1, 8), qa.sample(late, 2, 8)
        for s in (a, b):
            self.assertEqual(len(s), 8)
            self.assertEqual([q["kind"] for q in s[:2]], ["status", "trap"])
            self.assertTrue(any(q["old_topic"] for q in s))
        self.assertNotEqual(a[1]["id"], b[1]["id"])
        self.assertEqual(qa.sample(early, 1, 8), a)
        self.assertEqual(qa.sample(early, 1, 0), early)

    def test_a_search_hit_is_found_in_decoded_results(self):
        res = json.dumps({"results": [{"messages": [{"content": "путь app/src/Ф.kt"}]}]}, ensure_ascii=True)
        self.assertTrue(qa._contains(res, "app/src/Ф.kt"))
        self.assertFalse(qa._contains(res, "app/src/X.kt"))


class Report(unittest.TestCase):
    def test_live_breakdown_sorts_tokens_by_kind(self):
        live = [
            {"role": "user", "content": [{"type": "text", "text": P.SUMMARY_PREFIX + " earlier work"}]},
            {"role": "user", "content": [{"type": "text", "text": engine.HIVE_EVENT_PREFIX + " card done " + "x" * 400}]},
            {"role": "user", "content": [{"type": "text", "text": "Run the build."}]},
            {"role": "assistant", "content": [{"type": "thinking", "thinking": "plan " * 50},
                                              {"type": "tool_use", "id": "c1", "name": "terminal",
                                               "input": {"command": "make"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "y" * 2000}]},
            {"role": "assistant", "content": [{"type": "tool_use", "id": "c2", "name": "terminal",
                                               "input": {"command": "grep"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c2",
                                          "content": "[terminal] grep: 40 lines; full output: "
                                                     "session_search(around_message_id=7)"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "Done."}]},
        ]
        c = metrics.live_breakdown(live)
        for k in ("summary", "hive_event", "user_text", "thinking", "tool_args", "tool_output", "tool_stub",
                  "assistant_text"):
            self.assertGreater(c[k], 0, k)
        self.assertGreater(c["tool_output"], c["tool_stub"])
        self.assertGreater(c["hive_event"], c["user_text"])



class FailedCalls(unittest.TestCase):
    """The steps over a fake model: `answers` decides each call by its purpose."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = tmp.name
        self.calls = []
        for patch in (mock.patch.object(run, "qb_used", dict), mock.patch.object(llm, "messages", self.messages),
                      mock.patch.dict(os.environ)):
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("ANTHROPIC_API_KEY", None)

    def messages(self, model, system, msgs, max_tokens, tools=None, purpose="", **_):
        self.calls.append(purpose)
        text = self.answers(purpose, self.calls.count(purpose))
        return {"content": [{"type": "text", "text": text}], "usage": {}, "stop_reason": "end_turn"}

    def run_cli(self, cmd, *more, variants="A,B"):
        argv = ["run.py", cmd, "--out", self.out, "--dialogs", "1", "--target-tokens", "120000", "--variants", variants,
                "--marks", "101000", "--max-questions", "4", "--workers", "1", *more]
        out = io.StringIO()
        with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(out):
            run.main()
        return out.getvalue()

    def report_row(self, report, variant):
        table = report.split("## Calls behind the figures")[1].split("##")[0]
        return next(line for line in table.splitlines() if line.startswith(f"| {variant} |"))

    def test_a_refused_login_stops_every_step(self):
        def refused(purpose, n):
            raise llm.SetupError("HTTP 401")
        for step, before in (("compact", ["gen"]), ("ask", ["compact"]), ("judge", ["ask"])):
            self.answers = lambda purpose, n: "nothing"
            for cmd in before:
                self.run_cli(cmd, variants="A,B,C,D,E")
            self.answers, self.calls = refused, []
            with self.subTest(step), self.assertRaises(SystemExit) as stop:
                self.run_cli(step, variants="A,B,C,D,E")
            self.assertIn("HTTP 401", str(stop.exception))
            # the jobs not started yet are dropped; one worker may have taken the next
            self.assertLessEqual(len(self.calls), 2, step)

    def test_answers_under_way_when_the_login_is_refused_are_kept(self):
        refused = threading.Event()

        def job(n):
            if n == 0:
                refused.set()
                raise llm.SetupError("HTTP 401")
            refused.wait(10)
            time.sleep(0.2)
            return n
        got = []
        with self.assertRaises(llm.SetupError), run.ThreadPoolExecutor(2) as ex:
            for f in run.each_done(ex, [ex.submit(job, n) for n in range(50)], str):
                got.append(f.result())
        self.assertIn(1, got)
        self.assertLess(len(got), 5)

    def test_an_interrupt_drops_the_jobs_not_started(self):
        made = []

        def job(n):
            made.append(n)
            time.sleep(0.05)
        with self.assertRaises(KeyboardInterrupt), run.pool(2) as ex:
            for _ in run.each_done(ex, [ex.submit(job, n) for n in range(100)], str):
                raise KeyboardInterrupt
        self.assertLess(len(made), 50)

    def test_a_missing_token_file_stops_the_run(self):
        with mock.patch.object(llm, "TOKEN_FILE", os.path.join(self.out, "none")), \
                self.assertRaisesRegex(llm.SetupError, "token file"):
            llm._token()

    def rows(self, report):
        return [self.report_row(report, v) for v in "AB"]

    def test_lost_answers_and_missing_verdicts_are_counted_apart(self):
        unreadable = ["I cannot say.", "[1] The answer is fine."]

        def flaky(purpose, n):
            if purpose == "answer" and n == 1 or purpose == "judge" and n == 7:
                raise RuntimeError("HTTP 500") if purpose == "answer" else TypeError("a malformed reply")
            return unreadable[n % 2] if purpose == "judge" else "I do not remember that."
        self.answers = flaky
        report = self.run_cli("all")
        self.assertEqual(sorted(self.rows(report)),
                         ["| A | 1 | 0 | 4 | 3 | 1 | 3 | 0 |", "| B | 1 | 0 | 4 | 4 | 0 | 4 | 0 |"])
        self.assertNotIn("100%", report)

        # the next run asks the lost answer and the verdicts again
        self.answers = lambda purpose, n: '{"label": "abstain"}' if purpose == "judge" else "I do not remember that."
        report = self.run_cli("all")
        self.assertEqual(self.rows(report), ["| A | 1 | 0 | 4 | 4 | 0 | 0 | 4 |", "| B | 1 | 0 | 4 | 4 | 0 | 0 | 4 |"])

    def test_the_report_counts_every_question_ever_asked(self):
        def refused_from_the_third(purpose, n):
            if purpose == "answer" and n >= 3:
                raise llm.SetupError("HTTP 403")
            return "I do not remember that."
        self.answers = refused_from_the_third
        for cmd in ("gen", "compact"):
            self.run_cli(cmd)
        with self.assertRaises(SystemExit):
            self.run_cli("ask")
        self.assertEqual(self.rows(self.run_cli("report")),
                         ["| A | 1 | 0 | 4 | 2 | 2 | 0 | 0 |", "| B | 1 | 0 | 4 | 0 | 4 | 0 | 0 |"])
        self.answers = lambda purpose, n: "I do not remember that."
        self.run_cli("ask", "--max-questions", "2")  # a narrower call does not narrow the count
        self.assertEqual(self.report_row(self.run_cli("report"), "B"), "| B | 1 | 0 | 4 | 2 | 2 | 0 | 0 |")

    def test_an_unreadable_verdict_of_an_older_run_is_no_fabrication(self):
        self.answers = lambda purpose, n: '{"label": "abstain"}' if purpose == "judge" else "I do not remember that."
        self.run_cli("all")
        path = os.path.join(self.out, "graded", "graded.jsonl")
        with open(path, encoding="utf-8") as f:
            old = [{**json.loads(line), "label": "wrong", "why": "judge unparsable"} for line in f]
        with open(path, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in old)
        self.assertEqual(self.report_row(self.run_cli("report"), "A"), "| A | 1 | 0 | 4 | 4 | 0 | 4 | 0 |")
        self.run_cli("judge")
        self.assertEqual(self.report_row(self.run_cli("report"), "A"), "| A | 1 | 0 | 4 | 4 | 0 | 0 | 4 |")
        # a row without a verdict after one with a verdict changes nothing
        with open(path, "a", encoding="utf-8") as f:
            f.writelines(json.dumps(r) + "\n" for r in old)
        self.assertEqual(self.report_row(self.run_cli("report"), "A"), "| A | 1 | 0 | 4 | 4 | 0 | 0 | 4 |")
        # a directory without asked.json keeps its answers in the count after a narrower ask
        os.unlink(os.path.join(self.out, "asked.json"))
        self.run_cli("ask", "--max-questions", "2")
        self.assertEqual(self.report_row(self.run_cli("report"), "A"), "| A | 1 | 0 | 4 | 4 | 0 | 0 | 4 |")


class Setup(unittest.TestCase):
    def test_an_api_key_stops_the_run_instead_of_a_fallback_summary(self):
        old = os.environ.get("ANTHROPIC_API_KEY")
        os.environ["ANTHROPIC_API_KEY"] = "sk-test"
        try:
            with self.assertRaises(llm.SetupError):
                llm.check_setup()
            with self.assertRaises(llm.SetupError):
                llm.summarizer()("hi", 10)
        finally:
            if old is None:
                os.environ.pop("ANTHROPIC_API_KEY")
            else:
                os.environ["ANTHROPIC_API_KEY"] = old

if __name__ == "__main__":
    unittest.main()
