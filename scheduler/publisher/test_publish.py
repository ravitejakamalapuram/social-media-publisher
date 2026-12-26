"""Run with: python3 -B -m unittest publisher/test_publish.py"""
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import publish
import replies
import switches


class Extras(unittest.TestCase):
    def test_first_comment_is_the_pin_question(self):
        self.assertEqual(publish.first_comment('youtube', {'pin': ' Why does GPS never send anything? '}), 'Why does GPS never send anything?')
        self.assertIsNone(publish.first_comment('youtube', {}))
        self.assertIsNone(publish.first_comment('youtube', {'pin': {'x': 1}}))

    def test_instagram_gets_no_first_comment_with_a_hashtag(self):
        self.assertIsNone(publish.first_comment('instagram', {'pin': 'What next? #space'}))
        self.assertIsNone(publish.first_comment('instagram', {'pin': 'Is it #1 for you?'}))
        self.assertEqual(publish.first_comment('instagram', {'pin': 'Is C# hard?'}), 'Is C# hard?')

    def test_playlist_by_kind_card_wins_and_other_channels_have_none(self):
        self.assertEqual(publish.APP, 'How To Hero')
        lists = publish.CHANNELS['How To Hero']['youtube']['playlists']
        self.assertEqual(publish.playlist_for({'id': 'news-x', 'source': 'news'}, {}), lists['news'])
        self.assertEqual(publish.playlist_for({'id': 'idea-x'}, {'kind': 'fact'}), lists['default'])
        self.assertEqual(publish.playlist_for({'id': 'idea-x'}, {'playlist': ' Space '}), 'Space')
        publish.APP = 'Chinni Slokalu'
        try:
            self.assertIsNone(publish.playlist_for({'id': 'x'}, {}))
        finally:
            publish.APP = 'How To Hero'


class PostFor(unittest.TestCase):
    """The body sent to Social Media Publisher for one video, with the Drive and job lookups stubbed out."""
    def setUp(self):
        self.saved = (publish.platform_file, publish.job_exists, publish.instagram_cover, publish.instagram_video, publish.video_seconds)
        publish.platform_file = lambda platform, item, data, cache: item['driveId']
        publish.video_seconds = lambda item, data, cache: 45.0
        publish.job_exists = lambda key: True  # so Instagram keeps the Drive file and asks for no public link
        publish.instagram_cover = lambda item, data: None
        self.item = {'id': 'idea-gps', 'driveId': 'VID', 'title': 'GPS Never Sends Anything #shorts'}
        self.data = {'yt': 'GPS Never Sends Anything #shorts', 'ig': 'how gps works\nFollow @howtohero.official #gps', 'pin': 'Did you know your phone only listens?',
                     'thumb': 'THUMB', 'kind': 'explainer'}

    def tearDown(self):
        publish.platform_file, publish.job_exists, publish.instagram_cover, publish.instagram_video, publish.video_seconds = self.saved

    def test_youtube_gets_the_first_comment_and_a_playlist(self):
        post = publish.post_for('youtube', self.item, self.data, {})
        self.assertEqual(post['firstComment'], 'Did you know your phone only listens?')
        self.assertEqual(post['playlists'], ['How Things Work'])
        self.assertEqual(post['privacy'], 'public')  # Social Media Publisher refuses a first comment on a private upload

    def test_instagram_gets_the_first_comment_and_facebook_the_cover(self):
        self.assertEqual(publish.post_for('instagram', self.item, self.data, {})['firstComment'], 'Did you know your phone only listens?')
        fb = publish.post_for('facebook', self.item, self.data, {})
        self.assertEqual(fb['thumbnail'], {'driveFileId': 'THUMB'})
        self.assertNotIn('firstComment', fb)

    def test_chinni_invites_anaadi_to_collab_and_links_it_on_youtube(self):
        self.assertNotIn('collaborators', publish.post_for('instagram', self.item, self.data, {}))
        publish.APP = 'Chinni Slokalu'
        try:
            self.assertEqual(publish.post_for('instagram', self.item, self.data, {})['collaborators'], ['anaadikatha'])
            yt = publish.post_for('youtube', self.item, self.data, {})
            self.assertTrue(yt['description'].endswith('https://www.youtube.com/@AnaadiKatha'))
            again = publish.post_for('youtube', self.item, dict(self.data, ig=yt['description']), {})
            self.assertEqual(again['description'].count('@AnaadiKatha'), 1)
        finally:
            publish.APP = 'How To Hero'

    def test_cross_link_never_overflows_the_description(self):
        full = 'అ' * 1666  # 4,998 bytes
        self.assertEqual(publish.cross_link(full, 'More: https://x'), full)
        self.assertEqual(publish.cross_link('Story', 'More: https://x'), 'Story\n\nMore: https://x')
        self.assertEqual(publish.cross_link('Story', None), 'Story')

    def test_threads_gets_the_shared_public_link_and_one_hashtag(self):
        made = []
        publish.job_exists = lambda key: False
        publish.instagram_video = lambda item, data: made.append(1) or {'driveFileId': 'IGCOPY', 'url': 'https://x/idea-gps-instagram.mp4'}
        data = dict(self.data, meta={'threads': {'text': 'Your phone never talks to GPS satellites. #gps #science'}})
        cache = {}
        ig = publish.post_for('instagram', self.item, data, cache)
        th = publish.post_for('threads', self.item, data, cache)
        self.assertEqual(th['video'], {'url': 'https://x/idea-gps-instagram.mp4'})
        self.assertEqual(ig['video']['url'], th['video']['url'])
        self.assertEqual(made, [1])  # one copy for both
        self.assertEqual(th['text'], 'Your phone never talks to GPS satellites. #gps')
        self.assertEqual(th['key'], 'idea-gps-threads')

    def test_threads_counts_emojis_as_bytes(self):
        self.assertEqual(publish.threads_len('a🌊'), 5)
        self.assertEqual(publish.threads_len('అఆ'), 2)
        self.assertEqual(publish.threads_len(publish.fit('a' * 497 + '\n🌊🌊', 500, 't', 'threads')), 497)

    def test_a_card_without_pin_or_thumb_posts_as_before(self):
        data = {'yt': 'T #shorts', 'ig': 'c'}
        for p in ('youtube', 'instagram', 'facebook'):
            post = publish.post_for(p, self.item, data, {})
            self.assertNotIn('firstComment', post)
            self.assertNotIn('thumbnail', post)


class QuotedReply(unittest.TestCase):
    def test_instruction_notes(self):
        self.assertEqual(replies.quoted_reply('just say "🙏 Thank you"'), '🙏 Thank you')
        self.assertEqual(replies.quoted_reply('🙏 Thank you just say "🙏 Thank you "'), '🙏 Thank you')
        self.assertEqual(replies.quoted_reply("just say 'Thanks'"), 'Thanks')
        self.assertEqual(replies.quoted_reply('reply: “జై శ్రీరామ్ 🙏”'), 'జై శ్రీరామ్ 🙏')

    def test_other_notes(self):
        self.assertEqual(replies.quoted_reply('too formal, make it warmer'), '')
        self.assertEqual(replies.quoted_reply('Glad you liked "Hanuman Chalisa"'), '')
        self.assertEqual(replies.quoted_reply(''), '')
        self.assertEqual(replies.quoted_reply('don\'t say "sorry"'), '')
        self.assertEqual(replies.quoted_reply('no reply: spam, say "x"'), '')

class ReplyPosted(unittest.TestCase):
    def test_a_reply_another_run_claimed_is_not_posted(self):
        item = {'id': 'reply-yt-1', 'status': 'approved', 'note': '', 'data': {'platform': 'youtube', 'commentId': '1', 'reply': 'Thanks'}}
        posted = []

        def fake_inbox(req):
            if req['action'] == 'list':
                return {'items': [item] if req['status'] == 'approved' else []}
            raise RuntimeError('already_claimed: replies holds it')
        old = (replies.inbox, replies.social, replies.DRY)
        replies.inbox, replies.social, replies.DRY = fake_inbox, lambda req: posted.append(req), False
        try:
            self.assertEqual(replies.post_approved(), 0)
        finally:
            replies.inbox, replies.social, replies.DRY = old
        self.assertEqual(posted, [])

    def test_posted_is_the_platform_link_so_the_inbox_live_card_has_a_button(self):
        item = {'id': 'reply-ig-1', 'status': 'approved', 'note': '', 'data': {'platform': 'instagram', 'commentId': '1', 'reply': 'Thank you',
                                                      'url': 'https://www.instagram.com/reel/x/'}}
        sent = []
        old = (replies.inbox, replies.social, replies.DRY)
        replies.inbox = lambda req: {'items': [item] if req['status'] == 'approved' else []} if req['action'] == 'list' else sent.append(req) or {}
        replies.social = lambda req: {'reply': {'id': 'r9'}}
        replies.DRY = False
        try:
            self.assertEqual(replies.post_approved(), 0)
        finally:
            replies.inbox, replies.social, replies.DRY = old
        self.assertEqual([r['action'] for r in sent], ['claim', 'update'])  # claimed before posting
        data = sent[1]['set']['data']
        self.assertEqual(data['posted'], {'instagram': 'https://www.instagram.com/reel/x/'})
        self.assertEqual((data['replied']['text'], data['replied']['replyId']), ('Thank you', 'r9'))


    def run_with(self, items):
        sent, social = [], []
        old = (replies.inbox, replies.social, replies.DRY)
        replies.inbox = lambda req: {'items': [i for i in items if i['status'] == req['status']]} if req['action'] == 'list' else sent.append(req) or {}
        replies.social = lambda req: social.append(req) or {'reply': {'id': 'r9'}}
        replies.DRY = False
        try:
            self.assertEqual(replies.post_approved(), 0)
        finally:
            replies.inbox, replies.social, replies.DRY = old
        return social

    def test_approved_posts_the_draft_even_with_a_note(self):
        social = self.run_with([{'id': 'a', 'status': 'approved', 'note': 'looks good', 'data': {'platform': 'instagram', 'commentId': '1', 'reply': 'Draft 🙏'}}])
        self.assertEqual([s['text'] for s in social], ['Draft 🙏'])

    def test_rejected_with_a_quoted_reply_posts_it_after_deleting_the_wrong_one(self):
        social = self.run_with([
            {'id': 'b', 'status': 'rejected', 'note': 'just say "🙏 Thank you"', 'data': {'platform': 'instagram', 'commentId': '2', 'reply': 'x', 'replaceReplyId': 'old1'}},
            {'id': 'c', 'status': 'rejected', 'note': 'no reply: spam', 'data': {'platform': 'instagram', 'commentId': '3', 'reply': 'x'}},
            {'id': 'd', 'status': 'rejected', 'note': 'say "hi"', 'data': {'platform': 'instagram', 'commentId': '4', 'replied': {'text': 'hi'}}},
        ])
        self.assertEqual([(s['action'], s.get('replyId') or s.get('text')) for s in social], [('deleteReply', 'old1'), ('reply', '🙏 Thank you')])


