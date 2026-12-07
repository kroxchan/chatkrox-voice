import unittest
from persona import build_instructions, normalize_persona, DEFAULT_PERSONA, GREETING_INSTRUCTIONS


class PersonaTests(unittest.TestCase):
    def test_empty_uses_default(self):
        self.assertIn(DEFAULT_PERSONA, build_instructions(' \n'))

    def test_persona_is_real_agent_instructions(self):
        try:
            from livekit.agents import Agent
        except ImportError:
            self.skipTest('Install livekit extra for Agent instruction test')
        text = '你是一位英语口语教练。每次只问一个问题。'
        agent = Agent(instructions=build_instructions(text))
        self.assertIn(text, agent.instructions)
        self.assertIn('不授予额外能力', agent.instructions)

    def test_invalid_type_length_and_controls(self):
        for value in [None, {}, 42, 'x' * 4001, 'bad\x00prompt']:
            with self.subTest(value_type=type(value).__name__):
                with self.assertRaisesRegex(ValueError, 'persona_invalid'):
                    normalize_persona(value)
        self.assertEqual(normalize_persona('a' * 4000), 'a' * 4000)

    def test_newlines_and_greeting(self):
        self.assertEqual(normalize_persona(' 角色\n语气 '), '角色\n语气')
        self.assertIn('当前角色', GREETING_INSTRUCTIONS)


if __name__ == '__main__':
    unittest.main()
