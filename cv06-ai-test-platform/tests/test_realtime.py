import unittest
from unittest.mock import patch
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from realtime_client import build_realtime_url
from server import Handler, SUPPORTED_REALTIME_MODELS, normalize_messages


class FakeRealtimeConnection:
    def __init__(self):
        self.sent = []
        self.events = iter([
            {"type": "session.created", "session": {"id": "sess_test"}},
            {"type": "session.updated", "session": {"id": "sess_test"}},
            {
                "type": "response.done",
                "response": {
                    "id": "resp_tool",
                    "status": "completed",
                    "model": "gpt-realtime-2",
                    "output": [{
                        "type": "function_call",
                        "call_id": "call_1",
                        "name": "get_device_status",
                        "arguments": "{}",
                    }],
                },
            },
            {
                "type": "response.done",
                "response": {
                    "id": "resp_final",
                    "status": "completed",
                    "model": "gpt-realtime-2",
                    "usage": {"total_tokens": 12},
                    "output": [{
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "Oven is online."}],
                    }],
                },
            },
        ])

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def send_json(self, event):
        self.sent.append(event)

    def receive_json(self):
        return next(self.events)


class RealtimeConfigTest(unittest.TestCase):
    def test_build_realtime_url_for_21(self):
        self.assertEqual(
            build_realtime_url("https://api.openai.com/v1", "gpt-realtime-2.1"),
            "wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1",
        )

    def test_both_cv06_realtime_models_are_supported(self):
        self.assertEqual(
            SUPPORTED_REALTIME_MODELS,
            {"gpt-realtime-2", "gpt-realtime-2.1"},
        )

    def test_existing_realtime_path_is_not_duplicated(self):
        self.assertEqual(
            build_realtime_url("wss://api.openai.com/v1/realtime", "gpt-realtime-2"),
            "wss://api.openai.com/v1/realtime?model=gpt-realtime-2",
        )

    def test_normalize_messages_keeps_only_text_chat_history(self):
        self.assertEqual(
            normalize_messages([
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": [{"type": "output_text", "text": "hi"}]},
                {"type": "function_call", "name": "ignored"},
                {"role": "system", "content": "ignored"},
            ]),
            [
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": "hi"},
            ],
        )

    def test_chat_uses_realtime_and_returns_tool_result(self):
        connection = FakeRealtimeConnection()
        with patch("server.connect_realtime", return_value=connection), patch("server.write_json"):
            result = Handler.run_chat(None, {
                "apiKey": "test-key-not-logged",
                "model": "gpt-realtime-2",
                "temperatureUnit": "F",
                "input": [{"role": "user", "content": "Is the oven online?"}],
            })

        self.assertEqual(result["transport"], "realtime-websocket")
        self.assertEqual(result["model"], "gpt-realtime-2")
        self.assertEqual(result["outputText"], "Oven is online.")
        self.assertEqual(result["toolCalls"][0]["name"], "get_device_status")
        self.assertEqual(result["input"][-1], {"role": "assistant", "content": "Oven is online."})
        self.assertTrue(any(
            event.get("item", {}).get("type") == "function_call_output"
            for event in connection.sent
        ))
        self.assertNotIn("test-key-not-logged", str(result))


if __name__ == "__main__":
    unittest.main()
