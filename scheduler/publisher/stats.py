#!/usr/bin/env python3
"""Sends every channel's daily numbers to the Inbox Channels page: the one stats job for all channels.

The channels come from the Inbox Channel config (action "channelConfig"). Each channel's numbers are read from the
Social Media Publisher accounts in its stats_from cell, else its post_to cell (platform, or youtube:account), with
action "stats", and passed to the Inbox (action "channelStats"). Until a row says, How To Hero reads PLATFORMS on the
main accounts and each serialized channel in platforms/youtube.json reads its own YouTube account. A channel with no
accounts is skipped, and so is another channel's account the publisher says is not connected yet; any other error,
or How To Hero's own accounts not connected, fails the run after the other channels are done. Other channels only
read named accounts (youtube:name): the main accounts are How To Hero's. Running it twice on one day replaces that day's numbers.
Before the numbers it checks every account's sign-in (check_connections): a broken or expiring one gets an Inbox to-do with a
one-click reconnect link, closed again once the account passes.
Needs INBOX_URL, INBOX_TOKEN, SOCIAL_URL and SOCIAL_TOKEN.
"""
import datetime as dt
import json
import os
import re
import statistics
import sys

import lanes
import pipelines
from publish import CHANNELS, SERIES, apply_settings, inbox, item_app, pipeline_ctx, social

APP = 'How To Hero'  # the channel name on the Inbox Channels page
# The Inbox tokens that add How To Hero items. Those items carry no data.app, so the channel claims them by source.
SOURCES = ['queue', 'news']
def times():
    """Every time the Inbox starts publish.yml (IST), with the owner's pipeline settings applied: each channel's daily
    times, the news times, the Anaadi Instagram times, the carousel time and the slots of the lanes the series engine
    posts (pipelines.wake_times). Every one of them is a setting in Inbox Settings, Publishing rules."""
    return pipelines.wake_times(pipeline_ctx(), pipelines.patch_plan(lanes.load()))


try:
    TIMES = times()
except Exception:  # a bad plan must not stop the stats run
    TIMES = []

# Workflows here that the Inbox timer starts on time (IST), because GitHub's own schedule runs hours late.
# learn.yml (the weekly How To Hero report) lives in the studio repo, so that job names its repo; the Inbox must support that.
LEARN_REPO = 'ravitejakamalapuram/howtohero-studio'
JOBS = [{'workflow': 'stats.yml', 'time': '06:53'}, {'workflow': 'learn.yml', 'time': '09:11', 'day': 'mon', 'repo': LEARN_REPO}]


def jobs(settings):
    """JOBS with the times the owner set in the Inbox (Studio publisher: statsTime, learnDay, learnTime)."""
    st = (settings or {}).get('Studio publisher') or {}
    first = lambda v, d: v[0] if isinstance(v, list) and v else d
    return [{'workflow': 'stats.yml', 'time': first(st.get('statsTime'), JOBS[0]['time'])},
            {'workflow': 'learn.yml', 'time': first(st.get('learnTime'), JOBS[1]['time']), 'day': st.get('learnDay') or JOBS[1]['day'], 'repo': LEARN_REPO}]


# How a video was watched, as Social Media Publisher returns it: Instagram's skip rate, watch time, shares and saves,
# and YouTube's engaged views (the ones that kept playing; the only Shorts views the Partner Programme counts).
WATCH = ('skipRate', 'avgWatchTime', 'shares', 'saves', 'engagedViews')