class PlatformSwitches(unittest.TestCase):
    CH = {'How To Hero': {'postTo': {'youtube': '', 'threads': ''}}, 'Anaadi': {'postTo': {'youtube': 'anaadi'}}, 'Empty': {}}

    def tearDown(self):
        switches.use({})

    def test_declares_a_comments_and_a_posting_tick_per_platform_and_a_whole_channel_tick(self):
        keys = [(x['section'], x['col'], x['label']) for x in switches.declare(self.CH)]
        self.assertIn(('How To Hero', 'Threads', 'Comments'), keys)
        self.assertIn(('How To Hero', 'Whole channel', 'Posting'), keys)
        self.assertIn(('Anaadi', 'YouTube', 'Posting'), keys)
        self.assertFalse([k for k in keys if k[0] == 'Empty'])
        self.assertTrue(all(x['default'] is True and x['type'] == 'bool' and len(x['key']) <= 40 for x in switches.declare(self.CH)))

    def test_everything_is_on_until_the_owner_turns_it_off(self):
        switches.use({})
        self.assertTrue(switches.on('How To Hero', 'threads', 'comments'))
        switches.use({'howtohero.threads.comments': False, 'anaadi.all.posting': False})
        self.assertFalse(switches.on('How To Hero', 'threads', 'comments'))
        self.assertTrue(switches.on('How To Hero', 'threads', 'posting'))
        self.assertFalse(switches.on('Anaadi', 'youtube', 'posting'))  # the whole channel is paused
        self.assertTrue(switches.on('Anaadi', 'youtube', 'comments'))  # pausing posts leaves comments alone

    def test_an_unreadable_inbox_leaves_every_switch_on(self):
        def broken(_):
            raise RuntimeError('down')
        switches.use({'howtohero.threads.comments': False})
        switches.load(broken)
        self.assertFalse(switches.on('How To Hero', 'threads', 'comments'))  # a failed read keeps what was loaded before
        switches.use({})
        switches.load(broken)
        self.assertTrue(switches.on('How To Hero', 'threads', 'comments'))

    def test_comment_reading_and_posting_follow_the_switches(self):
        switches.use({'anaadi.threads.comments': False})
        got = replies.accounts({'Anaadi': {'postTo': {'youtube': 'anaadi', 'threads': ''}}})
        self.assertEqual([a[2] for a in got if a[0] == 'Anaadi'], ['youtube'])
        switches.use({'anaadi.instagram.posting': False})
        self.assertIsNone(publish.series_account('anaadi', 'instagram', 'x'))


class ReplyAccounts(unittest.TestCase):
    def test_every_channel_with_its_own_account_and_main_accounts_only_for_the_default(self):
        got = replies.accounts({
            'How To Hero': {'postTo': {'youtube': '', 'instagram': '', 'linkedin': ''}, 'icon': '🦸'},
            'Anaadi': {'postTo': {'youtube': 'anaadi'}},
            'Broken': {'postTo': {'youtube': ''}},
            'Empty': {}})
        self.assertIn(('How To Hero', '🦸', 'youtube', ''), got)
        self.assertIn(('How To Hero', '🦸', 'instagram', ''), got)
        self.assertNotIn('linkedin', [a[2] for a in got])
        self.assertIn(('Anaadi', '💬', 'youtube', 'anaadi'), got)
        self.assertFalse([a for a in got if a[0] in ('Broken', 'Empty')])
        self.assertFalse([a for a in got if a[0] != 'How To Hero' and not a[3]])

    def test_threads_replies_are_read_where_post_to_names_threads(self):
        got = replies.accounts({'How To Hero': {'postTo': {'threads': ''}}})
        self.assertIn(('How To Hero', '🦸', 'threads', ''), got)
        self.assertTrue(replies.item_id('threads', 'ABC_1').startswith('reply-th-'))

    def test_the_default_channel_keeps_its_main_accounts_when_its_post_to_is_empty(self):
        for channels in ({}, {'How To Hero': {'postToError': 'bad cell'}, 'Chinni Slokalu': {'postTo': {'youtube': 'chitti'}}}):
            got = replies.accounts(channels)
            self.assertEqual(sorted(a[2] for a in got if a[0] == 'How To Hero'), ['facebook', 'instagram', 'youtube'])
        self.assertIn(('Chinni Slokalu', '💬', 'youtube', 'chitti'), got)




class InstagramSeries(unittest.TestCase):
    """Serialized channels on Instagram: pacing by timesIST and the caption built from the YouTube text."""
    CFG = {'account': 'anaadi', 'timesIST': ['13:00', '19:30'], 'follow': 'Follow @anaadikatha'}

    def at(self, s):
        return publish.dt.datetime.fromisoformat(s)

    def test_one_post_per_time(self):
        due = lambda posts, now: publish.ig_series_due([self.at(p) for p in posts], self.CFG, self.at(now))
        self.assertTrue(due([], '2026-11-27T10:00:00+05:30'))  # the first ever post goes out at once
        self.assertFalse(due(['2026-11-26T19:31:00+05:30'], '2026-11-27T10:00:00+05:30'))  # nothing since 19:30
        self.assertTrue(due(['2026-11-26T19:31:00+05:30'], '2026-11-27T13:05:00+05:30'))
        self.assertFalse(due(['2026-11-27T13:05:00+05:30'], '2026-11-27T18:00:00+05:30'))
        self.assertTrue(due(['2026-11-27T13:05:00+05:30'], '2026-11-27T19:35:00+05:30'))

    def test_caption_from_youtube_text_with_follow_and_five_hashtags(self):
        item = {'id': 'video-ep5', 'title': 'Ep 5'}
        data = {'meta': {'youtube': {'title': 'కాదన్న కొడుకులు | Anaadi Ep 5 #shorts',
                                     'text': 'కథ.\n#a #b #c #d #e #f #g'}}}
        cap = publish.ig_series_caption(item, data, self.CFG)
        self.assertTrue(cap.startswith('కాదన్న కొడుకులు | Anaadi Ep 5\n\nకథ.'))
        self.assertNotIn('#shorts', cap)
        self.assertIn('Follow @anaadikatha', cap)
        self.assertLessEqual(len(publish.re.findall(r'(?<!\S)#[^\s#]+', cap)), 5)

    def test_card_caption_wins(self):
        data = {'meta': {'instagram': {'text': 'Own caption'}, 'youtube': {'title': 'x', 'text': 'y'}}}
        self.assertEqual(publish.ig_series_caption({'id': 'v', 'title': 't'}, data, self.CFG), 'Own caption\n\nFollow @anaadikatha')
        ask = {'meta': {'instagram': {'text': "Own caption\n\nభాగం 2 కావాలంటే comment లో 'నచికేత' అని రాయండి"}}, 'commentAsk': {'keyword': ['నచికేత']}}
        self.assertNotIn('Follow', publish.ig_series_caption({'id': 'v', 'title': 't'}, ask, self.CFG))
        share = {'meta': {'instagram': {'text': 'Own caption\n\nమనసు బాగాలేని ఒకరికి ఇది పంపండి 🙏'}}, 'shareAsk': True}
        self.assertNotIn('Follow', publish.ig_series_caption({'id': 'v', 'title': 't'}, share, self.CFG))
        self.assertEqual(publish.fallback_text({'title': 't'}, {'shareAsk': True}), 't')
        data = {'meta': {'instagram': {'text': 'Own caption\n\nభాగం 7 కోసం Follow అవ్వండి'}}}
        self.assertEqual(publish.ig_series_caption({'id': 'v', 'title': 't'}, data, self.CFG), 'Own caption\n\nభాగం 7 కోసం Follow అవ్వండి')

    def test_episodes_go_out_in_order(self):
        now = self.at('2026-11-28T12:00:00+00:00')
        card = lambda ep, at, ig=None, group=None: {'id': f"{group or 'saga'}{ep}", 'driveId': 'd', 'data': dict(
            {'episode': ep, 'publishAt': at, 'posted': {'instagram': ig} if ig else {}}, **({'group': group} if group else {}))}
        nxt = lambda items: publish.ig_series_next(items, now, 'anaadi')[0]['id']
        items = [card(3, '2026-11-20T00:00:00+00:00'), card(1, '2026-11-22T00:00:00+00:00', ig='u1'),
                 card(2, '2026-11-25T00:00:00+00:00'), card(4, '2026-11-26T00:00:00+00:00')]
        self.assertEqual(nxt(items), 'saga2')  # by episode, not by YouTube date
        items[2] = card(2, '2026-11-29T00:00:00+00:00')  # episode 2 not live yet: nothing later may jump ahead
        self.assertEqual(nxt(items), 'saga2')
        self.assertFalse(publish.ig_series_ready(publish.ig_series_next(items, now, 'anaadi')[0], now))
        # each group keeps its own order; a group whose next episode is still scheduled doesn't hold the others
        lokas = [card(1, '2026-12-01T00:00:00+00:00', group='lokas'), card(2, '2026-12-04T00:00:00+00:00', group='lokas')]
        items[2] = card(2, '2026-11-25T00:00:00+00:00')
        self.assertEqual(nxt(items + lokas), 'saga2')
        self.assertEqual(publish.ig_series_next([card(1, '2026-11-22T00:00:00+00:00', ig='u1')], now, 'anaadi'), (None, []))

    def test_pilot_groups_wait_for_youtube_only(self):
        now = self.at('2026-11-28T12:00:00+00:00')
        card = lambda ep, at, group: {'id': f'{group}{ep}', 'driveId': 'd', 'data': {'episode': ep, 'publishAt': at, 'posted': {}, 'group': group}}
        items = [card(1, '2026-11-20T00:00:00+00:00', 'garuda'), card(1, '2026-11-25T00:00:00+00:00', 'saga')]
        self.assertEqual(publish.ig_series_next(items, now, 'anaadi')[0]['id'], 'garuda1')
        self.assertEqual(publish.ig_series_next(items, now, 'anaadi', {'garuda'})[0]['id'], 'saga1')
        plan = publish.pipelines.patch_plan(publish.lanes.load())
        self.assertEqual(publish.pipelines.pilot_groups(plan), {'bhakti', 'divya', 'garuda'})
        promoted = publish.pipelines.patch_plan(publish.lanes.load(), {('Anaadi · Garuda Purana', 'plan'): {'role': 'proven'}})
        self.assertEqual(publish.pipelines.pilot_groups(promoted), {'bhakti', 'divya'})

    def test_build_priority_card_is_declared(self):
        cards = publish.pipelines.declare(publish.pipeline_ctx())
        keys = {x['key']: x['default'] for x in cards['Anaadi · Build priority']}
        self.assertEqual((keys['mainStockDays'], keys['provenStockDays'], keys['pilotEpisodes']), (14, 9, 3))
        self.assertIs(keys['lightSfx'], False)  # off until the owner turns it on
        role = next(x for x in cards['Anaadi · Mahagatha'] if x['key'] == 'role')
        self.assertEqual((role['default'], role['choices']), ('main', ['main', 'proven', 'pilot', 'paused']))

    def test_chinni_job_card_is_declared(self):
        cards = publish.pipelines.declare(publish.pipeline_ctx())
        chinni = {x['key']: x.get('default') for x in cards['Chinni Slokalu']}
        self.assertEqual((chinni['reelsPerRun'], chinni['maxPendingIdeas'], chinni['buildAheadDays']), (1, 3, 21))
        self.assertNotIn('How To Hero · Jobs', cards)  # that card is declared by the build and scout jobs themselves

    def test_lane_help_names_clock_times(self):
        cards = publish.pipelines.declare(publish.pipeline_ctx())
        help_ = lambda app, key: next(x for x in cards[app] if x['key'] == key)['help']
        self.assertIn('Empty: Mon 20:00, Tue 19:00,', help_('Anaadi · Mahagatha', 'facebookTimes'))
        self.assertIn('Empty: Mon 12:00,', help_('Anaadi · Mahagatha', 'threadsCatchUp'))
        self.assertIn('Empty: 16:00 every day.', help_('Anaadi · Lokas', 'facebookTimes'))
        self.assertNotIn('pilot', help_('Anaadi · Lokas', 'facebookTimes'))
        self.assertIn('YouTube only while this series is a pilot', help_('Anaadi · Bhakti', 'threadsTimes'))

    def test_anaadi_is_configured(self):
        self.assertEqual(publish.IG_SERIES['anaadi']['account'], 'anaadi')
        self.assertIn('anaadi', publish.SERIES)

