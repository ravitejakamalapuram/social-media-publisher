"""Run with: python3 -B -m unittest publisher/test_dms.py"""
import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import dms

NOW = dt.datetime(2026, 12, 16, 12, 0, tzinfo=dt.timezone.utc)


def card(cid, ep, **data):
    return {'id': cid, 'title': f'Nachiketa Part {ep}', 'version': 1,
            'data': dict({'channel': 'anaadi', 'group': 'nachiketa', 'episode': ep}, **data)}


class CommentDms(unittest.TestCase):
    def setUp(self):
        self.part1 = card('p1', 1, postedIds={'instagram': 'm1'},
                          commentAsk={'keyword': ['Nachiketa', 'నచికేత'], 'dm': '🙏 {title}: {url}'})
        self.part2 = card('p2', 2, posted={'instagram': 'https://ig/p2'}, postedTimes={'instagram': '2026-12-16T11:00:00+00:00'})
        self.comments = [
            {'id': 'c1', 'author': 'a', 'text': 'nachiketa 🙏', 'at': '2026-12-15T10:00:00+0000'},
            {'id': 'c2', 'author': 'b', 'text': 'నచికేత', 'at': '2026-12-15T11:00:00+0000'},
            {'id': 'c3', 'author': 'c', 'text': 'nice video', 'at': '2026-12-15T12:00:00+0000'},
            {'id': 'c4', 'author': 'd', 'text': 'Nachiketa', 'at': '2026-12-01T12:00:00+0000'},  # past Meta's 7 days
        ]
        self.sent, self.updates = [], []
        self.saved = (dms.inbox, dms.social)
        cards = {'p1': self.part1, 'p2': self.part2}

        def inbox(body):
            if body['action'] == 'list':
                return {'items': list(cards.values())}
            if body['action'] == 'get':
                return {'item': cards[body['id']]}
            self.updates.append(body)
            cards[body['id']] = dict(cards[body['id']], data=body['set']['data'])
            return {}

        def social(body):
            if body['action'] == 'comments':
                self.assertEqual(body['videoId'], 'm1')
                return {'comments': self.comments}
            self.sent.append(body)
            return {'privateReply': {'existing': False}}
        dms.inbox, dms.social = inbox, social
        self.cards = cards

    def tearDown(self):
        dms.inbox, dms.social = self.saved

    def test_keyword_commenters_get_one_dm_with_the_next_parts_link(self):
        self.assertEqual(dms.run(NOW), 0)
        self.assertEqual([b['commentId'] for b in self.sent], ['c1', 'c2'])
        self.assertEqual(self.sent[0]['text'], '🙏 Nachiketa Part 2: https://ig/p2')
        self.assertEqual(self.sent[0]['account'], 'anaadi')
        st = self.cards['p1']['data']['commentDms']['instagram']
        self.assertEqual((st['sent'], st['expired'], st['failed']), (2, 1, 0))
        dms.run(NOW)  # the cursor skips what was handled
        self.assertEqual([b['commentId'] for b in self.sent], ['c1', 'c2'])
        self.assertEqual(self.cards['p1']['data']['commentDms']['instagram']['expired'], 1)

    def test_a_failed_dm_is_tried_again_next_run(self):
        real = dms.social
        def flaky(body):
            if body['action'] == 'privateReply' and body['commentId'] == 'c2' and not getattr(self, 'ok', False):
                raise RuntimeError('Meta 500')
            return real(body)
        dms.social = flaky
        self.assertEqual(dms.run(NOW), 1)
        self.ok = True
        dms.run(NOW)
        self.assertEqual([b['commentId'] for b in self.sent], ['c1', 'c2'])

    def test_a_question_that_mentions_the_keyword_is_not_an_ask(self):
        self.comments.append({'id': 'c5', 'author': 'e', 'text': "Who was Nachiketa's father?", 'at': '2026-12-15T13:00:00+0000'})
        self.comments.append({'id': 'c6', 'author': 'f', 'text': 'Nachiketa Nachiketa 🙏🙏', 'at': '2026-12-15T14:00:00+0000'})
        dms.run(NOW)
        self.assertEqual([b['commentId'] for b in self.sent], ['c1', 'c2', 'c6'])

    def test_nothing_is_sent_before_the_next_part_is_live(self):
        self.part2['data'].pop('posted')
        dms.run(NOW)
        self.assertEqual(self.sent, [])

    def test_keyword_comments_on_an_asking_post_need_no_reply_card(self):
        items = [self.part1, self.part2]
        self.assertTrue(dms.is_ask_comment(items, 'instagram', 'm1', 'NACHIKETA!', NOW))
        self.assertFalse(dms.is_ask_comment(items, 'instagram', 'm1', 'Who is Yama?', NOW))
        self.assertFalse(dms.is_ask_comment(items, 'instagram', 'm1', 'Was Nachiketa scared?', NOW))
        self.assertFalse(dms.is_ask_comment(items, 'youtube', 'm1', 'Nachiketa', NOW))
        later = NOW + dms.dt.timedelta(days=40)  # past KEEP_DAYS dms no longer answers, so a reply card is made
        self.assertFalse(dms.is_ask_comment(items, 'instagram', 'm1', 'Nachiketa', later))
        self.assertFalse(dms.is_ask_comment(items, 'instagram', 'other', 'Nachiketa'))


if __name__ == '__main__':
    unittest.main()