def aged(m, age, post):
    """One platform's stored numbers for a video (data.metrics.<platform>) after today's reading, or None when
    nothing new is due. Views are kept once at day 2 and once at day 7. The watch numbers (WATCH: the share that
    left in the first 3 seconds, average watch time, shares and saves on Instagram; engaged views on YouTube) are
    kept as m['watch'] with the day they were read and the views at that reading (so a share of views can be worked
    out): at day 2 for an early look, replaced once at day 7 by a reading that is at least as complete."""
    m, changed = dict(m or {}), False
    for day in (2, 7):
        if age >= day and f'd{day}' not in m and post.get('views') is not None:
            m[f'd{day}'] = post['views']
            changed = True
    watch = {k: post[k] for k in WATCH if post.get(k) is not None}
    day = 7 if age >= 7 else 2 if age >= 2 else 0
    old = m.get('watch') or {}
    # One reading is kept whole, so its numbers and its views belong together: the day-7 reading replaces the
    # day-2 one only when it has every number that one had (a refused metric at day 7 keeps the day-2 reading).
    if watch and day > old.get('day', 0) and all(k in watch for k in WATCH if k in old):
        m['watch'] = dict(watch, day=day, **({'views': post['views']} if post.get('views') is not None else {}))
        changed = True
    return m if changed else None


def live_at(data, platform, post):
    """When a post went live: the publisher's time for that platform (data.postedTimes), else YouTube's scheduled
    publishAt, else the upload time the platform reports. Anaadi and The Last Signal upload to YouTube days ahead
    with a future publishAt, so the upload time would count days in which nobody could watch."""
    times = data.get('postedTimes') if isinstance(data.get('postedTimes'), dict) else {}
    platform = str(platform).lower()
    own = data.get('carouselPostedAt') if platform == 'carousel' else times.get(platform)  # the carousel posts after the Reel
    for v in (own, data.get('publishAt') if platform == 'youtube' else None, (post or {}).get('at')):
        try:
            when = dt.datetime.fromisoformat(str(v).replace('Z', '+00:00')) if v else None
        except ValueError:
            continue
        if when:
            return when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)
    return None


def snapshot(posts):
    """Stores each posted video's numbers at day 2 and day 7 in data.metrics.<platform> (see aged), so the weekly
    learn.py compares every video at the same age. posts: {post url: that post from Social Media Publisher's stats}."""
    now = dt.datetime.now(dt.timezone.utc)
    items = inbox({'action': 'list', 'type': 'video', 'status': 'posted', 'limit': 1000})['items']
    for item in items:
        data = item.get('data') if isinstance(item.get('data'), dict) else {}
        metrics, changed = dict(data.get('metrics') or {}), False
        # A video's Instagram carousel (publish.py run_carousel) is stored as its own "carousel" platform.
        links = list((data.get('posted') or {}).items()) + ([('carousel', data['carouselUrl'])] if data.get('carouselUrl') else [])
        for platform, url in links:
            if url not in posts:
                continue
            when = live_at(data, platform, posts[url])
            if not when or when > now:  # not live yet: its views are not day-2 views
                continue
            age = (now - when).days
            m = aged(metrics.get(platform), age, posts[url])
            if m:
                metrics[platform], changed = m, True
        if changed:
            inbox({'action': 'update', 'id': item['id'], 'ifVersion': item['version'], 'set': {'data': dict(data, metrics=metrics)}})
            item['data'] = dict(data, metrics=metrics)
    return items


# Breakout alert (owner's December roadmap, 2026-12-01): a video far above its channel's usual views in its first days
# gets a to-do, so the daily manager run (ops/jobs/growth.md) drafts follow-ups while the topic is hot.
BREAKOUT = {'ratio': 5, 'minViews': 1000, 'days': 3, 'baseDays': 28, 'minSamples': 5}


def breakout_cfg(settings):
    """BREAKOUT with the owner's values from Inbox Settings (Studio publisher: breakoutRatio, breakoutMinViews)."""
    st = (settings or {}).get('Studio publisher') or {}
    num = lambda v, d: v if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else d
    return dict(BREAKOUT, ratio=num(st.get('breakoutRatio'), BREAKOUT['ratio']),
                minViews=num(st.get('breakoutMinViews'), BREAKOUT['minViews']))


