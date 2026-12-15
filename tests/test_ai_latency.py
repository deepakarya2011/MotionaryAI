'''Regression tests for AI start-up latency handling.

* The effort profile's output budget must reach the OpenRouter request.
* The documented latency-routing preference must be sent without changing the
  model or forcing a provider.
* The worker must report request/first-token/complete phases and a timing line.
'''
from __future__ import annotations

import json
import unittest
from unittest.mock import patch

from core.ai.openrouter_provider import OpenRouterProvider


class Stop(Exception):
    '''Sentinel: the request was captured before any network call.'''


def capture_payload(max_output_tokens=None, endpoints=1) -> dict:
    provider = OpenRouterProvider("test-key", "provider/model")
    captured = {}

    def fake_request(path, method="GET", payload=None):
        captured["path"] = path
        captured["payload"] = payload
        raise Stop()

    with patch.object(provider, "_has_multiple_endpoints", return_value=endpoints > 1), \
            patch.object(provider, "_request", fake_request):
        with self_assert_raises():
            provider.generate("system", "prompt", max_output_tokens=max_output_tokens)
    return captured


def self_assert_raises():
    import contextlib

    @contextlib.contextmanager
    def _ctx():
        try:
            yield
        except Stop:
            return
        raise AssertionError("expected the captured request to stop the call")

    return _ctx()


class TestOpenRouterRequestShape(unittest.TestCase):
    def test_output_budget_is_sent(self):
        payload = capture_payload(24000)["payload"]
        self.assertEqual(payload["max_tokens"], 24000)
        self.assertTrue(payload["stream"])

    def test_no_budget_when_not_supplied(self):
        payload = capture_payload()["payload"]
        self.assertNotIn("max_tokens", payload)

    def test_reasoning_limited_so_budget_is_not_consumed_before_output(self):
        provider = OpenRouterProvider("test-key", "provider/model")
        provider._endpoint_cache = [{"supported_parameters": ["max_tokens", "reasoning_effort"]}]
        captured = {}

        def fake_request(path, method="GET", payload=None):
            captured["payload"] = payload
            raise Stop()

        with patch.object(provider, "_request", fake_request), self_assert_raises():
            provider.generate("system", "prompt", max_output_tokens=24000)
        self.assertEqual(captured["payload"]["reasoning_effort"], "low")   # kept, not removed
        self.assertEqual(captured["payload"]["max_tokens"], 24000)
        self.assertTrue(captured["payload"]["stream"])

    def test_reasoning_effort_not_sent_when_model_does_not_support_it(self):
        provider = OpenRouterProvider("test-key", "provider/model")
        provider._endpoint_cache = [{"supported_parameters": ["max_tokens"]}]
        captured = {}

        def fake_request(path, method="GET", payload=None):
            captured["payload"] = payload
            raise Stop()

        with patch.object(provider, "_request", fake_request), self_assert_raises():
            provider.generate("system", "prompt", max_output_tokens=8000)
        self.assertNotIn("reasoning_effort", captured["payload"])

    def test_reasoning_effort_omitted_when_endpoint_list_is_unknown(self):
        provider = OpenRouterProvider("test-key", "provider/model")
        with patch("core.ai.openrouter_provider.urllib.request.urlopen", side_effect=OSError("offline")):
            self.assertEqual(provider._supported_parameters(), set())

    def test_latency_routing_only_for_multi_provider_models(self):
        single = capture_payload(8000, endpoints=1)["payload"]
        self.assertNotIn("provider", single)            # nothing to reorder: request unchanged
        self.assertEqual(single["model"], "provider/model")
        multi = capture_payload(8000, endpoints=3)["payload"]
        self.assertEqual(multi["model"], "provider/model")   # model never changed
        self.assertEqual(multi["provider"], {"sort": "latency"})
        self.assertNotIn("order", multi["provider"])       # no provider hard-coded
        self.assertNotIn("only", multi["provider"])
        self.assertNotIn("ignore", multi["provider"])

    def test_endpoint_lookup_defaults_to_single_on_failure(self):
        provider = OpenRouterProvider("test-key", "provider/model")
        with patch("core.ai.openrouter_provider.urllib.request.urlopen", side_effect=OSError("offline")):
            self.assertFalse(provider._has_multiple_endpoints())
        self.assertIsNone(provider._endpoint_cache)   # not cached: retried next time

    def test_endpoint_lookup_counts_endpoints(self):
        provider = OpenRouterProvider("test-key", "provider/model")

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return json.dumps({"data": {"endpoints": [{"name": "a"}, {"name": "b"}]}}).encode()

        with patch("core.ai.openrouter_provider.urllib.request.urlopen", return_value=Response()):
            self.assertTrue(provider._has_multiple_endpoints())

    def test_prompt_content_unchanged(self):
        payload = capture_payload()["payload"]
        self.assertEqual(payload["messages"][0], {"role": "system", "content": "system"})
        self.assertEqual(payload["messages"][1], {"role": "user", "content": "prompt"})

    def test_stream_delivers_chunks_incrementally(self):
        provider = OpenRouterProvider("test-key", "provider/model")

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                for piece in ("{", '"files"', ":{}"):
                    event = {"choices": [{"delta": {"content": piece}}]}
                    yield f"data: {json.dumps(event)}\n\n".encode()
                yield b"data: [DONE]\n\n"

        seen = []
        with patch.object(provider, "_request", return_value=Response()):
            result = provider.generate("system", "prompt", on_chunk=seen.append)
        self.assertEqual(seen, ["{", '"files"', ":{}"])   # streamed, not one blob
        self.assertEqual(result, '{"files":{}')

    def test_reasoning_phase_is_progress_not_output(self):
        provider = OpenRouterProvider("test-key", "provider/model")

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def __iter__(self):
                for event in ({"choices": [{"delta": {"reasoning": "thinking..."}}]},
                              {"choices": [{"delta": {"content": "answer"}}]}):
                    yield f"data: {json.dumps(event)}\n\n".encode()
                yield b"data: [DONE]\n\n"

        thinking, chunks = [], []
        with patch.object(provider, "_request", return_value=Response()):
            result = provider.generate("system", "prompt", on_chunk=chunks.append,
                                       on_thinking=thinking.append)
        self.assertEqual(thinking, ["thinking..."])       # shown as live progress
        self.assertEqual(chunks, ["answer"])
        self.assertEqual(result, "answer")                # reasoning never parsed


