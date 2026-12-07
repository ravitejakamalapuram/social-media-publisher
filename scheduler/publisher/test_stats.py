"""Run with: python3 -B -m unittest publisher/test_stats.py"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from stats import aged
import stats


class Aged(unittest.TestCase):
    def test_views_are_kept_once_at_day_2_and_day_7(self):
        self.assertIsNone(aged({}, 1, {'views': 50}))
        self.assertEqual(aged({}, 2, {'views': 50}), {'d2': 50})
        self.assertIsNone(aged({'d2': 50}, 5, {'views': 80}))
        self.assertEqual(aged({'d2': 50}, 7, {'views': 90}), {'d2': 50, 'd7': 90})

    def test_watch_numbers_are_read_at_day_2_and_replaced_once_at_day_7(self):
        post = {'views': 50, 'skipRate': 61.5, 'avgWatchTime': 9200, 'shares': 4, 'saves': None}
        m = aged({}, 3, post)
        self.assertEqual(m['watch'], {'skipRate': 61.5, 'avgWatchTime': 9200, 'shares': 4, 'day': 2, 'views': 50})
        self.assertIsNone(aged(m, 4, dict(post, skipRate=70)))
        m7 = aged(m, 8, dict(post, skipRate=58))
        self.assertEqual(m7['watch']['skipRate'], 58)
        self.assertEqual(m7['watch']['day'], 7)
        self.assertIsNone(aged(m7, 20, dict(post, skipRate=40)))

    def test_a_less_complete_day_7_reading_keeps_the_day_2_one_whole(self):
        old = {'d2': 5, 'watch': {'skipRate': 61.5, 'shares': 4, 'day': 2, 'views': 5}}
        m = aged(old, 7, {'views': 9, 'shares': 6})
        self.assertEqual(m['watch'], old['watch'])  # shares 6 with views 9 would sit beside a day-2 skip rate
        self.assertEqual(m['d7'], 9)
        self.assertEqual(aged(old, 7, {'views': 9, 'shares': 6, 'skipRate': 50})['watch'], {'skipRate': 50, 'shares': 6, 'day': 7, 'views': 9})

    def test_youtube_engaged_views_are_kept_with_the_views_of_that_reading(self):
        m = aged({}, 7, {'views': 200, 'engagedViews': 64})
        self.assertEqual(m['watch'], {'engagedViews': 64, 'day': 7, 'views': 200})

    def test_a_platform_without_watch_numbers_stores_none(self):
        self.assertEqual(aged({}, 7, {'views': 10, 'skipRate': None}), {'d2': 10, 'd7': 10})


if __name__ == '__main__':
    unittest.main()


class Jobs(unittest.TestCase):
    def test_job_times_come_from_the_inbox_settings_else_the_defaults(self):
        self.assertEqual(stats.jobs({}), stats.JOBS)
        got = stats.jobs({'Studio publisher': {'statsTime': ['07:10'], 'learnDay': 'tue', 'learnTime': []}})
        self.assertEqual(got, [{'workflow': 'stats.yml', 'time': '07:10'}, {'workflow': 'learn.yml', 'time': '09:11', 'day': 'tue', 'repo': stats.LEARN_REPO}])


class Breakouts(unittest.TestCase):
    """Replays the Anaadi Lokas Part 1 case: 1.2 lakh YouTube views two days after posting, against Mahagatha Parts at
    0.4k to 2.2k (project notes, 1 Dec 2026)."""
    import datetime as _dt
    NOW = _dt.datetime(2026, 11, 30, 6, 0, tzinfo=_dt.timezone.utc)

    def video(self, i, app, d2=None, days_ago=10, views=0, platform='youtube'):
        url = f'https://y/{i}'
        at = (self.NOW - self._dt.timedelta(days=days_ago)).isoformat()
        data = {'app': app, 'posted': {platform: url}}
        if d2 is not None:
            data['metrics'] = {platform: {'d2': d2}}
        return {'id': i, 'title': i, 'data': data}, {url: {'at': at, 'views': views or d2 or 0}}

    def channel(self, rows):
        items, posts = [], {}
        for r in rows:
            item, post = self.video(*r[:2], **r[2])
            items.append(item)
            posts.update(post)
        return items, posts

    def mahagatha(self):
        return [(f'maha-{n}', 'Anaadi', {'d2': d2}) for n, d2 in enumerate([400, 650, 900, 1200, 1500, 2200], 1)]

    def test_lokas_part_1_is_flagged_against_its_channel(self):
        items, posts = self.channel(self.mahagatha() + [('lokas-1', 'Anaadi', {'days_ago': 2, 'views': 120000})])
        got = stats.breakouts(items, posts, self.NOW)
        self.assertEqual([(i['id'], p, v, u) for i, p, v, u in got], [('lokas-1', 'youtube', 120000, 1050)])

    def test_a_normal_video_is_not_flagged(self):
        items, posts = self.channel(self.mahagatha() + [('maha-7', 'Anaadi', {'days_ago': 2, 'views': 3000})])
        self.assertEqual(stats.breakouts(items, posts, self.NOW), [])

    def test_old_videos_and_other_channels_do_not_count(self):
        rows = self.mahagatha() + [('lokas-1', 'Anaadi', {'days_ago': 5, 'views': 120000}),  # too old to alert
                                   ('hth-1', 'How To Hero', {'days_ago': 1, 'views': 50000})]  # no How To Hero base
        items, posts = self.channel(rows)
        self.assertEqual(stats.breakouts(items, posts, self.NOW), [])

    def test_min_views_and_the_owner_settings(self):
        rows = [(f'c-{n}', 'Chinni Slokalu', {'d2': 20}) for n in range(6)] + [('c-new', 'Chinni Slokalu', {'days_ago': 1, 'views': 400})]
        items, posts = self.channel(rows)
        self.assertEqual(stats.breakouts(items, posts, self.NOW), [])  # 20x usual, but below 1,000 views
        cfg = stats.breakout_cfg({'Studio publisher': {'breakoutMinViews': 300, 'breakoutRatio': 10}})
        self.assertEqual([i['id'] for i, *_ in stats.breakouts(items, posts, self.NOW, cfg)], ['c-new'])
        self.assertEqual(stats.breakout_cfg({'Studio publisher': {'breakoutRatio': True}})['ratio'], 5)

    def test_the_alert_is_one_todo_per_video_and_platform(self):
        items, posts = self.channel(self.mahagatha() + [('lokas-1', 'Anaadi', {'days_ago': 2, 'views': 120000})])
        sent = []
        orig = stats.inbox
        stats.inbox = lambda body: sent.append(body) or {}
        try:
            stats.alert_breakouts(items, posts, self.NOW)
        finally:
            stats.inbox = orig
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]['id'], 'breakout-lokas-1-youtube')
        self.assertEqual(sent[0]['type'], 'todo')
        self.assertEqual(sent[0]['link'], 'https://y/lokas-1')
        self.assertEqual(sent[0]['data']['app'], 'Anaadi')
        self.assertIn('114x', sent[0]['title'])


class BreakoutIds(unittest.TestCase):
    def test_the_todo_id_is_a_valid_inbox_id_for_any_video_id_or_platform_key(self):
        import datetime as dt
        now = dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc)
        items, posts = [], {}
        for n in range(6):
            items.append({'id': f'b-{n}', 'data': {'app': 'X', 'posted': {'YouTube': f'u{n}'}, 'metrics': {'YouTube': {'d2': 10}}}})
            posts[f'u{n}'] = {'at': '2026-11-20T00:00:00Z', 'views': 10}
        items.append({'id': 'v-' + 'a' * 120, 'data': {'app': 'X', 'posted': {'YouTube': 'w'}}})
        posts['w'] = {'at': '2026-11-29T00:00:00Z', 'views': 5000}
        sent = []
        orig = stats.inbox
        stats.inbox = lambda body: sent.append(body) or {}
        try:
            stats.alert_breakouts(items, posts, now)
        finally:
            stats.inbox = orig
        import re
        self.assertEqual(len(sent), 1)
        self.assertRegex(sent[0]['id'], r'^[a-z0-9][a-z0-9-]{0,99}$')
        self.assertTrue(re.match(r'^breakout-v-a+', sent[0]['id']))


class Connections(unittest.TestCase):
    def run_check(self, rows, existing):
        calls = []

        def inbox(body):
            calls.append(body)
            if body['action'] == 'get':
                if body['id'] in existing:
                    return {'item': existing[body['id']]}
                raise RuntimeError("get: {'code': 'not_found'}")
            return {}
        old = stats.social, stats.inbox
        stats.social, stats.inbox = (lambda body: {'connections': rows}), inbox
        try:
            bad = stats.check_connections({'Chinni Slokalu': {'instagram': 'chitti'}, stats.APP: {'youtube': ''}})
        finally:
            stats.social, stats.inbox = old
        self.sent = [c for c in calls if c['action'] == 'setConnections']
        return bad, [c for c in calls if c['action'] not in ('get', 'setConnections')]

    def test_a_broken_account_gets_a_reconnect_todo_named_for_its_channel(self):
        bad, calls = self.run_check([{'platform': 'instagram', 'account': 'chitti', 'status': 'broken', 'error': 'password changed',
                                      'reconnectUrl': 'https://x/r'}], {})
        self.assertEqual(bad, 1)
        self.assertEqual(calls[0]['action'], 'add')
        self.assertEqual(calls[0]['id'], 'reconnect-instagram-chitti')
        self.assertEqual(calls[0]['link'], 'https://x/r')
        self.assertTrue(calls[0]['title'].startswith('Reconnect Chinni Slokalu Instagram'))

    def test_an_open_todo_is_left_alone_and_a_closed_one_comes_back(self):
        row = {'platform': 'instagram', 'account': 'chitti', 'status': 'expiring', 'expiresAt': '2026-12-10T00:00:00Z', 'reconnectUrl': 'u'}
        far = f"u?until={int((stats.dt.datetime.now().timestamp() + 20 * 86400) * 1000)}"
        open_item = {'status': 'pending', 'version': 2, 'title': stats.connection_todo(row, {('instagram', 'chitti'): 'Chinni Slokalu'})['title'], 'link': far}
        self.assertEqual(self.run_check([row], {'reconnect-instagram-chitti': open_item})[1], [])
        stale = self.run_check([row], {'reconnect-instagram-chitti': dict(open_item, link='u?until=1')})[1]
        self.assertEqual(stale[0]['set']['link'], 'u')  # a link about to run out is replaced
        calls = self.run_check([row], {'reconnect-instagram-chitti': {'status': 'done', 'version': 3}})[1]
        self.assertEqual(calls[0]['set']['status'], 'pending')
        self.assertIn('2026-12-10', calls[0]['set']['title'])

    def test_a_passing_account_closes_its_todo_and_unknown_changes_nothing(self):
        existing = {'reconnect-youtube-main': {'status': 'pending', 'version': 1}}
        bad, calls = self.run_check([{'platform': 'youtube', 'account': None, 'status': 'ok', 'reconnectUrl': 'u'},
                                     {'platform': 'instagram', 'account': 'chitti', 'status': 'unknown', 'error': 'rate limit'}], existing)
        self.assertEqual(bad, 0)
        self.assertEqual(calls, [{'action': 'update', 'id': 'reconnect-youtube-main', 'ifVersion': 1,
                                  'set': {'status': 'done', 'note': 'Reconnected: the daily check passed.'}}])

    def test_every_account_goes_to_the_accounts_card_with_its_channel(self):
        self.run_check([{'platform': 'youtube', 'account': None, 'status': 'ok', 'reconnectUrl': 'u'},
                        {'platform': 'instagram', 'account': 'chitti', 'status': 'broken', 'reconnectUrl': 'v'}], {})
        sent = self.sent[0]['accounts']
        self.assertEqual([(a['app'], a['platform'], a['status']) for a in sent],
                         [(stats.APP, 'youtube', 'ok'), ('Chinni Slokalu', 'instagram', 'broken')])


class BreakoutIdsKeepPlatform(unittest.TestCase):
    def test_a_long_video_id_keeps_the_platform_and_a_conflict_is_not_an_error(self):
        import datetime as dt
        now = dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc)
        items, posts = [], {}
        for n in range(6):
            items.append({'id': f'b-{n}', 'data': {'app': 'X', 'posted': {'youtube': f'u{n}', 'instagram': f'i{n}'},
                          'metrics': {'youtube': {'d2': 10}, 'instagram': {'d2': 10}}}})
            posts[f'u{n}'] = posts[f'i{n}'] = {'at': '2026-11-20T00:00:00Z', 'views': 10}
        items.append({'id': 'v-' + 'a' * 120, 'data': {'app': 'X', 'posted': {'youtube': 'w', 'instagram': 'x'}}})
        posts['w'] = posts['x'] = {'at': '2026-11-29T00:00:00Z', 'views': 5000.0}
        sent = []

        def fake(body):
            if any(b['id'] == body['id'] for b in sent):
                raise RuntimeError({'code': 'conflict'})
            sent.append(body)
            return {}
        orig = stats.inbox
        stats.inbox = fake
        try:
            stats.alert_breakouts(items, posts, now)
            stats.alert_breakouts(items, posts, now)  # the next day's run: both conflict, nothing new
        finally:
            stats.inbox = orig
        ids = sorted(b['id'] for b in sent)
        self.assertEqual(len(ids), 2)
        self.assertTrue(ids[0].endswith('-instagram') and ids[1].endswith('-youtube'))
        self.assertTrue(all(len(i) <= 100 for i in ids))
        self.assertIn('5,000 views', sent[0]['summary'])


class BreakoutScheduledUploads(unittest.TestCase):
    """2 Dec 2026 regression: Anaadi uploads YouTube Shorts days ahead with a future publishAt. The day-2 snapshot
    was read 2 days after the upload, before the video went public (d2 0 to 86), so every Anaadi post looked like
    a breakout against a usual of about 85."""

    def test_carousel_counts_from_its_own_post_time(self):
        data = {'postedTimes': {'instagram': '2026-11-25T00:00:00Z'}, 'carouselPostedAt': '2026-11-30T00:00:00Z'}
        self.assertEqual(stats.live_at(data, 'carousel', {}).day, 30)

    import datetime as _dt
    NOW = _dt.datetime(2026, 12, 2, 1, 30, tzinfo=_dt.timezone.utc)

    def ep(self, n, live, views, uploaded='2026-11-20T10:00:00Z', d2=0):
        url = f'https://y/{n}'
        return ({'id': f'ep-{n}', 'title': f'Ep {n}', 'data': {'app': 'Anaadi', 'posted': {'youtube': url},
                 'publishAt': live, 'metrics': {'youtube': {'d2': d2}}}},
                {url: {'at': uploaded, 'views': views}})

    def run_on(self, rows):
        items, posts = [], {}
        for r in rows:
            item, post = self.ep(*r)
            items.append(item)
            posts.update(post)
        return [(i['id'], round(u)) for i, _, _, u in stats.breakouts(items, posts, self.NOW)]

    def test_a_normal_episode_is_not_a_breakout_against_scheduled_uploads(self):
        rows = [(5, '2026-11-24T19:30:00+05:30', 696, '2026-11-20T10:00:00Z', 86),
                (6, '2026-11-25T19:30:00+05:30', 900, '2026-11-20T10:00:00Z', 85),
                (7, '2026-11-26T19:30:00+05:30', 1100), (8, '2026-11-27T19:30:00+05:30', 1300),
                (9, '2026-11-28T19:30:00+05:30', 1500), (10, '2026-11-29T19:30:00+05:30', 2730),
                (11, '2026-11-30T19:30:00+05:30', 2000)]
        self.assertEqual(self.run_on(rows), [])

    def test_a_real_hit_still_counts_and_an_unreleased_upload_is_ignored(self):
        rows = [(n, f'2026-11-2{n}T19:30:00+05:30', 1000 + n * 100) for n in range(1, 7)]
        rows += [(20, '2026-12-01T12:30:00+05:30', 36030),        # went live yesterday: a hit
                 (21, '2026-12-04T12:30:00+05:30', 0)]           # scheduled, not live yet
        self.assertEqual(self.run_on(rows), [('ep-20', 1350)])

    def test_the_day_2_snapshot_counts_from_the_live_time(self):
        data = {'publishAt': '2026-11-29T19:30:00+05:30'}
        self.assertEqual(stats.live_at(data, 'youtube', {'at': '2026-11-27T10:00:00Z'}).isoformat(), '2026-11-29T19:30:00+05:30')
        self.assertEqual(stats.live_at({'postedTimes': {'instagram': '2026-11-30T15:40:31+00:00'}, **data}, 'instagram',
                                       {'at': 'x'}).isoformat(), '2026-11-30T15:40:31+00:00')
        self.assertEqual(stats.live_at({}, 'facebook', {'at': '2026-11-30T10:00:00Z'}).isoformat(), '2026-11-30T10:00:00+00:00')