def breakouts(items, posts, now, cfg=BREAKOUT):
    """[(item, platform, views, usual)] for videos posted in the last cfg days whose views are at least ratio times their
    channel's usual views on that platform and at least minViews. Usual = the median of today's views of that channel's
    other videos that went live on that platform in the last baseDays (live time from live_at, so a scheduled upload
    counts from when it went public). Older videos have had longer to gather views, so this errs toward fewer alerts; a channel with fewer than minSamples of them is skipped,
    since a median of two videos says nothing."""
    base, fresh = {}, []
    for item in items:
        data = item.get('data') if isinstance(item.get('data'), dict) else {}
        for platform, url in (data.get('posted') or {}).items():
            if not isinstance(url, str) or url not in posts:
                continue
            when = live_at(data, platform, posts[url])
            views = posts[url].get('views')
            if not when or when > now or not isinstance(views, (int, float)):
                continue
            age = (now - when).total_seconds() / 86400
            key = (item_app(item), platform)
            if age <= cfg['baseDays']:
                base.setdefault(key, []).append((item['id'], views))
            if age <= cfg['days']:
                fresh.append((item, platform, views, key))
    out = []
    for item, platform, views, key in fresh:
        others = [v for i, v in base.get(key, []) if i != item['id']]
        if len(others) < cfg['minSamples']:
            continue
        usual = max(1, statistics.median(others))
        if views >= cfg['minViews'] and views >= cfg['ratio'] * usual:
            out.append((item, platform, views, usual))
    return out


def alert_breakouts(items, posts, now, cfg=BREAKOUT):
    """One to-do per breakout video and platform (fixed id, so it goes out once)."""
    for item, platform, views, usual in breakouts(items, posts, now, cfg):
        times = views / usual
        link = ((item.get('data') or {}).get('posted') or {}).get(platform)
        title = f"Breakout: {item.get('title') or item['id']} is at {times:.0f}x usual views on {platform}"
        try:
            # Inbox ids are ^[a-z0-9][a-z0-9-]{0,99}$: a hand-typed "YouTube" key or a long video id must not break it.
            clean = lambda x: re.sub(r'[^a-z0-9-]+', '-', str(x).lower()).strip('-')
            tail = '-' + clean(platform)  # kept whole, so a long video id can't make two platforms share one id
            inbox({'action': 'add', 'id': ('breakout-' + clean(item['id']))[:100 - len(tail)].rstrip('-') + tail,
                   'type': 'todo', 'status': 'pending',
                   'title': title[:120],
                   'summary': f"{views:,.0f} views in its first days against a usual {usual:,.0f}. The morning manager run drafts "
                              "3 follow-ups from the same series or topic for approval.",
                   **({'link': link} if link else {}),
                   'data': {'app': item_app(item), 'icon': '🚀', 'breakout': {'item': item['id'], 'platform': platform,
                            'views': views, 'usual': usual, 'times': round(times, 1)}}})
            print(f'breakout: {title}')
        except (RuntimeError, OSError) as e:
            if 'conflict' in str(e):  # the id exists: this breakout was flagged before
                print(f"breakout {item['id']} {platform} already flagged")
            else:
                print(f"breakout {item['id']} {platform} NOT flagged: {e}")


PLATFORM_NAMES = {'youtube': 'YouTube', 'instagram': 'Instagram', 'facebook': 'Facebook', 'threads': 'Threads'}


def connection_id(row):
    """The Inbox id of an account's reconnect to-do (Inbox ids are ^[a-z0-9][a-z0-9-]{0,99}$)."""
    return re.sub(r'[^a-z0-9-]+', '-', f"reconnect-{row['platform']}-{row.get('account') or 'main'}".lower()).strip('-')[:100]