class TestWorkerTiming(unittest.TestCase):
    def _worker(self, on_chunk_behaviour):
        from workers.ai_generation_worker import AIGenerationWorker

        class Manager:
            def generate(self, provider, model, system_prompt, user_prompt, on_chunk=None,
                         cancel_event=None, **kwargs):
                self.kwargs = kwargs
                on_chunk_behaviour(on_chunk)
                return "full response"

        worker = AIGenerationWorker(Manager(), "OpenRouter", "provider/model", "system", "prompt",
                                    parent_folder=None)
        return worker, worker.manager

    def test_phases_and_timing_report(self):
        worker, manager = self._worker(lambda on_chunk: (on_chunk("a"), on_chunk("b")))
        phases = []
        chunks = []
        worker.phase.connect(lambda *args: phases.append(args[0]))
        worker.chunk.connect(chunks.append)
        worker._generate("system", "prompt")
        self.assertEqual(chunks, ["a", "b"])
        self.assertEqual(phases, ["request", "first_token", "complete"])
        report = worker.timing_report()
        self.assertIn("submitted", report)
        self.assertIn("first token", report)
        self.assertIn("complete", report)

    def test_output_budget_still_forwarded(self):
        worker, manager = self._worker(lambda on_chunk: on_chunk("x"))
        worker._generate("system", "prompt")
        self.assertEqual(manager.kwargs["max_output_tokens"], 16000)   # Medium profile


if __name__ == "__main__":
    unittest.main()
