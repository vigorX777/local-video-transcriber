import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import highlights


def sample_final(source):
    return {
        "source": {"path": str(source), "duration_seconds": 60},
        "sections": [{"paragraphs": [
            {"source_segment_ids": [0, 1], "text": "一个带有清晰结论的观点。"},
            {"source_segment_ids": [2, 3], "text": "一个带有反转和收束的故事。"},
        ]}],
    }


def sample_whisper():
    return {"transcription": [
        {"text": "第一个观点开头", "offsets": {"from": 0, "to": 10000}},
        {"text": "第一个观点结论", "offsets": {"from": 10000, "to": 22000}},
        {"text": "第二个故事铺垫", "offsets": {"from": 22000, "to": 36000}},
        {"text": "第二个故事反转", "offsets": {"from": 36000, "to": 52000}},
    ]}


class HighlightTests(unittest.TestCase):
    def test_blank_prompt_falls_back_and_long_prompt_is_rejected(self):
        self.assertEqual(highlights.normalized_prompt("  "), highlights.DEFAULT_HIGHLIGHT_PROMPT)
        with self.assertRaisesRegex(ValueError, "8000"):
            highlights.normalized_prompt("x" * 8001)

    def test_candidate_units_keep_text_and_source_ids_without_timestamps_for_model(self):
        units = highlights.candidate_units(sample_final(Path("/tmp/source.mp4")), sample_whisper())
        self.assertEqual([item["id"] for item in units], ["unit-1", "unit-2"])
        self.assertEqual(units[0]["start_id"], 0)
        self.assertEqual(units[1]["end_id"], 3)
        self.assertNotIn("start_ms", {key: units[0][key] for key in ("id", "start_id", "end_id", "text")})

    def test_first_pass_rejects_unknown_ids_and_invalid_scores(self):
        value = {"candidates": [
            {"unit_id": "unit-1", "keep": True, "type": "观点", "reason": "有结论", "hook": "反常识", "scores": {"hook": 5, "tension": 4, "density": 4, "standalone": 5, "closure": 4}},
            {"unit_id": "other", "keep": True, "type": "观点", "reason": "", "hook": "", "scores": {"hook": 5, "tension": 5, "density": 5, "standalone": 5, "closure": 5}},
            {"unit_id": "unit-2", "keep": True, "type": "观点", "reason": "", "hook": "", "scores": {"hook": 8, "tension": 0, "density": 0, "standalone": 0, "closure": 0}},
        ]}
        accepted = highlights.validate_first_pass(value, ["unit-1", "unit-2"])
        self.assertEqual([item["unit_id"] for item in accepted], ["unit-1"])

    def test_public_artifact_never_exposes_source_path(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            output = root / "outputs" / "sample"
            work = root / "work" / "sample"
            source = root / "private" / "source.mp4"
            output.mkdir(parents=True)
            work.mkdir(parents=True)
            source.parent.mkdir()
            source.touch()
            (output / "transcript.final.json").write_text(json.dumps(sample_final(source)), encoding="utf-8")
            (work / "transcript.whisper.json").write_text(json.dumps(sample_whisper()), encoding="utf-8")
            result = highlights.HighlightManager(root).public(output)
            self.assertTrue(result["available"])
            self.assertNotIn(str(source), json.dumps(result, ensure_ascii=False))

    def test_discovery_uses_two_rounds_without_sending_timestamps(self):
        requests = []
        first = {"candidates": [{"unit_id": "unit-1", "keep": True, "type": "反常识观点", "reason": "结论鲜明", "hook": "先给结论", "scores": {"hook": 5, "tension": 4, "density": 4, "standalone": 5, "closure": 4}}]}
        second = {"candidates": [{"unit_id": "unit-1", "reason": "适合单独转发"}]}
        def model(settings, api_key, prompt, payload, schema, heartbeat=None):
            requests.append(payload)
            return first if payload["phase"] == "first" else second
        settings = {"provider": "ollama", "ollama_model": "test", "highlight_prompt": highlights.DEFAULT_HIGHLIGHT_PROMPT}
        with patch.object(highlights, "model_json", side_effect=model):
            candidates = highlights.discover(sample_final(Path("/tmp/source.mp4")), sample_whisper(), settings, "")
        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["source_segment_ids"], [0, 1])
        serialized = json.dumps(requests, ensure_ascii=False)
        self.assertNotIn("start_ms", serialized)
        self.assertNotIn("end_ms", serialized)

    def test_discovery_emits_prepare_batches_comparison_and_finalization_progress(self):
        first = {"candidates": [{"unit_id": "unit-1", "keep": True, "type": "观点", "reason": "结论", "hook": "钩子", "scores": {"hook": 5, "tension": 4, "density": 4, "standalone": 5, "closure": 4}}]}
        second = {"candidates": [{"unit_id": "unit-1", "reason": "独立成立"}]}
        progress = []
        def model(*args, **kwargs):
            return first if args[3]["phase"] == "first" else second
        settings = {"provider": "ollama", "ollama_model": "test", "highlight_prompt": highlights.DEFAULT_HIGHLIGHT_PROMPT}
        with patch.object(highlights, "model_json", side_effect=model):
            highlights.discover(sample_final(Path("/tmp/source.mp4")), sample_whisper(), settings, "", lambda **item: progress.append(item))
        self.assertEqual(progress[0]["stage"], "preparing")
        self.assertIn("first_pass", [item["stage"] for item in progress])
        self.assertIn("second_pass", [item["stage"] for item in progress])
        self.assertEqual(progress[-1]["stage"], "finalizing")


if __name__ == "__main__":
    unittest.main()