def connection_todo(row, names):
    """The fields of the Inbox to-do for one broken or expiring account, or None when it needs nothing."""
    platform, account = row['platform'], row.get('account') or ''
    if row.get('status') not in ('broken', 'expiring'):
        return None
    channel = names.get((platform, account)) or (APP if not account else account)
    where = f"{channel} {PLATFORM_NAMES.get(platform, platform)}"
    if row['status'] == 'broken':
        title = f'Reconnect {where}: its sign-in stopped working'
        why = row.get('error') or 'The platform no longer accepts the sign-in.'
    else:
        title = f"Reconnect {where}: its sign-in ends {(row.get('expiresAt') or '')[:10]}"
        why = 'It still works, but stops on that date unless you sign in again.'
    summary = (f"{why} Posts and stats for this account fail until it is reconnected. Open the link in a browser signed in "
               "as the account's owner and press Sign in; it only accepts the same account as before. "
               "This to-do closes by itself after the next daily check passes.")
    return {'type': 'todo', 'status': 'pending', 'title': title[:120], 'summary': summary, 'link': row['reconnectUrl'],
                  'data': {'app': channel, 'icon': '🔌', 'connection': {k: row.get(k) for k in ('platform', 'account', 'status', 'expiresAt')}}}


def link_until(link):
    """The expiry (ms) a reconnect link carries, or 0 when it has none."""
    m = re.search(r'[?&]until=(\d+)', link or '')
    return int(m.group(1)) if m else 0


def sync_connection(row, names):
    """Adds, refreshes, reopens or closes one account's reconnect to-do. Returns 1 when the account needs a reconnect."""
    if row.get('status') == 'unknown':
        print(f"connection {row['platform']}:{row.get('account') or 'main'} not checked: {row.get('error')}")
        return 0
    todo = connection_todo(row, names)
    slug = connection_id(row)
    try:
        item = inbox({'action': 'get', 'id': slug})['item']
    except RuntimeError as e:
        if 'not_found' not in str(e):
            raise
        item = None
    open_ = item and item.get('status') == 'pending'
    if not todo:
        if open_:
            inbox({'action': 'update', 'id': slug, 'ifVersion': item['version'], 'set': {'status': 'done', 'note': 'Reconnected: the daily check passed.'}})
            print(f"connection {row['platform']}:{row.get('account') or 'main'} ok again, to-do closed")
        return 0
    print(f"connection {row['platform']}:{row.get('account') or 'main'} {row['status']}: {todo['title']}")
    fields = {k: v for k, v in todo.items() if k != 'type'}
    if not item:
        inbox(dict(todo, action='add', id=slug))
    elif not open_:  # done or rejected earlier, broken again: bring it back with a fresh link
        inbox({'action': 'update', 'id': slug, 'ifVersion': item['version'], 'set': fields})
    elif item.get('title') != todo['title'] or link_until(item.get('link')) < (dt.datetime.now().timestamp() + 7 * 86400) * 1000:
        # still open: refresh it when the problem changed or its link runs out within a week
        inbox({'action': 'update', 'id': slug, 'ifVersion': item['version'], 'set': fields})
    return 1


def check_connections(plan_map):
    """Files an Inbox to-do for each broken or expiring account (with its one-click reconnect link) and closes it once
    the account passes again. A check the publisher could not finish ("unknown") changes nothing. Returns the number of
    accounts that need a reconnect."""
    names = {(p, a): app for app, accounts in plan_map.items() for p, a in accounts.items()}
    rows = social({'action': 'connections'}).get('connections', [])
    bad = 0
    for row in rows:
        try:
            bad += sync_connection(row, names)
        except Exception as e:  # one Inbox hiccup must not skip the other accounts
            print(f"connection {row.get('platform')}:{row.get('account') or 'main'} to-do NOT updated: {e}")
    # Every account, healthy ones too, for the Inbox Today page's Accounts card; its Check now starts connections.yml.
    # a platform the stats run doesn't read (Threads) still belongs to the channel that owns that account
    by_account = {acct: app for (_p, acct), app in names.items()}
    accounts = [dict({k: r.get(k) for k in ('platform', 'account', 'status', 'title', 'url', 'expiresAt', 'error', 'note', 'reconnectUrl')},
                     app=names.get((r['platform'], r.get('account') or '')) or by_account.get(r.get('account') or '') or (APP if not r.get('account') else r['account'])) for r in rows]
    body = {'action': 'setConnections', 'accounts': accounts}
    if os.environ.get('GITHUB_REPOSITORY'):
        body['check'] = {'repo': os.environ['GITHUB_REPOSITORY'], 'workflow': 'connections.yml'}
    try:
        inbox(body)
    except Exception as e:  # an Inbox without the Accounts card yet: the to-dos above still went out
        print(f'Accounts card not updated: {e}')
    print(f'connections: {len(rows) - bad} of {len(rows)} accounts fine')
    return bad


