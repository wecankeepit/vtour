"""engine/ai.py against stand-ins: who is asked, what is sent, a plan that is out, free models, and no key anywhere it should not be."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from engine import ai as A  # noqa: E402
from engine import decisionrank as D  # noqa: E402
from engine import graderank as G  # noqa: E402
from engine import stopvideos as SV  # noqa: E402

KEY = "bw_SECRET"
SCHEMA = {"type": "OBJECT", "properties": {"a": {"type": "STRING", "nullable": True}}, "required": ["a"]}
MODELS = {"fields": {"models": {"arrayValue": {"values": [{"mapValue": {"fields": {
    "id": {"stringValue": i}, "alive": {"booleanValue": True}, "iq": {"integerValue": "50"},
    "live": {"mapValue": {"fields": {"okAnswers": {"integerValue": str(ok)}, "errors": {"integerValue": "1"}}}},
    "sources": {"arrayValue": {"values": [{"mapValue": {"fields": {"free": {"booleanValue": free}, "context": {"integerValue": "200000"}}}}]}}}}}
    for i, ok, free in (("paid", 90, False), ("weak", 1, True), ("good", 40, True))]}}}}


class Fake:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def __call__(self, method, url, body, headers, timeout=60):
        self.calls.append((method, url, body, headers))
        return self.answers.pop(0)


def asker(http, **kw):
    return A.Bloomwinnow(key=KEY, http=http, sleep=lambda s: None, log=lambda *a: None, **kw)


class Choice(unittest.TestCase):
    def pick(self, env, secrets):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / ".env"
            p.write_text(secrets, encoding="utf-8")
            with mock.patch.dict(os.environ, env), mock.patch.object(SV, "SECRETS_ENV", p):
                if "JE_AI" not in env:
                    os.environ.pop("JE_AI", None)
                got = G.asker()
                return A.choice(), G.asker_model(), got

    def test_first_key_wins_and_google_only_by_name(self):
        both = "OPENROUTER_API_KEY=o\nBLOOMWINNOW_KEY=b\nGEMINI_API_KEY=g\n"
        self.assertEqual(self.pick({}, both)[:2], ("bloomwinnow", "bloomwinnow"))
        self.assertIsInstance(self.pick({}, "OPENROUTER_API_KEY=o\n")[2], A.OpenRouter)
        self.assertTrue(self.pick({"JE_AI": "free"}, both)[2].free)
        self.assertIsInstance(self.pick({"JE_AI": "google"}, both)[2], G.Gemini)
        for env, secrets in (({}, "GEMINI_API_KEY=g\n"), ({"JE_AI": "openrouter"}, "BLOOMWINNOW_KEY=b\n"), ({"JE_AI": "x"}, both)):
            with self.assertRaises(D.Fallback) as e:
                self.pick(env, secrets)
            self.assertEqual(e.exception.kind, "no-key")

    def test_prices(self):
        self.assertEqual(G.usd(10**6, 10**6, "bloomwinnow"), 0)
        self.assertEqual(G.price("google/gemini-3.5-flash-lite"), G.PRICES["gemini-3.5-flash-lite"])


class Plans(unittest.TestCase):
    def test_request_and_answer(self):
        http = Fake((202, {"run_id": "c/t", "finished": False}), (200, {"run_id": "c/t", "finished": False}),
                    (200, {"run_id": "c/t", "finished": True, "answer": '```json\n{"a": "x"}\n```',
                           "answeredBy": {"usage": {"input_tokens": 7, "output_tokens": 2}}}))
        self.assertEqual(asker(http).ask("hello", SCHEMA), ('{"a": "x"}', 7, 2))
        method, url, body, headers = http.calls[0]
        self.assertEqual((method, url), ("POST", "https://bloomwinnow.web.app/v1/ask"))
        self.assertEqual(body["need"], {"level": "fast", "out": "json"})
        self.assertEqual(body["outputSchema"]["properties"]["a"]["type"], ["string", "null"])
        self.assertFalse({"model", "spend"} & set(body))
        self.assertEqual(headers["Authorization"], f"Bearer {KEY}")
        self.assertEqual(http.calls[1][1], "https://bloomwinnow.web.app/v1/ask/c/t?wait=40")
        self.assertNotIn(KEY, "".join(c[1] for c in http.calls))

    def test_lost_post_is_sent_again_with_the_same_id(self):
        http = Fake((599, {}), (200, {"run_id": "c/t", "finished": True, "answer": "hi"}))
        self.assertEqual(asker(http).ask("x")[0], "hi")
        self.assertEqual(http.calls[0][2]["requestId"], http.calls[1][2]["requestId"])

    def test_watch_a_video_never_paid(self):
        http = Fake((202, {"video_id": "v1", "status": "queued"}), (200, {"finished": True, "answer": '{"a": "x"}'}))
        self.assertEqual(asker(http).watch("https://www.youtube.com/watch?v=abc", (0.0, 600.0), "p", SCHEMA), '{"a": "x"}')
        body = http.calls[0][2]
        self.assertEqual((body["kind"], body["channel"], body["video"]), ("video", "free", {"url": "https://www.youtube.com/watch?v=abc", "end": 600}))
        self.assertFalse({"spend", "need"} & set(body))
        self.assertIn("/v1/ask/video/v1?", http.calls[1][1])

    def test_no_plan_goes_to_free_models_and_stays_there(self):
        done = (200, {"id": "c/f", "finished": True, "output": {"text": "ok"}})
        http = Fake((400, {"error": {"code": "invalid-argument", "message": "you have no plan on the cli channel that can take a seat now"}}),
                    (200, MODELS), (200, {"id": "c/e", "finished": True, "output": None}), done, done)
        a = asker(http)
        self.assertEqual(a.ask("x")[0], "ok")
        self.assertEqual([c[2]["council"]["peers"][0] for c in http.calls[2:4]],
                         [{"root": "free", "model": "good"}, {"root": "free", "model": "weak"}])
        a.ask("y")
        self.assertTrue(http.calls[4][1].endswith("/v1/runs"))

    def test_a_refused_key_is_an_error_without_the_key(self):
        with self.assertRaises(RuntimeError) as e:
            asker(Fake((401, {"error": {"code": "unauthenticated", "message": "no such key"}}))).ask("x")
        self.assertIn("401", str(e.exception))
        self.assertNotIn(KEY, str(e.exception))


class Spoken(unittest.TestCase):
    def test_links_and_marks_go_and_words_stay(self):
        for was, now in (("It opened in [1890](https://en.wikipedia.org/wiki/A_(b)) here.", "It opened in 1890 here."),
                         ("A mill. ([en.wikipedia.org](https://en.wikipedia.org/x?utm_source=chatgpt.com))", "A mill."),
                         ("A mill ([a](https://a.org), [b](https://b.org)) stands.", "A mill stands."),
                         ("See (https://a.org/x) it.", "See it."), ("A mill, see https://a.org/x.", "A mill, see."),
                         ("The **old** `mill`.", "The old mill."), ("Old【3†source】 mill.", "Old mill.")):
            self.assertEqual(A.spoken(was), now)
        for same in ("[Official] Tour (4K) #paris", "5 * 3 ** 2", "Pier 39 (north side)", " Πύργος "):
            self.assertEqual(A.spoken(same), same)

    def test_inside_json_and_broken_json(self):
        self.assertEqual(json.loads(A.tidy('{"a": [{"what": "In [Paris](https://p.org).", "i": 1}]}', SCHEMA)),
                         {"a": [{"what": "In Paris.", "i": 1}]})
        self.assertEqual(A.tidy('{"a": [', SCHEMA), '{"a": [')


class Router(unittest.TestCase):
    def test_request(self):
        http = Fake((200, {"choices": [{"message": {"content": '{"a": null}'}}], "usage": {"prompt_tokens": 5, "completion_tokens": 1}}))
        self.assertEqual(A.OpenRouter(key="or-KEY", http=http).ask("x", SCHEMA, 50), ('{"a": null}', 5, 1))
        _, url, body, _ = http.calls[0]
        self.assertEqual((url, body["max_tokens"]), ("https://openrouter.ai/api/v1/chat/completions", 50))
        self.assertEqual(body["response_format"]["type"], "json_schema")


class Whats(unittest.TestCase):
    def test_ten_places_to_a_question(self):
        class Api:
            model, pack, asked = "bloomwinnow", 10, []

            def ask(self, prompt, schema=None, max_out=0):
                n = prompt.count("=== TASK ")
                self.asked.append(n)
                return json.dumps({"items": [{"i": i, "what": "A house built in 1890."} for i in range(n) if i != 3]}), 0, 0
        cands = [{"id": f"wp-{i}", "title": f"House {i}", "kind": "house", "source": "Wikipedia"} for i in range(12)]
        with tempfile.TemporaryDirectory() as d, mock.patch.object(G, "CACHE", Path(d)):
            spend = G.Spend(D.DayLedger(Path(d) / "l.json"), model="bloomwinnow")
            got, st = G.whats(cands, [(f"House {i}\n\nA house built in 1890.", "article") for i in range(12)], "houses", Api(), spend, G.Store())
        self.assertEqual(sorted(Api.asked), [2, 10])
        self.assertEqual((len(got), st["errors"], spend.usd), (11, 0, 0))
        self.assertNotIn("wp-3", got)


if __name__ == "__main__":
    unittest.main()
