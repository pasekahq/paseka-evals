"""The Python reader agrees with the Rust tests of extract.rs (paseka 7cd8fffc, v0.1.4-nightly.20261224)
for stage c, and the switches bring back the rules of d8aa01e3."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "gardener-schema"))
import parse  # noqa: E402
import run  # noqa: E402

OK = '{"summary":"Ada moved.","candidates":[{"entity":"Ada","kind":"person","fact":"Ada moved to Sample Town.","message":2,"attribute":null,"about":"person"}]}'
STRICT = {'strict': True, 'ttl_strict': True, 'date_strict': True}


def one(**extra):
    c = {"entity": "A", "kind": "person", "fact": "A", "message": 1, "about": "owner"}
    c.update(extra)
    import json
    return json.dumps({"summary": "s", "candidates": [c]})


class Engine(unittest.TestCase):
    def test_a_history_answer_has_a_summary_and_message_numbers(self):
        summary, kept, dropped, n = parse.parse_history(OK, 2)
        self.assertEqual((summary, kept[0]['message'], kept[0]['attribute'], dropped, n), ('Ada moved.', 2, None, [], 1))
        _, kept, dropped, _ = parse.parse_history(OK, 1)
        self.assertEqual((kept, dropped[0][1].why), ([], 'candidate names a message not in the transcript'))
        _, kept, dropped, _ = parse.parse_history(
            '{"summary":"s","candidates":[{"entity":"A","kind":"person","fact":"A","about":"owner"}]}', 1)
        self.assertEqual(dropped[0][1].why, 'candidate lacks its message number')
        for text in ['{"summary":"","candidates":[]}', '{"candidates":[]}', '{"summary":"s","candidates":[],"x":1}',
                     '{"summary":"s","candidates":"none"}', 'not json', '[1]', '```json\n{}']:
            with self.assertRaises(parse.Malformed, msg=text):
                parse.parse_history(text, 1)

    def test_a_bad_candidate_is_dropped_alone(self):
        for text in [one(kind='robot'), one(confidence=2), one(about='boss'), one(message=1.5), one(x=1),
                     one(entity=None), one(type=3)]:
            _, kept, dropped, n = parse.parse_history(text, 1)
            self.assertEqual((len(kept), len(dropped), n), (0, 1, 1), text)
            with self.assertRaises(parse.Malformed, msg=text):
                parse.parse_history(text, 1, **STRICT)

    def test_an_unknown_ttl_kind_is_absent_and_its_candidate_kept(self):
        _, kept, dropped, _ = parse.parse_history(one(ttl_kind='bogus'), 1)
        self.assertEqual((kept[0]['ttl_kind'], kept[0]['ttl_raw'], dropped), (None, 'bogus', []))
        with self.assertRaises(parse.Malformed):
            parse.parse_history(one(ttl_kind='bogus'), 1, ttl_strict=True, strict=True)

    def test_dates(self):
        _, kept, _, _ = parse.parse_history(one(valid_from='1931-05-14', valid_to='1969-12-31'), 1)
        self.assertEqual((kept[0]['valid_from'], kept[0]['valid_to']), (-1219276800, -1))
        for date in ["May", "05-14", "May 14", "14.05", "--05-14", "1931-02-30"]:
            _, kept, dropped, _ = parse.parse_history(one(valid_from=date, valid_to=date), 1)
            self.assertEqual((kept[0]['valid_from'], kept[0]['valid_to'], dropped), (None, None, []), date)
            with self.assertRaises(parse.Malformed):
                parse.parse_history(one(valid_from=date), 1, date_strict=True, strict=True)
        text = '```json\n' + one(valid_from='2024-05-01', valid_to='2024-05-31', ttl_kind='contacts', confidence=0.9) + '\n```'
        _, kept, _, _ = parse.parse_history(text, 1)
        self.assertEqual((kept[0]['valid_from'], kept[0]['valid_to'], kept[0]['ttl_kind']), (1714521600, 1717199999, 'contacts'))

    def test_the_stage_c_keys(self):
        _, kept, dropped, _ = parse.parse_history(
            one(about='moment', type='milestone', mine=True, matters=7, close=True, retold=True), 1)
        c = kept[0]
        self.assertEqual((c['about'], c['topic'], c['mine'], c['matters'], c['close'], c['retold'], dropped),
                         ('moment', 'milestone', True, 3, True, True, []))
        self.assertEqual(parse.screen(c), 'moment')
        _, kept, dropped, _ = parse.parse_history(one(ended=True, counterpart=True, takes_back=True), 1)
        self.assertEqual((kept[0]['ended'], kept[0]['counterpart'], kept[0]['takes_back'], dropped), (True, True, True, []))
        _, kept, _, _ = parse.parse_history(one(type='hobby', mine='yes', matters=-1), 1)
        self.assertEqual((kept[0]['topic'], kept[0]['mine'], kept[0]['matters']), (None, None, None))
        _, kept, _, _ = parse.parse_history(one(mine=False), 1)
        self.assertEqual(parse.screen(kept[0]), 'foreign')
        _, kept, _, _ = parse.parse_history(one(matters=1, retold=True), 1)
        self.assertEqual(parse.screen(kept[0]), 'minor')
        _, kept, _, _ = parse.parse_history(one(matters=1), 1)
        self.assertIsNone(parse.screen(kept[0]))

    def test_audit(self):
        text = ('{"summary":"s","candidates":['
                '{"entity":"Ada","kind":"person","fact":"Ada moved.","message":1,"about":"person"},'
                '{"entity":"Ada","kind":"person","fact":"Ada waits.","message":2,"ttl_kind":"status","about":"person"},'
                '{"entity":"Bo","kind":"person","fact":"Bo is item 7.","message":7,"about":"person"}]}')
        n, bad, off = parse.audit(text, 2)
        self.assertEqual((n, [b[1] for b in bad]), (3, ['candidate ttl_kind is unknown', 'candidate names a message not in the transcript']))


class Render(unittest.TestCase):
    S = {'id': 'x', 'source': 'dialogue', 'session': 'tg-dm-1', 'messages': [
        {'who': 'user', 'at': 1714521600, 'text': '  hello  '}, {'who': 'assistant', 'at': 1714521660, 'text': 'hi'}]}
    T = {'id': 'y', 'source': 'dialogue', 'session': 'tg-dm-2', 'messages': [{'who': 'user', 'at': 1714521600, 'text': 'x'}]}

    def test_one_unit(self):
        text, n, ends = run.transcript([self.S])
        self.assertEqual(text, 'Source: dialogue\nGroup: chat:dialogue\nFirst-hand: yes\nUnit: tg-dm-1\n\n'
                               '[1] 2024-05-01 00:00 user: hello\n[2] 2024-05-01 00:01 assistant: hi\n')
        self.assertEqual((n, ends), (2, [2]))

    def test_a_pack(self):
        text, n, ends = run.transcript([self.S, self.T])
        self.assertIn('Units: 2 short units of the group, each opened by its line `Unit: ...`\n\nUnit: tg-dm-1\n[1] ', text)
        self.assertIn('\nUnit: tg-dm-2\n[3] 2024-05-01 00:00 user: x\n', text)
        self.assertEqual((n, ends), (3, [2, 3]))

    def test_groups_and_retry(self):
        self.assertEqual(run.group_key({'source': 'legacy-library-notes', 'session': 'notes/a-b'}),
                         'chat:legacy-library-notes:notes')
        self.assertEqual(run.retry_prompt('p', 'answer is not JSON'),
                         'p\nYour previous answer broke the output schema: answer is not JSON. Answer again with one '
                         'JSON object in the schema of the system prompt and nothing else.\n')

    def test_spread(self):
        self.assertEqual(run.spread([0, 1, 2, 3, 4], [False] * 5), [0, 4, 2, 1, 3])
        self.assertEqual(run.spread([0, 1, 2], [False, False, True]), [2, 0, 1])


if __name__ == '__main__':
    unittest.main()
