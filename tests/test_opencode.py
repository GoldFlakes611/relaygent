import unittest

from relaygent import opencode


class ParseTests(unittest.TestCase):
    def test_text_delta(self):
        parsed = opencode.parse_line(
            '{"type":"text","timestamp":1,"sessionID":"ses_1",'
            '"part":{"type":"text","sessionID":"ses_1","text":"hi"}}'
        )
        self.assertEqual(parsed.kind, "text")
        self.assertEqual(parsed.text, "hi")
        self.assertEqual(parsed.session_id, "ses_1")

    def test_tool(self):
        parsed = opencode.parse_line(
            '{"type":"tool_use","sessionID":"ses_1","part":{"type":"tool","tool":"bash",'
            '"state":{"status":"completed","input":{"cmd":"ls"},"output":"ok"}}}'
        )
        self.assertEqual(parsed.kind, "tool")
        self.assertIn("bash", parsed.text)
        self.assertEqual(parsed.meta["tool"], "bash")

    def test_step_finish_usage(self):
        parsed = opencode.parse_line(
            '{"type":"step_finish","sessionID":"ses_1","part":{"type":"step_finish",'
            '"cost":0.5,"tokens":{"input":4,"output":2}}}'
        )
        self.assertEqual(parsed.kind, "step_finish")
        self.assertEqual(opencode.usage_from(parsed.meta),
                         {"cost": 0.5, "tokens": {"input": 4, "output": 2}})

    def test_error(self):
        parsed = opencode.parse_line(
            '{"type":"error","sessionID":"ses_1","error":{"type":"x","message":"boom"}}'
        )
        self.assertEqual(parsed.kind, "error")
        self.assertEqual(parsed.text, "boom")

    def test_reasoning_and_unknown_are_skipped(self):
        self.assertIsNone(opencode.parse_line('{"type":"reasoning","sessionID":"s"}'))
        self.assertIsNone(opencode.parse_line('{"type":"something_new","sessionID":"s"}'))

    def test_malformed(self):
        with self.assertRaises(opencode.ProtocolError):
            opencode.parse_line("not json")
        with self.assertRaises(opencode.ProtocolError):
            opencode.parse_line('{"type":"text"}')


if __name__ == "__main__":
    unittest.main()
