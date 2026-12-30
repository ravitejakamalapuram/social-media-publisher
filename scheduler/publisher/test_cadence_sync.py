"""Run with: python3 -B -m unittest discover -s scheduler/publisher -p 'test_cadence_sync.py'"""
import datetime as dt
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cadence_sync as c

NOW = dt.datetime(2026, 12, 27, 6, 0, tzinfo=dt.timezone.utc)  # 11:30 IST
YT = c.CHANNELS['How To Hero']['youtube']


def card(**over):
    item = {'id': 'idea-1', 'type': 'video', 'status': 'approved', 'title': 'T', 'driveId': 'DRIVE1', 'version': '1',
            'data': {'app': 'How To Hero', 'yt': 'Why is the sky blue?', 'ig': 'Sky. #space'}}
    item['data'].update(over.pop('data', {}))
    item.update(over)
    return item


def post(status='published', url='gdrive://DRIVE1/video.mp4', links=None, pid='x', channel=YT):
    return {'id': pid, 'status': status, 'channelIds': [channel], 'media': [{'url': url}], 'links': links or {},
            'scheduledAt': '2026-12-28T14:00:00.000Z', 'publishedAt': '2026-12-28T14:01:00.000Z' if status == 'published' else ''}


class Matching(unittest.TestCase):
    def test_a_card_is_found_by_its_file_its_upload_name_or_the_first_move(self):
        uploaded = {'id': 'b', 'media': [{'url': 'gdrive://OTHER', 'name': 'inbox-idea-1.mp4'}]}
        moved = {'id': 'inbox_idea-1_youtube', 'media': []}
        other = post(url='gdrive://DRIVE10/video.mp4', pid='c')
        self.assertEqual([x['id'] for x in c.posts_of(card(), [post(pid='a'), uploaded, moved, other])],
                         ['a', 'b', 'inbox_idea-1_youtube'])


    def test_a_cleaned_replacement_file_still_counts(self):
        swapped = {'id': 'b', 'media': [{'url': 'gdrive://OTHER', 'name': 'inbox-idea-1-clean.mp4'}]}
        self.assertEqual(c.posts_of(card(), [swapped]), [swapped])


class Alerts(unittest.TestCase):
    def test_the_owner_hears_only_after_a_day(self):
        now = c.parse('2026-12-30T12:00:00Z')
        with mock.patch.object(c.p, 'alert') as alert:
            c.stuck({'id': 'x', 'title': 't', 'updatedAt': '2026-12-30T11:00:00Z'}, 'Not in Cadence', 'why', now)
            alert.assert_not_called()
            c.stuck({'id': 'x', 'title': 't', 'updatedAt': '2026-12-29T11:00:00Z'}, 'Not in Cadence', 'why', now)
            alert.assert_called_once()


class WriteBack(unittest.TestCase):
    links = {YT: 'https://www.youtube.com/watch?v=abcdefghijk'}

    def test_links_are_recorded_but_the_card_waits_for_facebook(self):
        change = c.write_back(card(), [post(links=self.links)], ['facebook'])
        self.assertNotIn('status', change)
        self.assertEqual(change['data']['posted'], {'youtube': 'https://youtu.be/abcdefghijk'})
        self.assertEqual(change['data']['postedIds'], {'youtube': 'abcdefghijk'})
        self.assertEqual(change['data']['publishAt'], '2026-12-28T14:01:00.000Z')

    def test_the_card_is_posted_when_nothing_is_left(self):
        item = card(data={'posted': {'facebook': 'https://fb/1'}})
        self.assertEqual(c.write_back(item, [post(links=self.links)], ['facebook'])['status'], 'posted')

    def test_a_post_still_scheduled_keeps_the_card_approved_and_nothing_new_changes_nothing(self):
        self.assertIsNone(c.write_back(card(), [post(status='scheduled')], []))
        done = card(status='posted', data={'posted': {'youtube': 'https://youtu.be/abcdefghijk'}})
        self.assertIsNone(c.write_back(done, [post(links=self.links)], []))


class Times(unittest.TestCase):
    def test_a_future_slot_is_kept(self):
        at = c.post_time(card(slot='2027-01-05T18:00:00+05:30'), 'How To Hero', [], NOW)
        self.assertEqual(at.isoformat(), '2027-01-05T18:00:00+05:30')

    def test_a_missed_slot_takes_the_next_free_day(self):
        taken = [dt.datetime(2026, 12, 27, 14, 0, tzinfo=dt.timezone.utc)]  # today 19:30 IST
        at = c.post_time(card(slot='2026-12-20T19:30:00+05:30'), 'How To Hero', taken, NOW)
        self.assertEqual(at.isoformat(), '2026-12-28T19:30:00+05:30')

    def test_news_goes_ahead_of_the_backlog(self):
        at = c.post_time(card(source='news'), 'How To Hero', [], NOW)
        self.assertEqual(at.isoformat(), '2026-12-27T12:30:00+05:30')

    def test_a_missed_one_off_waits_for_a_person(self):
        self.assertIsNone(c.post_time(card(data={'youtubeAt': '2026-12-20T06:00:00+05:30'}), 'How To Hero', [], NOW))