class AnaadiBuildSwitches(unittest.TestCase):
    def test_card_defaults_are_the_constants(self):
        saved, cache = publish.inbox, dict(publish._INBOX_TIMES)
        publish.inbox = lambda body: {'channels': {}}  # no network: the Inbox's post_times are not under test
        publish._INBOX_TIMES.clear()
        self.addCleanup(lambda: (setattr(publish, 'inbox', saved), publish._INBOX_TIMES.update(cache)))
        pl = publish.pipelines
        card = {x['key']: x['default'] for x in pl.declare(publish.pipeline_ctx())[pl.PRIORITY]}
        self.assertEqual((card['buildPaused'], card['buildMaxPerRun'], card['buildBudgetMinutes']), (True, 1, 120))
        self.assertEqual((card['maxFixes'], card['fixesPerRun']), (3, 1))


class PlannedYouTube(unittest.TestCase):
    """An approved one-off special of a serialized channel is scheduled on YouTube at its own data.youtubeAt."""
    import datetime as dt
    NOW = dt.datetime(2026, 12, 3, 8, 0, tzinfo=dt.timezone.utc)

    def card(self, id_, at='2026-12-19T06:00:00+05:30', **data):
        return {'id': id_, 'version': 2, 'title': 'T', 'driveId': 'v-' + id_,
                'data': dict({'channel': 'anaadi', 'group': 'navagraha', 'episode': 1, 'youtubeAt': at, 'thumb': 'th',
                              'meta': {'youtube': {'title': 'YT title', 'text': 'desc'}}}, **data)}

    def test_pick(self):
        a, b = self.card('a'), self.card('b', '2026-12-19T18:00:00+05:30')
        self.assertEqual([i['id'] for i in publish.planned_youtube_pick([b, a])], ['a', 'b'])
        self.assertEqual(publish.planned_youtube_pick([self.card('a', posted={'youtube': 'u'})]), [])
        self.assertEqual(publish.planned_youtube_pick([self.card('a', channel='nope')]), [])
        self.assertEqual(publish.planned_youtube_pick([self.card('a', youtubeAt=None)]), [])
        self.assertEqual(publish.planned_youtube_pick([dict(self.card('a'), driveId='')]), [])
        # a card in a real series group belongs to the series lanes, never to this path
        self.assertEqual(publish.planned_youtube_pick([self.card('a', group='saga'), self.card('c', group=None)]), [])
        self.assertEqual([i['id'] for i in publish.planned_youtube_pick([self.card('a', publishFails=3), b])], ['b'])  # gave up

    def run_with(self, items, started=False, post_to=None, status='done'):
        posts, updates = [], []
        saved = {k: getattr(publish, k) for k in ('inbox', 'social', 'DRY', 'job_exists', 'IG_SERIES_WAIT')}
        saved_pt = dict(publish._SERIES_POST_TO)
        def fake(body):
            if body['action'] == 'list':
                return {'items': items}
            if body['action'] == 'get':
                return {'item': next(i for i in items if i['id'] == body['id'])}
            if body['action'] == 'update':
                updates.append((body['id'], body['set']))
            return {}
        def social(body):
            if body['action'] != 'get':
                posts.append(body)
            return {'job': {'id': 'j', 'status': status, 'error': 'boom' if status == 'failed' else None,
                            'result': {'url': 'https://yt/' + str(body.get('key'))}}}
        try:
            publish.DRY, publish.inbox, publish.social, publish.IG_SERIES_WAIT = False, fake, social, 0
            publish.job_exists = lambda k: started
            publish._SERIES_POST_TO['anaadi'] = post_to
            code = publish.run_planned_youtube(self.NOW)
        finally:
            for k, v in saved.items():
                setattr(publish, k, v)
            publish._SERIES_POST_TO.clear(); publish._SERIES_POST_TO.update(saved_pt)
        return code, posts, updates

    def test_schedules_one_per_run_on_the_channel_account_with_its_own_time(self):
        code, posts, updates = self.run_with([self.card('a'), self.card('b', '2026-12-19T18:00:00+05:30')])
        self.assertEqual((code, len(posts)), (0, 1))
        p = posts[0]
        self.assertEqual((p['account'], p['privacy'], p['publishAt'], p['title']), ('anaadi', 'private', '2026-12-19T06:00:00+05:30', 'YT title'))
        self.assertEqual((p['video'], p['thumbnail'], p['language']), ({'driveFileId': 'v-a'}, {'driveFileId': 'th'}, 'te'))
        self.assertEqual(updates[-1][1]['status'], 'posted')
        self.assertEqual(updates[-1][1]['data']['posted']['youtube'], 'https://yt/a-youtube')

    def test_follows_posts_to(self):
        self.assertEqual(self.run_with([self.card('a')], post_to={'youtube': 'other'})[1][0]['account'], 'other')
        self.assertEqual(self.run_with([self.card('a')], post_to={'instagram': ''})[1], [])

    def test_a_passed_time_is_not_posted_unless_already_started(self):
        code, posts, updates = self.run_with([self.card('a', '2026-12-03T14:00:00+05:30')])
        self.assertEqual((code, posts), (0, []))
        self.assertIn('youtubeAt', updates[-1][1]['note'])
        code, posts, updates = self.run_with([self.card('a', '2026-12-03T14:00:00+05:30')], started=True)
        self.assertEqual((code, len(posts)), (0, 1))
        self.assertEqual(updates[-1][1]['status'], 'posted')

    def test_failure_counts_runs(self):
        code, posts, updates = self.run_with([self.card('a')], status='failed')
        self.assertEqual(code, 1)
        self.assertEqual(updates[0][1]['data']['publishFails'], 1)
        self.assertEqual(posts[-1], {'action': 'retry', 'id': 'j'})


class PlannedInstagram(unittest.TestCase):
    """A one-off special scheduled on YouTube goes to its channel's Instagram once it is live there."""
    import datetime as dt
    NOW = dt.datetime(2026, 12, 7, 3, 0, tzinfo=dt.timezone.utc)  # 08:30 IST

    def card(self, id_, at='2026-12-07T07:00:00+05:30', **data):
        return {'id': id_, 'version': 2, 'title': 'T', 'driveId': 'v-' + id_, 'status': 'posted',
                'data': dict({'channel': 'anaadi', 'group': 'reel-x', 'youtubeAt': at, 'publishAt': at,
                              'posted': {'youtube': 'https://yt/' + id_},
                              'meta': {'youtube': {'title': 'Bhajan #shorts'}, 'instagram': {'text': 'cap #a'}}}, **data)}

    def test_pick(self):
        a, b = self.card('a'), self.card('b', '2026-12-07T06:00:00+05:30')
        pick = lambda items: [i['id'] for i in publish.planned_instagram_pick(items, self.NOW)]
        self.assertEqual(pick([a, b]), ['b', 'a'])
        self.assertEqual(pick([self.card('a', '2026-12-07T09:00:00+05:30')]), [])  # not live on YouTube yet
        self.assertEqual(pick([self.card('a', posted={})]), [])  # not on YouTube at all
        self.assertEqual(pick([self.card('a', posted={'youtube': 'u', 'instagram': 'i'})]), [])  # done
        self.assertEqual(pick([self.card('a', group='saga')]), [])  # series episodes go through run_ig_series
        self.assertEqual(pick([self.card('a', youtubeAt=None)]), [])
        self.assertEqual(pick([self.card('a', igFails=3)]), [])  # gave up
        self.assertEqual(pick([self.card('a', meta={'youtube': {'title': 'Long chant'}})]), [])  # long-form stays on YouTube

    def run_with(self, items, post_to=None, status='done'):
        posts, updates = [], []
        names = ('inbox', 'social', 'DRY', 'IG_SERIES_WAIT', 'instagram_video', 'instagram_cover',
                 'drop_stale_job', 'remove_public_link')
        saved = {k: getattr(publish, k) for k in names}
        saved_pt = dict(publish._SERIES_POST_TO)
        def fake(body):
            if body['action'] == 'list':
                return {'items': items}
            if body['action'] == 'get':
                return {'item': next(i for i in items if i['id'] == body['id'])}
            if body['action'] == 'update':
                updates.append((body['id'], body['set']))
            return {}
        def social(body):
            posts.append(body)
            return {'job': {'id': 'j', 'status': status, 'error': 'boom' if status == 'failed' else None,
                            'result': {'url': 'https://ig/' + str(body.get('key'))}}}
        try:
            publish.DRY, publish.inbox, publish.social, publish.IG_SERIES_WAIT = False, fake, social, 0
            publish.instagram_video = lambda item, data: {'url': 'https://copy/' + item['id']}
            publish.instagram_cover = lambda item, data: None
            publish.drop_stale_job = lambda key, data: False
            publish.remove_public_link = lambda name: None
            publish._SERIES_POST_TO['anaadi'] = post_to
            code = publish.run_planned_instagram(self.NOW)
        finally:
            for k, v in saved.items():
                setattr(publish, k, v)
            publish._SERIES_POST_TO.clear(); publish._SERIES_POST_TO.update(saved_pt)
        return code, [p for p in posts if p['action'] == 'publish'], updates

    def test_posts_to_the_channel_account_and_records_it(self):
        code, posts, updates = self.run_with([self.card('a')])
        self.assertEqual((code, len(posts)), (0, 1))
        p = posts[0]
        self.assertEqual((p['platform'], p['account'], p['video']), ('instagram', 'anaadi', {'url': 'https://copy/a'}))
        self.assertIn('cap #a', p['caption'])
        self.assertEqual(updates[-1][1]['data']['posted']['instagram'], 'https://ig/a-instagram-link-anaadi')

    def test_follows_posts_to(self):
        self.assertEqual(self.run_with([self.card('a')], post_to={'instagram': 'other'})[1][0]['account'], 'other')
        self.assertEqual(self.run_with([self.card('a')], post_to={'youtube': ''})[1], [])

    def test_failure_counts_runs(self):
        code, posts, updates = self.run_with([self.card('a')], status='failed')
        self.assertEqual(code, 1)
        self.assertEqual(updates[0][1]['data']['igFails'], 1)

