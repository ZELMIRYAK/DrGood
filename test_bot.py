from __future__ import annotations

import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

from gemini_service import (
    GeminiDoctorService,
    markdown_to_telegram_html,
    split_telegram_message,
)
from storage import ConsultationStorage
from symptoms_tree import (
    STEP_DETAILS,
    STEP_FREE_TEXT,
    SYMPTOM_STEPS,
    decode_path,
    encode_path,
    find_option,
    format_symptom_summary,
    get_step,
    is_urgent_case,
    replay_path,
    resolve_next_step,
)


class TestSymptomsTree(unittest.TestCase):
    def test_all_transitions_valid_and_acyclic(self) -> None:
        valid_targets = set(SYMPTOM_STEPS.keys()) | {STEP_DETAILS, STEP_FREE_TEXT}
        for step_id, step in SYMPTOM_STEPS.items():
            self.assertEqual(step_id, step.id)
            self.assertTrue(step.options, f"Step {step_id} has no options")
            seen_option_ids: set[str] = set()
            for opt in step.options:
                self.assertNotIn(opt.id, seen_option_ids, f"Duplicate option {opt.id} in {step_id}")
                seen_option_ids.add(opt.id)
                nxt = resolve_next_step(step, opt)
                self.assertIn(nxt, valid_targets, f"Broken target {nxt} from {step_id}:{opt.id}")

        # Verify every path from root terminates within <= 10 hops (no cycles)
        def walk(step_id: str, depth: int) -> None:
            self.assertLessEqual(depth, 10, f"Possible cycle detected at {step_id}")
            if step_id in {STEP_DETAILS, STEP_FREE_TEXT}:
                return
            step = get_step(step_id)
            for opt in step.options:
                walk(resolve_next_step(step, opt), depth + 1)

        walk("root", 0)

    def test_leg_pain_flow_reaches_side_and_details(self) -> None:
        path = [
            ("root", "pain"),
            ("pain_area", "leg"),
            ("leg_side", "right"),
            ("leg_zone", "knee"),
            ("pain_character", "aching"),
            ("duration", "1_3_days"),
            ("severity", "moderate"),
        ]
        answers: list[dict[str, str]] = []
        current = "root"
        for expected_step, opt_id in path:
            self.assertEqual(current, expected_step)
            step = get_step(current)
            opt = find_option(step, opt_id)
            self.assertIsNotNone(opt)
            assert opt is not None
            answers.append(
                {
                    "field": step.field_label,
                    "value": opt.label,
                    "urgent": "1" if opt.urgent else "0",
                }
            )
            current = resolve_next_step(step, opt)

        self.assertEqual(current, STEP_DETAILS)
        self.assertFalse(is_urgent_case(answers))
        summary = format_symptom_summary(answers, "Болит при подъеме по лестнице")
        self.assertIn("Правая", summary)
        self.assertIn("Колено", summary)
        self.assertIn("Болит при подъеме по лестнице", summary)

    def test_chest_pain_marks_urgent(self) -> None:
        step = get_step("pain_area")
        opt = find_option(step, "chest")
        self.assertIsNotNone(opt)
        assert opt is not None
        self.assertTrue(opt.urgent)
        self.assertTrue(is_urgent_case([{"field": "Где болит", "value": opt.label, "urgent": "1"}]))


class TestStorage(unittest.TestCase):
    def test_consultation_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db = ConsultationStorage(Path(tmpdir) / "test.sqlite3")
            cid = db.start_consultation(101, "• Боль: Голова")
            self.assertEqual(db.get_latest_consultation_id(101), cid)
            self.assertEqual(db.get_consultation_summary(cid), "• Боль: Голова")

            db.add_message(cid, "user", "Болит голова")
            db.add_message(cid, "model", "Возможные причины...", model_used="gemini-3.5-flash-lite")
            db.add_message(cid, "user", "А можно выпить воды?")

            hist = db.get_history(cid, limit=10)
            self.assertEqual(len(hist), 3)
            self.assertEqual(hist[0]["role"], "user")
            self.assertEqual(hist[1]["role"], "model")
            self.assertEqual(hist[2]["text"], "А можно выпить воды?")

            recent = db.get_recent_consultations(101, limit=5)
            self.assertEqual(len(recent), 1)
            self.assertEqual(recent[0]["summary"], "• Боль: Голова")


class TestFormattingAndFallback(unittest.TestCase):
    def test_markdown_to_html_and_splitting(self) -> None:
        raw = "### Возможные причины\n- **Мигрень** и *усталость* <test>\n`код`"
        converted = markdown_to_telegram_html(raw)
        self.assertIn("<b>Возможные причины</b>", converted)
        self.assertIn("• <b>Мигрень</b>", converted)
        self.assertIn("<i>усталость</i>", converted)
        self.assertIn("&lt;test&gt;", converted)
        self.assertIn("<code>код</code>", converted)

        long_text = "\n\n".join(["Абзац " + ("а" * 400) for _ in range(15)])
        chunks = split_telegram_message(long_text, max_length=1000)
        self.assertGreater(len(chunks), 1)
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 1000)

    def test_model_fallback_on_429(self) -> None:
        calls: list[str] = []

        class FakeModels:
            def generate_content(self, *, model: str, contents: object, config: object) -> object:
                calls.append(model)
                if model == "gemini-3.5-flash-lite":
                    raise RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded")
                return SimpleNamespace(text="Готовый ответ от резервной модели")

        fake_client = SimpleNamespace(models=FakeModels())
        service = GeminiDoctorService(
            api_key="test-key",
            primary_models=("gemini-3.5-flash-lite", "gemini-3.1-flash-lite"),
            deep_models=("gemini-helium",),
            client=fake_client,  # type: ignore[arg-type]
        )

        reply = asyncio.run(service.generate_reply([], "Болит правое колено"))
        self.assertEqual(calls, ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"])
        self.assertEqual(reply.model_used, "gemini-3.1-flash-lite")
        self.assertIn("Готовый ответ", reply.text)


class TestVercelStatelessBot(unittest.TestCase):
    def test_all_stateless_callback_paths_fit_64_bytes(self) -> None:
        max_len = 0

        def walk(path: list[int]) -> None:
            nonlocal max_len
            step_id, answers = replay_path(path)
            encoded = encode_path(path)
            self.assertEqual(decode_path(encoded), path)
            for prefix in ("p:", "go:", "dp:", "det:", "ask:"):
                cb_len = len(f"{prefix}{encoded}".encode("utf-8"))
                max_len = max(max_len, cb_len)
                self.assertLessEqual(cb_len, 64, f"Callback too long: {prefix}{encoded}")
            if step_id in {STEP_DETAILS, STEP_FREE_TEXT}:
                self.assertTrue(answers)
                return
            step = get_step(step_id)
            for idx in range(len(step.options)):
                walk([*path, idx])

        walk([])
        self.assertLessEqual(max_len, 32)

    def test_fastapi_health_and_webhook_secret_guard(self) -> None:
        import os
        from fastapi.testclient import TestClient

        os.environ["TELEGRAM_BOT_TOKEN"] = "123456:TESTTOKEN"
        os.environ["GEMINI_API_KEY"] = "test-gemini-key"

        import app as vercel_app

        vercel_app._CACHED_RUNTIME = None
        client = TestClient(vercel_app.app)

        res = client.get("/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["bot"], "DrGood")

        # Reject webhook request with missing/wrong secret token
        bad = client.post("/api/webhook", json={"update_id": 1})
        self.assertEqual(bad.status_code, 403)


if __name__ == "__main__":
    unittest.main()