class Words(unittest.TestCase):
    def test_a_one_off_never_posts_its_internal_title(self):
        item = card(title='Teaser 1 (27 Dec 12:30)', data={'app': 'Anaadi', 'channel': 'anaadi', 'youtubeAt': 'x'})
        with self.assertRaisesRegex(ValueError, 'no caption'):
            c.texts(item, 'Anaadi')

    def test_anaadi_youtube_declares_ai_category_and_language(self):
        item = card(data={'app': 'Anaadi', 'channel': 'anaadi', 'meta': {'youtube': {'title': 'T', 'text': 'word ' * 200}}})
        words = c.texts(item, 'Anaadi')
        self.assertEqual(words['facebook']['content'], words['instagram']['content'])
        self.assertIn('facebook', c.CHANNELS['Anaadi'])
        self.assertEqual({k: words['youtube']['youtube'][k] for k in ('aiGenerated', 'categoryId', 'language')},
                         {'aiGenerated': True, 'categoryId': '27', 'language': 'te'})
        self.assertLessEqual(len(words['bluesky']['content']), 300)

    def test_captions_need_no_public_video_link(self):
        item = card(data={'app': 'How To Hero', 'ig': 'How it works #a', 'yt': 'T'})
        def only_youtube(platform, *args):
            self.assertEqual(platform, 'youtube')
            return {'description': 'd', 'title': 't', 'categoryId': 28, 'madeForKids': False}
        with mock.patch.object(c.p, 'post_for', only_youtube):
            words = c.texts(item, 'How To Hero')
        self.assertEqual(words['threads']['content'], 'How it works #a')

    def test_long_videos_skip_platforms_that_refuse_them(self):
        self.assertEqual([x for x in ('youtube', 'instagram', 'threads', 'bluesky', 'telegram') if c.fits(x, 130_000_000, 304)],
                         ['youtube', 'instagram'])


class Run(unittest.TestCase):
    def go(self, items, posts, schedule):
        def inbox(body):
            if body['action'] == 'list':
                return {'items': items if body['type'] == 'video' else []}
            return {}
        with mock.patch.dict(os.environ, {'CADENCE_TOKEN': 't'}), mock.patch.object(c.p, 'inbox', inbox), \
                mock.patch.object(c, 'all_posts', lambda: posts), mock.patch.object(c, 'schedule', schedule), \
                mock.patch.object(c.switches, 'load'), mock.patch.object(c, 'owed', lambda *a: []):
            return c.run(NOW)

    def test_only_a_card_not_yet_in_cadence_is_sent(self):
        sent = []
        items = [card(), card(id='idea-2', driveId='DRIVE2'), card(id='idea-3', driveId='DRIVE3', data={'handPost': True})]
        self.go(items, [post(status='scheduled')], lambda item, app, at, channels, lists: sent.append((item['id'], list(channels))))
        self.assertEqual(sent, [('idea-2', ['youtube', 'instagram', 'threads', 'facebook'])])

    def test_a_platform_already_posted_is_not_sent_again(self):
        sent = []
        self.go([card(data={'posted': {'facebook': 'https://fb/1'}})], [],
                lambda item, app, at, channels, lists: sent.append(list(channels)))
        self.assertEqual(sent, [['youtube', 'instagram', 'threads']])

    def test_a_card_that_only_facebook_has_posted_is_still_sent(self):
        self.assertTrue(c.sendable(card(data={'posted': {'facebook': 'https://fb/1'}})))
        self.assertFalse(c.sendable(card(data={'posted': {'youtube': 'https://youtu.be/x'}})))

    def test_a_file_too_big_for_a_platform_is_not_uploaded_for_it_again(self):
        sent = []
        big = card(data={'refused': {'file': card()['driveId'], 'platforms': ['threads']}})
        self.go([big], [], lambda item, app, at, channels, lists: sent.append(list(channels)))
        self.assertEqual(sent, [['youtube', 'instagram', 'facebook']])
        self.assertEqual(c.too_big(dict(big, driveId='A-NEW-FILE')), [])

    def test_telegram_alone_gets_a_smaller_copy_of_a_big_video(self):
        def schedule(small):
            made = []
            def upload(item_id, drive_id, name, mime, smaller=False):
                return small if smaller else ('big', 60_000_000, 60)
            with mock.patch.object(c, 'upload', upload), \
                    mock.patch.object(c, 'texts', lambda *a: {k: {'content': 'x'} for k in ('threads', 'telegram')}), \
                    mock.patch.object(c, 'cadence', lambda name, args: made.append(args['mediaUrls'])):
                refused = c.schedule(card(), 'Anaadi', NOW, {'threads': 'A', 'telegram': 'B'}, {})
            return made, refused
        self.assertEqual(schedule(('small', 40_000_000, 60)), ([['big'], ['small']], []))
        self.assertEqual(schedule(None), ([['big']], ['telegram']))

    def test_a_new_card_goes_before_one_that_only_misses_a_channel(self):
        sent = []
        self.go([card(), card(id='idea-2', driveId='DRIVE2', slot='2027-03-01T19:30:00+05:30')],
                [post(status='scheduled', url='gdrive://x', pid='inbox_idea-1_yt') | {'media': [{'name': 'inbox-idea-1.mp4'}]}],
                lambda item, *a: sent.append(item['id']))
        self.assertEqual(sent, ['idea-2', 'idea-1'])

    def test_without_a_token_nothing_happens(self):
        with mock.patch.dict(os.environ, {'CADENCE_TOKEN': ''}), mock.patch.object(c, 'all_posts') as listed:
            self.assertEqual(c.run(NOW), 0)
        listed.assert_not_called()


if __name__ == '__main__':
    unittest.main()