if __name__ == '__main__':
    unittest.main()


class Lengths(unittest.TestCase):
    def setUp(self):
        self.saved = publish.inbox, publish.social

    def tearDown(self):
        publish.inbox, publish.social = self.saved

    def test_length_comes_from_drive_without_a_download(self):
        publish.social = lambda body: {'video': {'seconds': 150.2}} if body['action'] == 'video' else self.fail(body)
        publish.inbox = lambda body: self.fail('no download expected')
        self.assertEqual(publish.video_seconds({'id': 'sloka-x', 'driveId': 'd1'}, {}, {}), 150.2)
        self.assertEqual(publish.video_seconds({'id': 'x', 'driveId': 'd1'}, {'videoRef': 'a.mp4 | 47.3 s | x'}, {}), 47.3)

    def test_a_long_reel_goes_everywhere_and_facebook_gets_the_link(self):
        publish.social = lambda body: {'video': {'seconds': 150.0}}
        item = {'id': 'sloka-x', 'driveId': 'd1'}
        self.assertEqual(publish.platform_file('instagram', item, {}, {}), 'd1')
        self.assertEqual(publish.platform_file('facebook', item, {}, {}), 'd1')
        # A Facebook Reel version made by the build wins over posting the long video as a Page video.
        self.assertEqual(publish.platform_file('facebook', item, {'versions': {'facebook': 'v1'}}, {}), 'v1')
        saved = publish.shared_video, publish.job_exists
        publish.shared_video = lambda item, data, cache: {'driveFileId': 'ig', 'url': 'https://x/sloka-x-instagram.mp4'}
        publish.job_exists = lambda key: False
        try:
            self.assertEqual(publish.facebook_video(item, {}, {}, 'k', 'd1'), {'driveFileId': 'd1', 'url': 'https://x/sloka-x-instagram.mp4'})
            self.assertEqual(publish.facebook_video(item, {'videoRef': 'a | 47.3 s | b'}, {}, 'k', 'd1'), {'driveFileId': 'd1'})
        finally:
            publish.shared_video, publish.job_exists = saved

    def test_a_reel_over_45_mb_goes_to_facebook_as_the_compact_copy(self):
        # Anaadi Lokas Ep 1 (81 MB, 62 s): Facebook refuses a Reel sent in parts, so it gets the copy under 40 MB.
        publish.social = lambda body: {'video': {'seconds': 62.0, 'size': 81_000_000}}
        saved = publish.shared_video, publish.job_exists
        publish.shared_video = lambda item, data, cache: {'driveFileId': 'ig', 'url': 'https://x/a-instagram.mp4'}
        publish.job_exists = lambda key: False
        try:
            self.assertEqual(publish.facebook_video({'id': 'a', 'driveId': 'd1'}, {}, {}, 'k', 'd1'), {'driveFileId': 'ig'})
            publish.social = lambda body: {'video': {'seconds': 47.0, 'size': 23_000_000}}
            self.assertEqual(publish.facebook_video({'id': 'a', 'driveId': 'd1'}, {}, {}, 'k', 'd1'), {'driveFileId': 'd1'})
        finally:
            publish.shared_video, publish.job_exists = saved

    def test_copy_is_capped_near_40_mb(self):
        import subprocess
        saved = subprocess.run
        subprocess.run = lambda *a, **k: type('R', (), {'stdout': '62.25\n'})()
        try:
            self.assertEqual(publish.copy_rate('in.mp4'), ['-maxrate', '4940k', '-bufsize', '9880k'])
        finally:
            subprocess.run = saved

    def test_a_job_holding_an_old_big_copy_is_cancelled_once(self):
        calls = []
        def social(body):
            calls.append(body['action'])
            return {'job': {'id': 'j1', 'status': 'failed', 'error': 'process step: Instagram could not process the video'}}
        publish.social = social
        self.assertFalse(publish.drop_stale_job('k', {}))
        self.assertEqual(calls, ['get', 'retry', 'cancel'])
        calls.clear()
        self.assertTrue(publish.drop_stale_job('k', {'igCompact': True}))  # a compact copy's job retries as before
        self.assertEqual(calls, ['get'])
        publish.social = lambda body: {'job': {'id': 'j1', 'status': 'running'}}
        self.assertTrue(publish.drop_stale_job('k', {}))
        # Failed while publishing: Meta may have posted it, so the job retries instead of starting a second post.
        publish.social = lambda body: {'job': {'id': 'j1', 'status': 'failed', 'error': 'publish step: timeout'}}
        self.assertTrue(publish.drop_stale_job('k', {}))

    def test_a_youtube_job_that_failed_uploading_is_cancelled_so_a_new_video_is_used(self):
        calls = []
        def social(body):
            calls.append(body['action'])
            return {'job': {'id': 'j1', 'status': 'failed', 'error': "upload step: Media type 'image/jpeg' is not supported"}}
        publish.social = social
        self.assertFalse(publish.drop_failed_youtube_upload('k'))
        self.assertEqual(calls, ['get', 'retry', 'cancel'])
        # Failed later (thumbnail, playlist, publish): the video may be public, so the job carries on.
        publish.social = lambda body: {'job': {'id': 'j1', 'status': 'failed', 'error': 'publish step: timeout'}}
        self.assertTrue(publish.drop_failed_youtube_upload('k'))
        publish.social = lambda body: {'job': {'id': 'j1', 'status': 'running'}}
        self.assertTrue(publish.drop_failed_youtube_upload('k'))

    def test_facebook_drops_its_big_job_even_after_instagram_made_a_compact_copy(self):
        calls, saved = [], {k: getattr(publish, k) for k in ('social', 'platform_file', 'video_seconds', 'too_big', 'facebook_video')}
        def social(body):
            calls.append(body['action'])
            return {'job': {'id': 'j1', 'status': 'failed', 'error': 'upload step: Meta answered 206: Partial request'}}
        publish.social = social
        publish.platform_file = lambda p, item, data, cache: item['driveId']
        publish.video_seconds = lambda item, data, cache: 62
        publish.too_big = lambda file_id, cache: True
        publish.facebook_video = lambda item, data, cache, key, file_id: {'driveFileId': 'small'}
        try:
            item = {'id': 'e1', 'driveId': 'big', 'title': 'Lokas Ep 1', 'data': {}}
            post = publish.engine_post('facebook', None, item, {'igCompact': True, 'igDriveId': 'small'}, {})
        finally:
            for k, v in saved.items():
                setattr(publish, k, v)
        self.assertEqual(calls, ['get', 'retry', 'cancel'])
        self.assertEqual(post['video'], {'driveFileId': 'small'})

    def test_large_files_download_in_parts(self):
        import base64
        import tempfile
        blob, calls = bytes(range(250)) * 3, []

        def fake(body):
            calls.append(body)
            a = body['start']
            b = min(a + 300, len(blob)) - 1
            return {'size': len(blob), 'start': a, 'end': b, 'base64': base64.b64encode(blob[a:b + 1]).decode()}
        publish.inbox = fake
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'v.mp4')
            publish.inbox_file('sloka-x', path)
            self.assertEqual(open(path, 'rb').read(), blob)
        self.assertEqual([c['start'] for c in calls], [0, 300, 600])