def plan():
    """{Inbox channel: {platform: Social Media Publisher account}}, '' for a platform's main account."""
    out = {APP: {p.strip(): '' for p in os.environ.get('PLATFORMS', 'instagram,facebook,youtube').split(',') if p.strip()}}
    out.update({c['app']: {'youtube': c['account']} for c in SERIES.values() if c.get('app') and c.get('account')})
    try:
        channels = inbox({'action': 'channelConfig'}).get('channels', {})
    except Exception as e:  # an older Inbox: the defaults above still send today's numbers
        print(f'channelConfig unavailable, using the defaults: {e}')
        channels = {}
    for app, c in channels.items():
        if c.get('statsFromError'):
            print(f"{app}: stats_from can't be read ({c['statsFromError']}); using post_to")
        wanted = c.get('statsFrom') or c.get('postTo') or {}
        if app != APP:  # a main account is How To Hero's: reading it here would file its numbers under another channel
            wanted = {p: a for p, a in wanted.items() if a}
        if wanted:
            out[app] = wanted
        elif app not in out:
            print(f'{app}: skipped, no stats_from or post_to in the Inbox Channel config')
    return out


def main_connections():
    """Only the account check (connections.yml, the Inbox's Check now button)."""
    check_connections(plan())
    return 0


def main():
    failed, posts = 0, {}
    try:
        settings = apply_settings()
        job_list = jobs(settings)
    except Exception as e:  # never stop the stats run over settings
        print(f'settings not applied: {e}')
        settings, job_list = {}, JOBS
    plan_map = plan()
    try:
        check_connections(plan_map)
    except Exception as e:  # the health check must never stop the stats run
        print(f'connection check skipped: {e}')
    for app, accounts in plan_map.items():
        for p, account in accounts.items():
            name = f"{app} {p}" + (f':{account}' if account else '')
            try:
                s = social(dict({'action': 'stats', 'platform': p, 'limit': 50}, **({'account': account} if account else {})))
                posts.update({x['url']: x for x in s.get('posts', []) if x.get('url')})
                body = {'action': 'channelStats', 'app': app, 'platform': p, 'followers': s.get('followers'), 'posts': s.get('posts', [])}
                if app == APP:
                    body['sources'] = SOURCES
                    if os.environ.get('GITHUB_REPOSITORY'):  # lets the dashboard's "Post now" start publish.yml here,
                        # and the Inbox's timer start it at the daily slots in TIMES (IST), since GitHub's schedule never fired
                        body['publish'] = {'repo': os.environ['GITHUB_REPOSITORY'], 'workflow': 'publish.yml', 'replies': 'replies.yml',
                                           'times': times(), 'first': ['news']}
                        body['jobs'] = job_list
                r = inbox(body)
                print(f"{name}: {r.get('followers')} followers, {r.get('posts')} posts, {r.get('views')} views")
            except Exception as e:  # one account failing should not stop the others
                if app != APP and 'not_connected' in str(e):  # How To Hero's own accounts dropping out still fail the run
                    print(f'{name}: skipped, not connected in the Social Media Publisher yet')
                    continue
                failed += 1
                print(f'{name} FAILED: {e}')
    try:
        items = snapshot(posts)
    except Exception as e:  # the daily numbers above are already sent
        failed += 1
        items = None
        print(f'day 2 / day 7 snapshot FAILED: {e}')
    if items is not None:
        try:
            alert_breakouts(items, posts, dt.datetime.now(dt.timezone.utc), breakout_cfg(settings))
        except Exception as e:  # an alert must never fail the stats run
            print(f'breakout check skipped: {e}')
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main_connections() if '--connections' in sys.argv else main())
