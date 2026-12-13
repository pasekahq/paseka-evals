"""The Python reader agrees with the Rust tests of extract.rs (paseka main d8aa01e3) for stage c,
and the variant switches do what the issue proposes."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gardener-schema"))
import parse  # noqa: E402

OK = '{"summary":"Ada moved.","candidates":[{"entity":"Ada","kind":"person","fact":"Ada moved to Sample Town.","message":2,"attribute":null,"about":"person"}]}'


class Strict(unittest.TestCase):
    def test_rust_history_cases(self):
        summary, kept, dropped, n = parse.parse_history(OK, 2)
        self.assertEqual((summary, kept[0]['message'], kept[0]['attribute'], dropped, n), ('Ada moved.', 2, None, [], 1))
        for text, count in [
            (OK, 1),
            ('{"summary":"","candidates":[]}', 1),
            ('{"summary":"s","candidates":[{"entity":"A","kind":"person","fact":"A","about":"owner"}]}', 1),
            ('{"summary":"s","candidates":[],"x":1}', 1),
            ('not json', 1), ('[1]', 1), ('```json\n{}', 1),
            ('{"summary":"s","candidates":[{"entity":"A","kind":"robot","fact":"A","message":1,"about":"owner"}]}', 1),
            ('{"summary":"s","candidates":[{"entity":"A","kind":"person","fact":"A","message":1,"confidence":2,"about":"owner"}]}', 1),
            ('{"summary":"s","candidates":[{"entity":"A","kind":"person","fact":"A","message":1,"valid_from":"May","about":"owner"}]}', 1),
            ('{"summary":"s","candidates":[{"entity":"A","kind":"person","fact":"A","message":1,"about":"boss"}]}', 1),
            ('{"summary":"s","candidates":[{"entity":"A","kind":"person","fact":"A","message":1,"ttl_kind":"status","about":"owner"}]}', 1),
            ('{"summary":"s","candidates":[{"entity":"A","kind":"person","fact":"A","message":1.5,"about":"owner"}]}', 1),
        ]:
            with self.assertRaises(parse.Malformed, msg=text):
                parse.parse_history(text, count)

    def test_fenced_and_dates(self):
        text = '```json\n{"summary":"s","candidates":[{"entity":"A","kind":"person","fact":"A","message":1,"valid_from":"2024-05-01","valid_to":"2024-05-31","ttl_kind":"contacts","confidence":0.9,"about":"person"}]}\n```'
        _, kept, _, _ = parse.parse_history(text, 1)
        self.assertEqual((kept[0]['valid_from'], kept[0]['valid_to'], kept[0]['ttl_kind']), (1714521600, 1717199999, 'contacts'))

    def test_enum_values_outside_the_prompt_are_valid(self):
        for v in ('personal', 'general', 'never_cache'):
            text = '{"summary":"s","candidates":[{"entity":"A","kind":"person","fact":"A","message":1,"ttl_kind":"%s","about":"owner"}]}' % v
            parse.parse_history(text, 1)


class Variants(unittest.TestCase):
    TEXT = ('{"summary":"s","candidates":['
            '{"entity":"Ada","kind":"person","fact":"Ada moved.","message":1,"about":"person"},'
            '{"entity":"Ada","kind":"person","fact":"Ada waits.","message":2,"ttl_kind":"status","about":"person"},'
            '{"entity":"Bo","kind":"person","fact":"Bo is item 7.","message":7,"about":"person"}]}')

    def test_drop_and_ttl_none(self):
        _, kept, dropped, n = parse.parse_history(self.TEXT, 2, drop_bad=True, ttl_none=True)
        self.assertEqual((len(kept), kept[1]['ttl_kind'], len(dropped), n), (2, None, 1, 3))
        self.assertEqual(dropped[0][1].why, 'candidate names a message not in the transcript')
        _, kept, dropped, _ = parse.parse_history(self.TEXT, 2, drop_bad=True)
        self.assertEqual((len(kept), len(dropped)), (1, 2))
        with self.assertRaises(parse.Malformed):
            parse.parse_history(self.TEXT, 2, ttl_none=True)

    def test_audit(self):
        n, bad, off = parse.audit(self.TEXT, 2)
        self.assertEqual((n, [b[1] for b in bad]), (3, ['candidate ttl_kind is unknown', 'candidate names a message not in the transcript']))


if __name__ == '__main__':
    unittest.main()