class DailyLimit(unittest.TestCase):
    """How To Hero: 1 new video a day, news every other day; other videos only in the channel's own time runs."""

    def setUp(self):
        self.posted, self.updates = [], []
        self._inbox, publish.inbox = publish.inbox, self.fake
        publish.APP = publish.DEFAULT_APP

    def tearDown(self):
        publish.inbox = self._inbox

    def fake(self, body):
        if body['action'] == 'list':
            return {'items': self.posted}
        if body['action'] == 'get':
            return {'item': {'id': body['id'], 'version': 1}}
        if body['action'] == 'update':
            self.updates.append(body)
        return {}

    def at(self, s):
        return publish.dt.datetime.fromisoformat(s)

    def card(self, id, created='2026-11-28T00:00:00+00:00', posted=None, slot='2026-11-27T08:00:00+05:30'):
        c = {'id': id, 'createdAt': created, 'slot': slot, 'driveId': 'x', 'data': {}}
        if id.startswith('news-'):
            c['source'] = 'news'
        if posted:
            c['data']['postedAt'] = posted
        return c

    def limit(self, due, now):
        return [i['id'] for i in publish.daily_limit(due, due, self.at(now))]

    def test_post_next_takes_the_next_daily_time_after_news(self):
        old, marked = self.card('video-old', slot='2026-11-27T08:00:00+05:30'), self.card('video-new', slot='2099-01-01T08:00:00+05:30')
        marked['data']['postNext'] = '2026-11-28T03:00:00Z'
        news = self.card('news-a', created='2099-01-01T00:00:00+00:00')
        self.posted = [old, marked, news]
        self._limit, publish.daily_limit = publish.daily_limit, lambda due, items, now: due
        self.addCleanup(setattr, publish, 'daily_limit', self._limit)
        self.assertEqual([i['id'] for i in publish.due_items()], ['news-a', 'video-new', 'video-old'])
        del marked['data']['postNext']
        self.assertEqual([i['id'] for i in publish.due_items()], ['news-a', 'video-old'])  # unmarked, it waits for its slot

    def test_post_next_uses_up_the_daily_time(self):
        marked = self.card('video-new', slot='2099-01-01T08:00:00+05:30')
        marked['data']['postNext'] = '2026-11-28T03:00:00Z'
        self.assertEqual(self.limit([marked, self.card('video-old')], '2026-11-29T22:05:00+05:30'), ['video-new'])

    def test_one_news_a_day_freshest_first_and_old_news_expires(self):
        due = [self.card('news-new', '2026-11-28T06:00:00+00:00'), self.card('news-old', '2026-11-24T00:00:00+00:00')]
        self.assertEqual(self.limit(due, '2026-11-28T10:05:00+05:30'), ['news-new'])
        self.assertEqual(self.updates[0]['id'], 'news-old')
        self.assertEqual(self.updates[0]['set']['status'], 'ready')
        self.posted = [self.card('news-a', posted='2026-11-28T04:40:00+00:00')]  # 10:10 IST today
        self.assertEqual(self.limit([self.card('news-new', '2026-11-28T06:00:00+00:00')], '2026-11-28T11:05:00+05:30'), [])

    def test_one_a_day_at_the_channel_time(self):
        due = [self.card('video-a')]
        self.assertEqual(self.limit(due, '2026-11-29T14:20:00+05:30'), [])  # 19:30 not yet
        self.assertEqual(self.limit(due, '2026-11-29T22:05:00+05:30'), ['video-a'])  # a late run still catches up
        self.posted = [self.card('video-1', posted='2026-11-29T14:00:00+00:00')]  # 19:30 IST
        self.assertEqual(self.limit(due, '2026-11-29T22:05:00+05:30'), [])

    def test_news_every_other_day(self):
        news = self.card('news-new', '2026-11-29T06:00:00+00:00')
        self.posted = [self.card('news-old', posted='2026-11-28T14:00:00+00:00')]  # news went out yesterday
        self.assertEqual(self.limit([news, self.card('video-a')], '2026-11-29T19:35:00+05:30'), ['video-a'])
        self.posted = [self.card('news-old', posted='2026-11-27T14:00:00+00:00')]  # two days ago
        self.assertEqual(self.limit([news, self.card('video-a')], '2026-11-29T19:35:00+05:30')[0], 'news-new')

    def test_one_space_story_a_day(self):
        self._times, publish.daily_times = publish.daily_times, lambda app: ['08:00', '13:00', '19:30']
        self.addCleanup(setattr, publish, 'daily_times', self._times)
        space = self.card('video-mars')
        space['title'] = 'Why Mars has blue sunsets'
        self.posted = [self.card('news-dart', posted='2026-11-28T02:40:00+00:00')]  # 08:10 IST, a space story by its topics
        self.posted[0]['data']['topics'] = ['space']
        self.assertEqual(self.limit([space, self.card('video-bridge')], '2026-11-28T14:20:00+05:30'), ['video-bridge'])
        self.posted = []
        self.assertEqual(self.limit([space], '2026-11-28T14:20:00+05:30'), ['video-mars'])

    def test_topics_win_over_title_words(self):
        c = self.card('video-tides')
        c['title'] = 'How the Moon moves the sea'
        c['data']['topics'] = ['earth']
        self.assertFalse(publish.is_space(c))
        del c['data']['topics']
        self.assertTrue(publish.is_space(c))

    def test_manual_and_unslotted_posts_do_not_use_up_the_day(self):
        publish.APP = 'Chinni Slokalu'
        hand = self.card('sloka-a', posted='2026-11-28T10:21:00+00:00', slot='')
        run = self.card('sloka-b', posted='2026-11-28T10:55:00+00:00', slot='2026-11-30T18:30:00+05:30')
        run['data']['manualPost'] = True
        due = [self.card('sloka-c', slot='2026-11-28T18:30:00+05:30')]
        for c in (hand, run, due[0]):
            c['data']['app'] = 'Chinni Slokalu'
        self.posted = [hand, run]
        try:
            self.assertEqual(self.limit(due, '2026-11-28T18:35:00+05:30'), ['sloka-c'])
        finally:
            publish.APP = publish.DEFAULT_APP

    def test_expired_news_approved_again_is_not_expired_twice(self):
        old = self.card('news-old', '2026-11-24T00:00:00+00:00')
        old['data']['newsExpired'] = True
        self.assertEqual(self.limit([old], '2026-11-28T10:05:00+05:30'), ['news-old'])
        self.assertEqual(self.updates, [])

    def test_three_a_day_then_only_unfinished_posts(self):
        self.posted = [self.card(f'video-{n}', posted=f'2026-11-28T0{n}:00:00+00:00') for n in (1, 2, 3)]
        half = self.card('video-half', posted='2026-11-28T08:00:00+00:00')
        due = [self.card('news-x', '2026-11-28T10:00:00+00:00'), half, self.card('video-b')]
        self.assertEqual(self.limit(due, '2026-11-28T19:35:00+05:30'), ['video-half'])

    def test_no_late_alert_while_the_channel_is_posting(self):
        sent = []
        self._alert, publish.alert = publish.alert, lambda *a: sent.append(a)
        try:
            publish.LAST_POST[publish.APP] = publish.dt.datetime.now(publish.dt.timezone.utc)
            publish.late_alert([self.card('video-old', slot='2026-11-20T08:00:00+05:30')])
            self.assertEqual(sent, [])
            # yesterday's post finished a few minutes before today's run started: a queue, not a fault
            publish.LAST_POST[publish.APP] = publish.dt.datetime.now(publish.dt.timezone.utc) - publish.dt.timedelta(hours=24, minutes=10)
            publish.late_alert([self.card('video-old', slot='2026-11-20T08:00:00+05:30')])
            self.assertEqual(sent, [])
            publish.LAST_POST[publish.APP] = publish.dt.datetime.now(publish.dt.timezone.utc) - publish.dt.timedelta(days=2)
            publish.late_alert([self.card('video-old', slot='2026-11-20T08:00:00+05:30')])
            self.assertEqual(len(sent), 1)
        finally:
            publish.alert = self._alert


class InboxTimesTest(unittest.TestCase):
    def setUp(self):
        self._inbox, self._cache = publish.inbox, dict(publish._INBOX_TIMES)
        publish._INBOX_TIMES.clear()
        self.addCleanup(lambda: (setattr(publish, 'inbox', self._inbox), publish._INBOX_TIMES.update(self._cache)))

    def test_inbox_post_times_win_over_channels_json(self):
        publish.inbox = lambda body: {'channels': {'How To Hero': {'postTimes': ['19:30', '08:00']}}}
        self.assertEqual(publish.daily_times('How To Hero'), ['08:00', '19:30'])

    def test_no_post_times_falls_back_to_channels_json(self):
        publish.inbox = lambda body: {'channels': {'How To Hero': {}}}
        self.assertEqual(publish.daily_times('How To Hero'), sorted(publish.CHANNELS['How To Hero'].get('times') or [publish.DAILY_SLOT]))

    def test_unreadable_cell_stops_the_run(self):
        publish.inbox = lambda body: {'channels': {'How To Hero': {'postTimesError': 'bad'}}}
        with self.assertRaises(RuntimeError):
            publish.daily_times('How To Hero')


class Settings(unittest.TestCase):
    """The owner's values from the Inbox set the publisher's constants; any problem keeps the defaults."""
    NAMES = ('NEWS_EVERY_DAYS', 'NEWS_PER_DAY', 'WAIT_SECONDS', 'MAX_RUNS', 'LATE_HOURS', 'DRY')

    def setUp(self):
        import copy
        self.saved = {n: getattr(publish, n) for n in self.NAMES} | {'inbox': publish.inbox}
        self.config = copy.deepcopy((publish.CHANNELS, publish.SERIES, publish.IG_SERIES))
        publish.DRY = False

    def tearDown(self):
        for n, v in self.saved.items():
            setattr(publish, n, v)
        for live, kept in zip((publish.CHANNELS, publish.SERIES, publish.IG_SERIES), self.config):
            live.clear(); live.update(kept)
        publish.SETTINGS.clear(); publish.pipelines.OWN.clear()

    def test_owner_values_set_constants_and_minutes_become_seconds(self):
        sent = []
        def fake(body):
            if body['action'] == 'channelConfig':
                return {'channels': {'Anaadi': {'postTo': {'youtube': 'anaadi'}}}}
            sent.append(body)
            return {'values': {'How To Hero · News': {'newsEveryDays': 3}, 'Studio publisher': {'waitMinutes': 10, 'nope': 5}}.get(body['app'], {})}
        publish.inbox = fake
        got = publish.apply_settings()
        self.assertEqual({b['action'] for b in sent}, {'declareSettings'})
        self.assertIn('Anaadi · Lokas', [b['app'] for b in sent])
        self.assertIn(switches.APP, [b['app'] for b in sent])  # the switches grid is declared too
        self.assertEqual((publish.NEWS_EVERY_DAYS, publish.NEWS_PER_DAY, publish.WAIT_SECONDS, publish.MAX_RUNS), (3, 1, 600, 3))
        self.assertNotIn('nope', got['Studio publisher'])
        self.assertEqual(got['Studio publisher']['statsTime'], ['06:53'])

    def test_pipeline_values_change_the_live_config(self):
        vals = {'How To Hero': {'postTimes': ['09:00', '20:00']},
                'How To Hero · Carousels': {'days': 'Mon, fri', 'time': ['10:00'], 'until': ''},
                'Anaadi · Lokas': {'youtubeTime': ['13:15'], 'youtubeEveryDays': 2, 'threadsTimes': ['15:00', '21:00'], 'order': 'loose'},
                'Anaadi · Instagram': {'times': ['12:00']}}
        publish.inbox = lambda b: {'values': vals.get(b['app'], {})}
        publish.apply_settings()
        self.assertEqual(publish.daily_times('How To Hero'), ['09:00', '20:00'])
        self.assertEqual(publish.CHANNELS['How To Hero']['carousel'], dict(publish.CHANNELS['How To Hero']['carousel'], days=['Mon', 'Fri'], time='10:00', until=''))
        lokas = publish.SERIES['anaadi']['groups']['lokas']
        self.assertEqual((lokas['timeIST'], lokas['everyDays']), ('13:15', 2))
        self.assertEqual(publish.IG_SERIES['anaadi']['timesIST'], ['12:00'])
        plan = publish.pipelines.patch_plan(publish.lanes.load())
        s = plan['series']['Anaadi: Lokas']
        self.assertEqual(s['order'], 'loose')
        self.assertEqual([plan['slots'][n] for n in s['platforms']['threads']['slots']], ['15:00', '21:00'])
        self.assertEqual(s['platforms']['facebook']['slots'], ['afternoon'])  # untouched
        self.assertIn('15:00', publish.pipelines.wake_times(publish.pipeline_ctx(), plan))

    def test_nothing_set_leaves_the_files_as_they_were(self):
        before = publish.pipelines.patch_plan(publish.lanes.load())
        publish.inbox = lambda b: {'values': {}}
        publish.apply_settings()
        self.assertEqual(publish.pipelines.OWN, {('Anaadi · Mahagatha', 'plan'): {}, ('Anaadi · Lokas', 'plan'): {}, ('Anaadi · Divya Sampada', 'plan'): {},
                                                    ('Anaadi · Garuda Purana', 'plan'): {}, ('Anaadi · Pooja Vidhanam', 'plan'): {},
                                                    ('Anaadi · Bhakti', 'plan'): {}})
        self.assertEqual(publish.pipelines.patch_plan(publish.lanes.load()), before)
        self.assertEqual(before, publish.lanes.load())

    def test_a_refused_declare_still_obeys_the_owners_values(self):
        def fake(body):
            if body['action'] == 'declareSettings':
                raise RuntimeError("declareSettings: {'code': 'forbidden'}")
            if body['action'] == 'settings':
                return {'apps': {switches.APP: {'values': {'chinnislokalu.all.posting': False}}}}
            return {'channels': {'Chinni Slokalu': {'postTo': {'youtube': 'chitti'}}}}
        publish.inbox = fake
        publish.apply_settings()
        self.addCleanup(switches.use, {})
        self.assertFalse(switches.on('Chinni Slokalu', 'youtube', 'posting'))

    def test_an_inbox_without_settings_keeps_the_defaults(self):
        def fake(body):
            raise RuntimeError("declareSettings: {'code': 'unknown_action'}")
        publish.inbox = fake
        publish.apply_settings()
        self.assertEqual((publish.NEWS_EVERY_DAYS, publish.WAIT_SECONDS, publish.LATE_HOURS), (2, 900, 24))

    def test_list_all_pages_until_next_is_none(self):
        calls = []
        def fake_call(url, token, body):
            calls.append(body.get('offset'))
            pages = {0: ([{'id': 'a'}, {'id': 'b'}], 2), 2: ([{'id': 'b'}, {'id': 'c'}], None)}  # b moved between pages
            items, nxt = pages[body['offset']]
            return {'ok': True, 'items': items, 'total': 3, 'next': nxt}
        saved, publish.call = publish.call, fake_call
        os.environ.setdefault('INBOX_URL', 'x'); os.environ.setdefault('INBOX_TOKEN', 'x')
        try:
            out = publish.inbox({'action': 'list', 'status': 'posted', 'limit': 1000})
        finally:
            publish.call = saved
        self.assertEqual([i['id'] for i in out['items']], ['a', 'b', 'c'])
        self.assertEqual(calls, [0, 2])

class SettingsAreTheSource(unittest.TestCase):
    """Every publishing time comes from one setting in Inbox Settings, Publishing rules; files only give defaults."""

    def setUp(self):
        import copy
        self.saved = publish.inbox, publish.DRY
        self.config = copy.deepcopy((publish.CHANNELS, publish.SERIES, publish.IG_SERIES))
        publish.DRY = False
        publish._SERIES_POST_TO.clear()

    def tearDown(self):
        publish.inbox, publish.DRY = self.saved
        for live, kept in zip((publish.CHANNELS, publish.SERIES, publish.IG_SERIES), self.config):
            live.clear(); live.update(kept)
        publish.SETTINGS.clear(); publish.pipelines.OWN.clear(); publish._SERIES_POST_TO.clear()

    def test_every_wake_up_is_a_setting(self):
        """Give every times setting that wakes the publisher its own odd time: the Inbox's publish times must then
        be exactly those, so a time left in a file or in the code shows up here."""
        cards = publish.pipelines.declare(publish.pipeline_ctx())
        vals, given, n = {}, set(), 0
        for app, items in cards.items():
            for x in items:
                if x.get('wakes'):
                    n += 1
                    t = f'03:{n:02d}'
                    vals.setdefault(app, {})[x['key']] = [t]
                    given.add(t)
        self.assertGreater(n, 10)
        publish.inbox = lambda b: {'values': vals.get(b.get('app'), {})}
        publish.apply_settings()
        plan = publish.pipelines.patch_plan(publish.lanes.load())
        self.assertEqual(set(publish.pipelines.wake_times(publish.pipeline_ctx(), plan)), given)
        import stats
        self.assertEqual(set(stats.times()), given)  # what the Inbox is sent

    def test_youtube_time_and_pace_are_the_series_card(self):
        plan = publish.lanes.load()
        for name, s in plan['series'].items():
            self.assertFalse({'slots', 'catchUpSlots'} & set(s), f'{name}: its times are its card\'s Post times')
            if isinstance(s['platforms'], dict):
                for p in ('youtube', 'instagram'):
                    self.assertEqual(set(s['platforms'][p]), {'account'}, f'{name} {p}: times live in the Inbox cards')

    def test_code_defaults_match_settings_json(self):
        with open(publish.SETTINGS_FILE) as f:
            decl = json.load(f)
        decl.update(publish.pipelines.declare(publish.pipeline_ctx()))
        for (app, key), (const, mul) in publish.SETTINGS_MAP.items():
            default = next(x['default'] for x in decl[app] if x['key'] == key)
            self.assertEqual(getattr(publish, const), default * mul, f'{const} differs from {app} {key}')

    def test_posts_to_decides_a_series_platforms_and_accounts(self):
        publish.inbox = lambda b: {'channels': {'Anaadi': {'postTo': {'youtube': 'other', 'facebook': ''}}, 'The Last Signal': {}}}
        self.assertEqual(publish.series_account('anaadi', 'youtube', 'anaadi'), 'other')
        self.assertEqual(publish.series_account('anaadi', 'facebook', 'anaadi'), 'anaadi')  # empty keeps the series account
        self.assertIsNone(publish.series_account('anaadi', 'instagram', 'anaadi'))
        self.assertEqual(publish.series_account('thelastsignal', 'youtube', 'thelastsignal'), 'thelastsignal')  # none set


class Carousel(unittest.TestCase):
    """The Instagram carousel pilot: which video's carousel goes, and when."""
    import datetime as dt
    WED = dt.datetime(2026, 12, 2, 8, 0, tzinfo=dt.timezone.utc)  # Wed 13:30 IST

    def vid(self, id_, posted_at, **data):
        return {'id': id_, 'data': dict({'carousel': ['a', 'b', 'c'], 'posted': {'instagram': 'u'}, 'postedAt': posted_at}, **data)}

    def test_window_is_the_days_after_the_time_and_before_until(self):
        dt = self.dt
        cfg = {'days': ['Wed', 'Sat'], 'time': '13:00', 'until': '2026-12-27'}
        self.assertTrue(publish.carousel_window(cfg, self.WED))
        self.assertFalse(publish.carousel_window(cfg, self.WED - dt.timedelta(hours=1)))  # 12:30 IST
        self.assertFalse(publish.carousel_window(cfg, self.WED + dt.timedelta(days=1)))  # Thursday
        self.assertFalse(publish.carousel_window(cfg, self.WED + dt.timedelta(days=28)))  # after until

    def test_pick_newest_posted_one_a_day_and_a_started_one_first(self):
        old, new = self.vid('old', '2026-11-30T14:00:00Z'), self.vid('new', '2026-12-01T14:00:00Z')
        no_slides = self.vid('bare', '2026-12-01T15:00:00Z', carousel=[])
        not_on_ig = self.vid('yt', '2026-12-01T16:00:00Z', posted={'youtube': 'u'})
        self.assertEqual(publish.carousel_pick([old, new, no_slides, not_on_ig], self.WED)['id'], 'new')
        done = self.vid('new', '2026-12-01T14:00:00Z', carouselStartedAt='2026-12-02T07:40:00Z', carouselPostedAt='2026-12-02T07:45:00Z')
        self.assertIsNone(publish.carousel_pick([old, done], self.WED))  # one a day
        going = self.vid('old', '2026-11-30T14:00:00Z', carouselStartedAt='2026-11-28T07:40:00Z')
        self.assertEqual(publish.carousel_pick([going, new], self.WED + self.dt.timedelta(days=1))['id'], 'old')  # finishes on any day
        self.assertIsNone(publish.carousel_pick([dict(old, data=dict(old['data'], app='Chinni Slokalu'))], self.WED))


class PlannedCarousel(unittest.TestCase):
    """An approved one-off carousel (any channel) posts once its carouselAt has come, on its own account."""
    import datetime as dt
    AT = '2026-12-10T12:30:00+05:30'

    def plan(self, id_, at=AT, **data):
        return {'id': id_, 'version': 1, 'data': dict({'carousel': ['a', 'b'], 'carouselAt': at, 'igAccount': 'anaadi',
                                                       'ig': 'caption'}, **data)}

    def test_pick_only_due_and_not_posted_and_a_started_one_first(self):
        due = self.dt.datetime(2026, 12, 10, 7, 0, tzinfo=self.dt.timezone.utc)
        a, b = self.plan('a'), self.plan('b', '2026-12-11T12:30:00+05:30')
        self.assertIsNone(publish.planned_carousel_pick([a, b], due - self.dt.timedelta(minutes=1)))
        self.assertEqual(publish.planned_carousel_pick([b, a], due)['id'], 'a')
        self.assertIsNone(publish.planned_carousel_pick([self.plan('a', carouselPostedAt='x'), b], due))
        self.assertIsNone(publish.planned_carousel_pick([self.plan('a', carousel=['a']), b], due))  # needs 2 slides
        self.assertIsNone(publish.planned_carousel_pick([{'id': 'v', 'data': {'carousel': ['a', 'b']}}], due))  # no time
        self.assertIsNone(publish.planned_carousel_pick([self.plan('a', igAccount=''), self.plan('c', carousel=3)], due))
        self.assertEqual(publish.planned_carousel_pick([a, self.plan('b', carouselStartedAt='x')], due)['id'], 'b')

    def test_run_posts_it_on_its_account_before_the_pilot(self):
        item, posts, updates = self.plan('p'), [], []
        saved = {k: getattr(publish, k) for k in ('inbox', 'inbox_file', 'job_exists', 'public_link', 'DRY', 'social')}
        def fake(body):
            if body['action'] == 'list':
                return {'items': [item] if body.get('type') == 'file' else []}
            if body['action'] == 'get':
                return {'item': dict(item, data=updates[-1] if updates else item['data'])}
            if body['action'] == 'update':
                updates.append(body['set']['data'])
            return {}
        def social(body):
            posts.append(body)
            return {'job': {'id': 'j', 'status': 'done', 'result': {'url': 'https://ig/p'}}}
        try:
            publish.DRY, publish.inbox, publish.social = False, fake, social
            publish.inbox_file = lambda i, path, d=None: open(path, 'wb').close()
            publish.job_exists, publish.public_link = (lambda k: False), (lambda *a: 'https://x/' + a[1])
            self.assertEqual(publish.run_carousel(self.dt.datetime(2026, 12, 10, 7, 5, tzinfo=self.dt.timezone.utc)), 0)
        finally:
            for k, v in saved.items():
                setattr(publish, k, v)
        self.assertEqual(posts[0]['account'], 'anaadi')
        self.assertEqual(posts[0]['images'], ['https://x/p-carousel-1.jpg', 'https://x/p-carousel-2.jpg'])
        self.assertEqual(updates[-1]['carouselUrl'], 'https://ig/p')


class CarouselMissingSlide(unittest.TestCase):
    """A slide gone from Drive gives the carousel up once instead of failing every run."""
    import datetime as dt
    WED = dt.datetime(2026, 12, 2, 8, 0, tzinfo=dt.timezone.utc)

    def setUp(self):
        self.item = {'id': 'v', 'version': 3, 'data': {'carousel': ['a1aaaaaaaaaa', 'b1bbbbbbbbbb'], 'posted': {'instagram': 'u'},
                                                     'postedAt': '2026-12-01T14:00:00Z'}}
        self.updates = []
        self.saved = {k: getattr(publish, k) for k in ('inbox', 'inbox_file', 'job_exists', 'public_link', 'DRY', 'CHANNELS')}
        self._sleep, publish.time.sleep = publish.time.sleep, lambda s: None
        self.saved_social = publish.social
        publish.DRY = False
        publish.CHANNELS = dict(publish.CHANNELS, **{publish.DEFAULT_APP: dict(
            publish.CHANNELS[publish.DEFAULT_APP], carousel={'days': ['Wed'], 'time': '13:00', 'until': '2026-12-27'})})
        publish.job_exists = lambda key: False
        self.alerts = []
        publish.public_link = lambda *a: 'https://x/' + a[1]

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(publish, k, v)
        publish.time.sleep = self._sleep

    def fake(self, body):
        if body['action'] == 'list':
            return {'items': [self.item]}
        if body['action'] == 'get':
            return {'item': self.item}
        if body['action'] == 'add':
            self.alerts.append(body)
        if body['action'] == 'update':
            self.updates.append(body['set']['data'])
            self.item = dict(self.item, data=body['set']['data'])
        return {}

    def test_missing_slide_marks_it_failed_and_it_is_not_picked_again(self):
        def gone(item_id, path, drive_id=None):
            if drive_id == 'b1bbbbbbbbbb':
                raise RuntimeError("download: {'code': 'not_found', 'message': 'No Drive file b1bbbbbbbbbb'}")
            open(path, 'wb').close()
        publish.inbox, publish.inbox_file = self.fake, gone
        self.assertEqual(publish.run_carousel(self.WED), 1)
        self.assertIn('slide 2', self.updates[-1]['carouselFailed'])
        self.assertEqual([a['type'] for a in self.alerts], ['todo'])
        self.assertNotIn('carouselStartedAt', self.updates[-1])  # it does not use up the day: the next video may go
        self.assertEqual(publish.run_carousel(self.WED + self.dt.timedelta(hours=1)), 0)  # the next run stays green
        self.assertIsNone(publish.carousel_pick([self.item], self.WED + self.dt.timedelta(days=3)))

    def test_a_slide_that_comes_back_on_the_second_try_posts(self):
        tries = []
        def flaky(item_id, path, drive_id=None):
            tries.append(drive_id)
            if tries.count(drive_id) == 1 and drive_id == 'b1bbbbbbbbbb':
                raise RuntimeError("download: {'code': 'not_found'}")
            open(path, 'wb').close()
        publish.inbox, publish.inbox_file = self.fake, flaky
        publish.social = lambda body: {'job': {'id': 'j', 'status': 'done', 'result': {'url': 'https://ig/p'}}}
        try:
            self.assertEqual(publish.run_carousel(self.WED), 0)
        finally:
            publish.social = self.saved_social
        self.assertEqual(self.updates[-1]['carouselUrl'], 'https://ig/p')
        self.assertNotIn('carouselFailed', self.updates[-1])

    def test_an_earlier_runs_job_is_followed_by_its_key_not_published_again_without_slides(self):
        publish.inbox = self.fake
        publish.job_exists = lambda key: True  # the job from an earlier run
        calls = []
        def social(body):
            calls.append(body)
            if body['action'] == 'publish':  # the publisher checks the body before the key: no slides, refused
                raise RuntimeError('publish: Send video: {"driveFileId": ...}')
            return {'job': {'id': 'j', 'status': 'done', 'result': {'url': 'https://ig/p'}}}
        publish.social = social
        try:
            self.assertEqual(publish.run_carousel(self.WED), 0)
        finally:
            publish.social = self.saved_social
        self.assertEqual([c['action'] for c in calls], ['get'])
        self.assertEqual(calls[0]['key'], 'v-carousel')
        self.assertEqual(self.updates[-1]['carouselUrl'], 'https://ig/p')

    def test_pilot_posts_on_the_default_account_not_the_last_channel_s(self):
        posts = []
        publish.inbox, publish.inbox_file = self.fake, lambda i, path, d=None: open(path, 'wb').close()
        publish.social = lambda body: posts.append(body) or {'job': {'id': 'j', 'status': 'done', 'result': {'url': 'u'}}}
        saved_accounts, saved_app = dict(publish.ACCOUNTS), publish.APP
        publish.ACCOUNTS.clear()
        publish.ACCOUNTS['instagram'], publish.APP = 'anaadi', 'anaadi'  # as left by the last run_channel
        try:
            self.assertEqual(publish.run_carousel(self.WED), 0)
        finally:
            publish.social, publish.APP = self.saved_social, saved_app
            publish.ACCOUNTS.clear()
            publish.ACCOUNTS.update(saved_accounts)
        self.assertNotIn('account', posts[0])
        self.assertEqual(publish.APP, saved_app)

    def test_pilot_uses_the_default_channel_s_named_account(self):
        posts, fake = [], self.fake
        def inbox(body):
            if body['action'] == 'channelConfig':
                return {'channels': {publish.DEFAULT_APP: {'postTo': {'instagram': 'hth2'}}}}
            return fake(body)
        publish.inbox, publish.inbox_file = inbox, lambda i, path, d=None: open(path, 'wb').close()
        publish.social = lambda body: posts.append(body) or {'job': {'id': 'j', 'status': 'done', 'result': {'url': 'u'}}}
        try:
            self.assertEqual(publish.run_carousel(self.WED), 0)
        finally:
            publish.social = self.saved_social
        self.assertEqual(posts[0]['account'], 'hth2')

    def test_other_download_errors_retry_next_run(self):
        def down(*a, **k):
            raise RuntimeError('download: timed out')
        publish.inbox, publish.inbox_file = self.fake, down
        with self.assertRaises(RuntimeError):
            publish.run_carousel(self.WED)
        self.assertEqual(self.updates, [])


class CardRules(unittest.TestCase):
    """The Inbox refuses a serialized channel's card with an unknown group; hand-posted cards are left alone."""

    def test_rules_name_every_series_group_and_the_two_ways_out(self):
        rules = {r['where']['channel']: r for r in publish.card_rules()}
        self.assertEqual(set(rules), set(publish.SERIES))
        self.assertEqual(rules['anaadi']['oneOf'], publish.series_groups('anaadi'))
        self.assertEqual(rules['anaadi']['unless'], ['youtubeAt', 'handPost'])

    def test_a_hand_posted_card_is_never_the_publisher_s(self):
        self.assertFalse(publish.mine({'id': 'r', 'data': {'app': publish.DEFAULT_APP, 'handPost': True}}))
        self.assertTrue(publish.mine({'id': 'v', 'data': {'app': publish.DEFAULT_APP}}))
        reel = {'id': 'r', 'driveId': 'f', 'status': 'approved',
                'data': {'channel': 'anaadi', 'group': 'saga', 'episode': 9, 'youtubeAt': '2026-12-09T18:00:00+05:30', 'handPost': True}}
        self.assertIsNone(publish.series_name(reel))
        self.assertEqual(publish.planned_youtube_pick([reel]), [])
        self.assertEqual(publish.series_name(dict(reel, data=dict(reel['data'], handPost='false'))), 'anaadi')


class Occasions(unittest.TestCase):
    """Chinni Slokalu: a sloka goes out on its festival when it is within the window, else on its deity's weekday."""
    import datetime as dt
    IST = publish.IST
    EVS = [(dt.date(2026, 12, 20), 'gita-jayanti', 'Gita Jayanti'), (dt.date(2026, 12, 22), 'hanuman-vratam', 'Hanuman Vratam'),
           (dt.date(2027, 10, 9), 'vijayadashami', 'Vijayadashami')]

    def setUp(self):
        self.listed, self.updates = [], []
        self._inbox, publish.inbox = publish.inbox, self.fake
        self._events, publish.occasions._EVENTS = publish.occasions._EVENTS, self.EVS
        self._dry, self._now, self._app = publish.DRY, publish.POST_NOW, publish.APP
        publish.DRY = publish.POST_NOW = False
        publish.APP = 'Chinni Slokalu'
        publish.pipelines.OWN.pop(('Chinni Slokalu', 'postTimes'), None)
        publish._INBOX_TIMES['Chinni Slokalu'] = ['18:30']

    def tearDown(self):
        publish.inbox, publish.occasions._EVENTS = self._inbox, self._events
        publish.DRY, publish.POST_NOW, publish.APP = self._dry, self._now, self._app
        publish._INBOX_TIMES.pop('Chinni Slokalu', None)

    def fake(self, body):
        if body['action'] == 'list':
            return {'items': self.listed if body['status'] == 'approved' else []}
        if body['action'] == 'get':
            return {'item': {'id': body['id'], 'version': 1}}
        if body['action'] == 'update':
            self.updates.append((body['id'], body['set']['slot'][:16]))
        return {}

    def card(self, id, slot=None, keys=(), days=(), created='2026-12-01T00:00:00Z'):
        data = {'app': 'Chinni Slokalu'}
        if keys or days:
            data['occasion'] = {'keys': list(keys), 'weekdays': list(days)}
        c = {'id': id, 'createdAt': created, 'driveId': 'x', 'data': data}
        if slot:
            c['slot'] = slot
        return c

    def run_at(self, items, now):
        self.listed = items
        publish.slot_unslotted(items, self.dt.datetime.fromisoformat(now))
        return dict(self.updates)

    def test_pick_festival_day_then_weekday_then_queue(self):
        o = publish.occasions
        free = [self.dt.datetime(2026, 12, d, 18, 30, tzinfo=self.IST) for d in range(14, 31)]
        hanuman = self.card('h', keys=['hanuman-vratam'], days=['tue', 'sat'])
        self.assertEqual(o.pick(hanuman, free, self.dt.date(2026, 12, 16), 7, evs=self.EVS).day, 22)  # the vratam itself
        self.assertEqual(o.pick(hanuman, free, self.dt.date(2026, 12, 13), 7, evs=self.EVS).day, 15)  # too far: first Tuesday
        self.assertEqual(o.pick(hanuman, free[:3] + free[4:], self.dt.date(2026, 12, 13), 7, weekdays=False, evs=self.EVS), None)
        self.assertEqual(o.pick(hanuman, [f for f in free if f.day != 22], self.dt.date(2026, 12, 16), 7, evs=self.EVS).day, 21)
        shami = self.card('s', keys=['vijayadashami'])
        self.assertIsNone(o.pick(shami, free, self.dt.date(2026, 12, 13), 7, evs=self.EVS))  # never held ten months
        self.assertIsNone(o.pick(self.card('plain'), free, self.dt.date(2026, 12, 13), 7, evs=self.EVS))
        self.assertIsNone(o.pick(hanuman, free, self.dt.date(2026, 12, 16), 0, weekdays=False, evs=self.EVS))  # window 0 is off

    def test_new_card_takes_its_festival_and_plain_card_the_queue(self):
        got = self.run_at([self.card('q', slot='2026-12-17T18:30:00+05:30'), self.card('plain'),
                           self.card('gita', keys=['gita-jayanti'])], '2026-12-16T20:00:00+05:30')
        self.assertEqual(got, {'gita': '2026-12-20T18:30', 'plain': '2026-12-18T18:30'})

    def test_waiting_card_moves_up_to_its_festival_by_swapping(self):
        items = [self.card(f'q{d}', slot=f'2026-12-{d}T18:30:00+05:30') for d in range(17, 26)]
        items[-1] = self.card('han', slot='2026-12-25T18:30:00+05:30', keys=['hanuman-vratam'])
        got = self.run_at(items, '2026-12-16T20:00:00+05:30')
        self.assertEqual(got, {'q22': '2026-12-25T18:30', 'han': '2026-12-22T18:30'})
        self.updates = []
        self.assertEqual(self.run_at(items, '2026-12-16T21:00:00+05:30'), {})  # settled: nothing moves again

    def test_two_festivals_on_one_day_do_not_swap_back_and_forth(self):
        evs = self.EVS + [(self.dt.date(2026, 12, 20), 'ekadashi', 'Ekadashi')]
        publish.occasions._EVENTS = sorted(evs)
        items = [self.card(f'q{d}', slot=f'2026-12-{d}T18:30:00+05:30') for d in range(17, 26)]
        items[3] = self.card('eka', slot='2026-12-20T18:30:00+05:30', keys=['ekadashi'])
        items[-1] = self.card('gita', slot='2026-12-25T18:30:00+05:30', keys=['gita-jayanti'])
        for _ in range(3):
            self.updates = []
            self.assertEqual(self.run_at(items, '2026-12-16T20:00:00+05:30'), {})

    def test_bad_occasion_data_falls_back_to_the_queue(self):
        got = self.run_at([self.card('q', slot='2026-12-17T18:30:00+05:30'),
                           dict(self.card('bad'), data={'app': 'Chinni Slokalu', 'occasion': {'keys': 5, 'weekdays': None}})],
                          '2026-12-16T20:00:00+05:30')
        self.assertEqual(got, {'bad': '2026-12-18T18:30'})

    def owner(self, id, slot=None):
        c = self.card(id, slot=slot)
        c['data']['origin'] = 'owner'
        return c

    def test_owner_card_takes_the_first_scout_time_and_festivals_stay(self):
        items = [self.card(f'q{d}', slot=f'2026-12-{d}T18:30:00+05:30') for d in range(17, 21)]
        items[0] = self.card('han', slot='2026-12-17T18:30:00+05:30', keys=['hanuman-vratam'], days=['tue', 'sat'])
        items.append(self.owner('mine'))
        got = self.run_at(items, '2026-12-16T20:00:00+05:30')
        self.assertEqual(got, {'mine': '2026-12-18T18:30', 'q18': '2026-12-21T18:30'})

    def test_owner_card_does_not_jump_other_owner_cards(self):
        items = [self.owner('o1', slot='2026-12-17T18:30:00+05:30'), self.card('q18', slot='2026-12-18T18:30:00+05:30'),
                 self.owner('o2')]
        self.assertEqual(self.run_at(items, '2026-12-16T20:00:00+05:30'), {'o2': '2026-12-18T18:30', 'q18': '2026-12-19T18:30'})

    def test_owner_card_with_nothing_to_jump_takes_the_next_free_time(self):
        self.assertEqual(self.run_at([self.owner('mine')], '2026-12-16T20:00:00+05:30'), {'mine': '2026-12-17T18:30'})



class RunOrder(unittest.TestCase):
    def test_due_channel_posts_go_before_the_serial_uploads_and_leave_no_channel_behind(self):
        names = ['apply_settings', 'declare_card_rules', 'sync_links', 'hold_for_slot', 'run_channel', 'run_series', 'series_groups',
                 'run_ig_series', 'run_planned_youtube', 'run_planned_instagram', 'run_carousel', 'run_engine']
        order = []

        def channel(app):
            publish.APP = app
            publish.ACCOUNTS['youtube'] = 'other'
            order.append('channel')
            return 0

        def series(*a):
            self.assertEqual((publish.APP, publish.ACCOUNTS), (publish.DEFAULT_APP, {}))
            order.append('series')
            return 0

        with mock.patch.multiple(publish, **{n: mock.DEFAULT for n in names}) as m, mock.patch.multiple(
                publish, ITEM_ID='', LINKS_ONLY=False, SERIES={'A': {}}, IG_SERIES={}, CHANNELS={'Chinni': {}}):
            for n in names:
                m[n].return_value = 0
            m['series_groups'].return_value = ['']
            m['run_channel'].side_effect = channel
            m['run_series'].side_effect = series
            self.assertEqual(publish.run(), 0)
        self.assertEqual(order, ['channel', 'series'])


class HoldForSlotTest(unittest.TestCase):
    """The Inbox starts a run 15 minutes before a post time; the run waits, then plans as if it were the time."""
    def utc(self, hm):
        import datetime as dt
        h, m = map(int, hm.split(':'))
        return dt.datetime(2026, 12, 19, h, m, tzinfo=dt.timezone.utc)

    def test_next_slot_is_the_first_time_within_the_horizon(self):
        at = publish.next_slot(self.utc('14:45'), ['19:30', '13:00'], 20 * 60)  # 14:45 UTC = 20:15 IST
        self.assertIsNone(at)
        at = publish.next_slot(self.utc('13:45'), ['19:30'], 20 * 60)  # 19:15 IST, post time 19:30 IST
        self.assertEqual(at, self.utc('14:00'))
        self.assertIsNone(publish.next_slot(self.utc('14:00'), ['19:30'], 20 * 60), 'a run at the time itself does not wait')
        self.assertIsNone(publish.next_slot(self.utc('14:05'), ['19:30'], 20 * 60), 'a late run does not wait')
        # across midnight IST
        self.assertEqual(publish.next_slot(self.utc('18:25'), ['00:00'], 20 * 60), self.utc('18:30'))
        # two times close together: one run plans for the later one
        self.assertEqual(publish.next_slot(self.utc('13:45'), ['19:20', '19:30'], 20 * 60), self.utc('14:00'))

    def test_hold_waits_until_the_send_lead_then_plans_for_the_time(self):
        import datetime as dt
        slept, real = [], dt.datetime.now(dt.timezone.utc)
        start = real
        saved, publish.SEND_LEAD = publish.SEND_LEAD, 5 * 60
        t = (start + dt.timedelta(minutes=15)).astimezone(publish.IST).strftime('%H:%M')
        try:
            at = publish.hold_for_slot([t], sleep=slept.append)
            self.assertIsNotNone(at)
            self.assertAlmostEqual(slept[0], 10 * 60 - start.second - start.microsecond / 1e6, delta=61)
            self.assertAlmostEqual((publish.utcnow() - dt.datetime.now(dt.timezone.utc)).total_seconds(), (at - dt.datetime.now(dt.timezone.utc)).total_seconds(), delta=1)
        finally:
            publish.SHIFT = dt.timedelta(0)
            publish.SEND_LEAD = saved

    def test_hold_never_raises(self):
        import datetime as dt
        self.assertIsNone(publish.hold_for_slot(['not a time']))
        self.assertEqual(publish.SHIFT, dt.timedelta(0))


class CalendarLineTest(unittest.TestCase):
    def test_festival_calendar_line_fits_the_inbox_limit(self):
        """The Inbox refuses an info value over 200 characters, and with it Chinni Slokalu's whole Settings card."""
        import datetime as dt
        import occasions
        for d in range(0, 420, 3):
            self.assertLessEqual(len(occasions.upcoming(dt.date(2026, 11, 25) + dt.timedelta(days=d))), 200)
