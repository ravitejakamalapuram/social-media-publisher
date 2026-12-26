#!/usr/bin/env python3
"""Posts approved videos from the Inbox through Social Media Publisher, for every channel in publisher/channels.json.

Each run does the following for each channel in turn (only that channel's cards, by data.app; a card of an app not
listed there is never posted). It takes the freshest approved news video (its slot is ignored), else, in a run at one of the
channel's daily times, the first approved video whose slot has passed (by slot; a video with no slot first gets the next free one of
its channel's daily times, 19:30 IST by default). A channel puts out at most as many new videos a day as it has daily times, and at
most NEWS_PER_DAY of them are news; news older than NEWS_MAX_HOURS leaves the queue (status ready). It publishes the video to
every platform in PLATFORMS that is connected, waits for the jobs, then marks the item "posted" in the Inbox
with the post links in data.posted. One video per run, so a backlog goes out one run apart.

An item counts as posted only once every platform has succeeded. A platform that still fails after this
run's retries leaves the item approved, so the next run tries that platform again (platforms already done
return their first job and don't post twice). After MAX_RUNS failed runs on one platform the publisher gives
up on it, marks the item posted (or "ready" if nothing posted) and says why in the note.

Safe to run again at any time: each post uses the key "<item id>-<platform>", so Social Media Publisher returns
the first job instead of posting twice.

Needs INBOX_URL, INBOX_TOKEN, SOCIAL_URL and SOCIAL_TOKEN. Where to post comes from the Inbox: "post_to" in the
channel's row of its Channel config tab (platform, or platform:account for a Social Media Publisher account other than
the main one; YouTube, Instagram and Facebook). When that is empty, or the Inbox has no channelConfig yet, the default channel (How To Hero) uses
PLATFORMS, default "instagram,facebook,youtube"; any other channel posts nowhere. Any other Inbox error, or a post_to cell it can't read, stops the run instead of guessing.
LinkedIn is left out: the connected account is a personal profile.
YouTube uploads go out public (tested 16 Nov 2026: no API audit needed).
Each run first writes data.links on pending and approved videos: the main video plus one Drive link per platform
version, so the Inbox card and Telegram message offer every version (LINKS_ONLY=true stops after that).
Run with --dry-run to see what it would post.
Manual runs can set POST_NOW=true (ignore the slot, take the next approved video) or ITEM_ID=<id> (post that
approved video now). Either way only approved videos go out, and the per-platform key still stops double posts.
"""
import base64
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

import lanes
import occasions
import pipelines
import switches

WAIT_SECONDS = 15 * 60
MAX_RETRIES = 2  # retries per platform within one run
MAX_RUNS = 3  # runs a platform may fail before the publisher gives up on it
SEND_LEAD = 5 * 60  # seconds before a post time that its posts are sent, so they are live at the time (setting sendLeadMinutes)
HOLD_MAX = 20 * 60  # a run started this early (the Inbox starts it 15 minutes ahead) waits for the next post time
DRY = '--dry-run' in sys.argv
ITEM_ID = os.environ.get('ITEM_ID', '').strip()
POST_NOW = os.environ.get('POST_NOW') == 'true'
LINKS_ONLY = os.environ.get('LINKS_ONLY') == 'true'
# What each platform accepts (maxSeconds, versionSeconds): platforms/<name>.json, one file per platform.
PLATFORM_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'platforms')
RULES = {f[:-5]: json.load(open(os.path.join(PLATFORM_DIR, f))) for f in os.listdir(PLATFORM_DIR) if f.endswith('.json')}

SERIES = RULES.get('youtube', {}).get('channels', {})  # serialized channels, e.g. anaadi
# The channels posted one video at a time (publisher/channels.json), by Inbox app name. Each run posts the next due
# video of each, in turn; APP is the one being posted now. Cards with no data.app belong to the default channel.
CHANNELS = {k: v for k, v in json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'channels.json'))).items()
            if not k.startswith('_')}
DEFAULT_APP = next(k for k, v in CHANNELS.items() if v.get('default'))
APP = DEFAULT_APP  # this channel's row in the Inbox Channel config tab
ACCOUNTS = {}  # {platform: Social Media Publisher account} from post_to; '' or missing means the main account

def call(url, token, body):
    body = dict(body, token=token)
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=120) as r:  # Apps Script answers POST with a redirect to GET
        out = json.loads(r.read().decode())
    if not out.get('ok'):
        raise RuntimeError(f"{body['action']}: {out.get('error')}")
    return out


LIST_ALL = 1000  # a list call with this limit means "every match": inbox() pages through them, so a big Inbox is never cut off
LIST_PAGE = 500


def inbox(body):
    url, token = os.environ['INBOX_URL'], os.environ['INBOX_TOKEN']
    if body.get('action') != 'list' or body.get('limit') != LIST_ALL:
        return call(url, token, body)
    out = call(url, token, dict(body, limit=LIST_PAGE, offset=0))
    items, seen = list(out.get('items', [])), {i['id'] for i in out.get('items', [])}
    last = 0
    while out.get('next') is not None and out['next'] > last:  # an Inbox without paging never sends next: one page, as before
        last = out['next']
        out = call(url, token, dict(body, limit=LIST_PAGE, offset=last))
        fresh = [i for i in out.get('items', []) if i['id'] not in seen]  # an item that moved between pages shows once
        seen.update(i['id'] for i in fresh)
        items += fresh
        if not out.get('items'):
            break
    return dict(out, items=items, count=len(items), offset=0, next=None)


SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'settings.json')
# The owner tunes these in the Inbox (Settings, Publishing rules); the values below are the defaults in settings.json.
# {(app, key): (module constant, multiplier)}: minutes become seconds where the constant counts seconds.
SETTINGS_MAP = {
    ('How To Hero · News', 'newsEveryDays'): ('NEWS_EVERY_DAYS', 1), ('How To Hero · News', 'newsPerDay'): ('NEWS_PER_DAY', 1),
    ('How To Hero · News', 'newsMaxHours'): ('NEWS_MAX_HOURS', 1), ('How To Hero', 'spacePerDay'): ('SPACE_PER_DAY', 1),
    ('Studio publisher', 'waitMinutes'): ('WAIT_SECONDS', 60), ('Studio publisher', 'engineWaitMinutes'): ('ENGINE_WAIT', 60),
    ('Studio publisher', 'igSeriesWaitMinutes'): ('IG_SERIES_WAIT', 60), ('Studio publisher', 'maxRetries'): ('MAX_RETRIES', 1),
    ('Studio publisher', 'sendLeadMinutes'): ('SEND_LEAD', 60), ('Studio publisher', 'maxRuns'): ('MAX_RUNS', 1), ('Studio publisher', 'lateHours'): ('LATE_HOURS', 1),
}
SETTINGS = {}  # {app: {key: value}} as the Inbox answered, after apply_settings()


def pipeline_ctx():
    """The live config the pipeline cards read and change (pipelines.py). news: the default news times, every
    platform's postTimesIST in platforms/<name>.json merged; the "How To Hero · News" card is where they are changed."""
    news = sorted({t for r in RULES.values() for t in r.get('postTimesIST', [])})
    return {'channels': CHANNELS, 'series': SERIES, 'ig': IG_SERIES, 'times': base_times, 'plan': lanes.load(), 'news': news}


def apply_settings():
    """Sends settings.json to the Inbox (declareSettings) and sets the module constants from the owner's values. Any
    problem keeps the defaults: a settings outage must never stop a post. Returns {app: {key: value}}."""
    try:
        with open(SETTINGS_FILE) as f:
            decl = {k: v for k, v in json.load(f).items() if not k.startswith('_')}
    except (OSError, ValueError) as e:
        print(f'settings.json not read, using defaults: {e}')
        return SETTINGS
    try:  # one card per pipeline, built from the live config files (pipelines.py)
        decl.update(pipelines.declare(pipeline_ctx()))
    except Exception as e:
        print(f'pipeline settings not declared: {e}')
    try:  # the channel x platform switches grid, from the Inbox's own Posts to
        decl[switches.APP] = switches.declare(inbox({'action': 'channelConfig'}).get('channels', {}))
        if not decl[switches.APP]:
            del decl[switches.APP]
    except Exception as e:
        print(f'platform switches not declared: {e}')
    for app, items in decl.items():
        defaults = {x['key']: x['default'] for x in items if x.get('type') != 'info'}
        values = defaults
        try:
            got = None
            if not DRY:  # a dry run only reads
                try:
                    got = inbox({'action': 'declareSettings', 'app': app, 'settings': items}).get('values') or {}
                except Exception as e:  # e.g. another token declared it first: the owner's values still count
                    print(f'settings for {app}: not declared ({e}); reading the stored values')
            if got is None:
                got = ((inbox({'action': 'settings'}).get('apps') or {}).get(app) or {}).get('values') or {}
            values = dict(defaults, **{k: v for k, v in got.items() if k in defaults})
        except Exception as e:  # an older Inbox answers unknown_action; nothing here may stop a post
            print(f'settings for {app}: Inbox not reached ({e}); using defaults')
        SETTINGS[app] = values
        for key, v in values.items():
            const = SETTINGS_MAP.get((app, key))
            if const and isinstance(v, (int, float)) and not isinstance(v, bool):
                globals()[const[0]] = int(v * const[1])
    switches.use(SETTINGS.get(switches.APP))
    try:
        pipelines.apply(pipeline_ctx(), SETTINGS)
    except Exception as e:  # the files' own values stay
        print(f'pipeline settings not applied: {e}')
    changed = [f'{app}.{k}={v}' for app, vals in SETTINGS.items() for k, v in vals.items()
               if any(x['key'] == k and x.get('type') != 'info' and v != x['default'] for x in decl[app])]
    print('settings: ' + (', '.join(changed) if changed else 'all defaults'))
    return SETTINGS


CARD_RULES_APP = 'Studio publisher'  # the declarer, the same name as its settings


def card_rules():
    """The rules the Inbox enforces on every card write: a serialized channel's video cards (data.channel, as
    series_name reads it) use one of its groups, unless they are a one-off special (data.youtubeAt) or posted by
    hand (data.handPost)."""
    return [{'type': 'video', 'where': {'channel': name}, 'field': 'group', 'oneOf': series_groups(name),
             'unless': ['youtubeAt', 'handPost']} for name in SERIES]


def declare_card_rules():
    """Sends card_rules() to the Inbox. Never stops a post: an older Inbox answers unknown_action."""
    if DRY:
        return
    try:
        inbox({'action': 'declareCardRules', 'app': CARD_RULES_APP, 'rules': card_rules()})
    except Exception as e:
        print(f'card rules: {e}')


def social(body):
    return call(os.environ['SOCIAL_URL'], os.environ['SOCIAL_TOKEN'], body)


def post_id(job):
    """The platform's id of a posted video (Instagram mediaId, Facebook/YouTube videoId), or None. dms.py reads the
    comments of a post by it."""
    r = job.get('result') or {}
    return r.get('mediaId') or r.get('videoId') or r.get('id')


def when(item):
    try:
        return dt.datetime.fromisoformat(item['slot'])
    except (KeyError, TypeError, ValueError):
        return None


IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
SHIFT = dt.timedelta(0)  # how far the run's plan clock runs ahead of the real one (hold_for_slot)


def utcnow():
    """The time posts are planned for: the real time, plus SHIFT when the run started early for a post time."""
    return dt.datetime.now(dt.timezone.utc) + SHIFT


def next_slot(now, times, horizon):
    """The last of times (IST, HH:MM) after now and at most horizon seconds ahead, else None. The last, so two times close
    together are both served by one run that plans for the later one."""
    t = now.astimezone(IST)
    ahead = [at for hm in times for d in (0, 1)
             for at in [dt.datetime.combine(t.date() + dt.timedelta(days=d), dt.time.fromisoformat(hm), IST)]
             if 0 < (at - now).total_seconds() <= horizon]
    return max(ahead) if ahead else None


def hold_for_slot(times=None, sleep=time.sleep):
    """The Inbox starts a run 15 minutes before a post time, so timer lag and start-up never make a post late. The run
    waits here until SEND_LEAD before the time (the uploads take about that long), then plans as if it were the time
    (SHIFT). A run started late, or not near a post time, does not wait. Never stops a post: any problem skips the wait."""
    global SHIFT
    try:
        if times is None:
            times = pipelines.wake_times(pipeline_ctx(), pipelines.patch_plan(lanes.load()))
        now = dt.datetime.now(dt.timezone.utc)
        at = next_slot(now, times, HOLD_MAX)
        if not at:
            return None
        wait = (at - now).total_seconds() - SEND_LEAD
        if wait > 0:
            print(f'holding {int(wait)} s for the {at.astimezone(IST):%H:%M} IST post time')
            sleep(wait)
        SHIFT = at - dt.datetime.now(dt.timezone.utc)
        return at
    except Exception as e:
        print(f'not holding for a post time: {e}')
        return None


DAILY_SLOT = '19:30'  # a channel's daily posting time when channels.json gives it no "time" or "times"


_INBOX_TIMES = {}  # {app: the post_times the Inbox owner set for it, [] for none}, read once per run


def inbox_times(app):
    """The post_times cell of the Inbox Channel config (the card's default when set), or [] when none. An Inbox that
    can't answer channelConfig yet counts as none; a cell it can't read stops the run instead of guessing."""
    if app not in _INBOX_TIMES:
        try:
            cfg = inbox({'action': 'channelConfig'}).get('channels', {}).get(app) or {}
        except RuntimeError as e:
            if 'unknown_action' not in str(e):
                raise
            cfg = {}
        if cfg.get('postTimesError'):
            raise RuntimeError(f"post_times for {app} in the Inbox Channel config can't be read: {cfg['postTimesError']}")
        _INBOX_TIMES[app] = sorted(cfg.get('postTimes') or [])
    return _INBOX_TIMES[app]


def daily_times(app):
    """A channel's daily posting times (IST, HH:MM): the Inbox's post_times, else channels.json "times", else its
    one "time", else DAILY_SLOT. The Inbox is where the owner changes them."""
    own = pipelines.OWN.get((app, 'postTimes'))  # the owner's times in Settings, Publishing pipelines win
    return sorted(own) if own else base_times(app)


def base_times(app):
    c = CHANNELS.get(app) or {}
    return inbox_times(app) or sorted(c.get('times') or [c.get('time') or DAILY_SLOT])


def save_slot(i, at):
    """Writes a card's new slot to the Inbox; False when the Inbox refused (the next run tries again)."""
    i['slot'] = at.isoformat()
    try:
        fresh = inbox({'action': 'get', 'id': i['id']})['item']
        inbox({'action': 'update', 'id': i['id'], 'ifVersion': fresh['version'], 'set': {'slot': i['slot']}})
    except (RuntimeError, OSError, KeyError) as e:  # never let slotting stop a post
        print(f"not slotted {i['id']}: {e}")
        return False
    print(f"slotted {i['id']} for {i['slot']}")
    return True


def occasion_window():
    """Days ahead a card's festival may pull it (Inbox Settings, the channel's "Festival window"); 0 is off."""
    try:
        return max(0, int(pipelines.OWN.get((APP, 'occasionDays'), pipelines.OCCASION_DAYS)))
    except (TypeError, ValueError):
        return pipelines.OCCASION_DAYS


def slot_unslotted(items, now=None):
    """Give every approved non-news video that has no slot the next free time of its channel's daily times (IST), and
    save it on the Inbox card, so it waits its turn like the rest instead of posting at the very next run.
    A card with data.occasion (occasions.py) takes its festival's day when one is within the window, else a free time on
    its deity's weekday this week; a slotted card whose festival comes into the window moves up to that day, swapping
    with the card that held it."""
    if POST_NOW or DRY:
        return
    now = (now or utcnow()).astimezone(IST)
    today, window = now.date(), occasion_window()
    weekdays = bool(pipelines.OWN.get((APP, 'occasionWeekdays'), True))
    todo = [i for i in items if when(i) is None and not is_news(i)]
    try:
        movers = [i for i in items if when(i) and not is_news(i) and not post_next(i) and not posted_at(i)
                  and (ev := occasions.next_event(i, today, window)) and when(i).astimezone(IST).date() > ev[0]]
    except Exception as e:  # an occasion problem must never stop a post: the queue stays as it is
        print(f'occasion moves skipped: {e}')
        movers = []
    if not todo and not movers:
        return
    holder = {}
    for st in ('approved', 'pending'):
        for i in inbox({'action': 'list', 'status': st, 'type': 'video', 'limit': 1000})['items']:
            if when(i) and mine(i):  # each channel fills its own times
                holder[when(i).astimezone(IST).replace(second=0, microsecond=0)] = i
    times = [dt.time.fromisoformat(t) for t in daily_times(APP)]
    every = [dt.datetime.combine(today + dt.timedelta(days=d), t, IST) for d in range(0, 3660) for t in times]
    near = [f for f in every[:len(times) * (max(window, 7) + 2)] if f > now and f not in holder]
    for i in movers:
        ev = occasions.next_event(i, today, window)
        mine_at = when(i).astimezone(IST).replace(second=0, microsecond=0)
        at = next((f for f in near if f.date() == ev[0]), None) or next((f for f in reversed(near) if f.date() < ev[0]), None)
        other = None
        if not at:  # the festival's time is taken: swap, unless that card is there for a festival of its own by then
            at = next((f for f in sorted(holder) if f.date() == ev[0] and f > now), None)
            other = holder.get(at)
            own = occasions.next_event(other, today, window) if other else None
            if not other or other is i or (own and own[0] <= mine_at.date()):
                continue
        print(f"{i['id']}: {ev[1]} on {ev[0]}")
        if not save_slot(i, at):
            continue
        holder[at] = i
        if other:
            save_slot(other, mine_at)  # a failed save leaves both on one time; daily_limit still posts one, the next run fixes it
            holder[mine_at] = other
        else:
            near.remove(at)
            holder.pop(mine_at, None)
    first_day = today + dt.timedelta(days=1)  # a plain card never takes a time today
    free = (f for f in every if f.date() >= first_day and f not in holder)
    for i in sorted(todo, key=lambda i: i.get('createdAt') or ''):
        try:
            at = occasions.pick(i, [f for f in near if f not in holder], today, window, weekdays)
        except Exception as e:
            print(f"occasion slot skipped for {i['id']}: {e}")
            at = None
        if at:
            near.remove(at)
        else:
            at = next(f for f in free if f not in holder)
            # The owner's own idea goes ahead of the scout's: it takes the first time from tomorrow held by a scout card
            # with no festival, and that card takes this one. Festival cards, other owner cards and "Post next" stay put.
            ahead = next((f for f in sorted(holder) if first_day <= f.date() and f < at and swappable(holder[f])), None) \
                if is_owner(i) else None
            if ahead:
                # The scout card moves first: if that save fails nothing changed and this card takes the free time; if
                # the owner's save fails, its card stays unslotted and the next run gives it the freed time.
                other = holder[ahead]
                if save_slot(other, at):
                    holder[at] = other
                    del holder[ahead]
                    at = ahead
        if save_slot(i, at):
            holder[at] = i


def is_owner(i):
    """True for a card the owner asked for in person (data.origin "owner"); every other card is the scout's."""
    data = i.get('data') if isinstance(i.get('data'), dict) else {}
    return data.get('origin') == 'owner'


def swappable(i):
    """A waiting scout card an owner card may take the time of: not the owner's, no festival, not marked "Post next",
    not news and not posted anywhere yet."""
    data = i.get('data') if isinstance(i.get('data'), dict) else {}
    return not is_owner(i) and not data.get('occasion') and not post_next(i) and not is_news(i) and not posted_at(i)


def item_app(i):
    """The channel a card posts to: its data.app, or the default channel for a card without one."""
    data = i.get('data') if isinstance(i.get('data'), dict) else {}
    return str(data.get('app') or '').strip() or DEFAULT_APP

def hand_post(i):
    """True for a card the owner posts by hand (data.handPost), e.g. a Reel that needs Instagram's in-app audio."""
    return isinstance(i.get('data'), dict) and i['data'].get('handPost') is True


def mine(i):
    """True for a card of the channel being posted now; serialized channels go through run_series instead."""
    return item_app(i) == APP and not series_name(i) and not hand_post(i)

def is_news(i):
    return i.get('source') == 'news' or str(i['id']).startswith('news-')


def post_next(i):
    """When the owner marked the card "Post next" in the Inbox (data.postNext, an ISO time), else ''. Earlier marks go first."""
    data = i.get('data') if isinstance(i.get('data'), dict) else {}
    v = data.get('postNext')
    return v if isinstance(v, str) and v else ''


SPACE_WORDS = re.compile(r'\b(space(craft|ship|x| station| telescope)?|nasa|isro|esa|iss|exoplanets?|planet\w*|moons?|lunar|mars|mercury|jupiter|saturn|uranus|neptune|'
                         r'pluto|europa|titan|asteroid\w*|comet\w*|meteor\w*|galax\w*|nebula\w*|orbit\w*|rocket\w*|telescope|hubble|webb|voyager|'
                         r'astronaut\w*|satellite\w*|black holes?|eclipse\w*|supernova\w*|cosmic|universe|dark matter|light-years?)\b', re.I)


def is_space(i):
    """A space story: data.topics names "space" (cards built from 28 Nov 2026 on), else a space word in the title or topic."""
    data = i.get('data') if isinstance(i.get('data'), dict) else {}
    if isinstance(data.get('topics'), list):
        return 'space' in data['topics']
    return bool(SPACE_WORDS.search(f"{i.get('title') or ''} {data.get('topic') or ''}"))


def due_items():
    now = utcnow()
    if ITEM_ID:  # a manual run that names one video posts it now; a posted one gets its missing platforms
        items = inbox({'action': 'list', 'status': 'approved,posted', 'type': 'video', 'limit': 1000})['items']
        return [i for i in items if i['id'] == ITEM_ID and i.get('driveId') and mine(i)]
    # 1000 is the Inbox's largest page; the queue must never outgrow it, or videos past it are never posted.
    res = inbox({'action': 'list', 'status': 'approved', 'type': 'video', 'limit': 1000})
    if res.get('total', 0) > len(res['items']):
        print(f"WARNING: {res['total']} approved videos but only {len(res['items'])} read; the rest are skipped")
    items = [i for i in res['items'] if mine(i)]  # only this channel's cards; another app's video never posts here
    slot_unslotted([i for i in items if i.get('driveId')])
    # News goes out at the next run whatever its slot says: a story a day late has lost most of its reach. A card the
    # owner marked "Post next" in the Inbox (data.postNext) is due too and goes right after news, so it takes the next
    # daily time instead of an extra one; the rest of the queue moves back by one.
    due = [i for i in items if i.get('driveId') and (POST_NOW or is_news(i) or post_next(i) or when(i) is None or when(i) <= now)]
    due = sorted(due, key=lambda i: (not is_news(i), -created(i).timestamp() if is_news(i) and created(i) else 0,
                                     not post_next(i), post_next(i) or '', when(i) or now))
    return due if POST_NOW else daily_limit(due, items, now)


def stamp(v):
    """An ISO time as an aware datetime (a time without a zone counts as UTC), else None."""
    try:
        t = dt.datetime.fromisoformat(v.replace('Z', '+00:00'))
    except (AttributeError, TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def created(i):
    return stamp(i.get('createdAt'))


def posted_at(i):
    data = i.get('data') if isinstance(i.get('data'), dict) else {}
    return stamp(data.get('postedAt'))


def times_passed(now):
    """How many of the channel's daily times (IST) have passed today."""
    t = now.astimezone(IST)
    return sum(dt.datetime.combine(t.date(), dt.time.fromisoformat(hm), IST) <= t for hm in daily_times(APP))


LAST_POST = {}  # {app: when that channel last put out a video}, for late_alert


def daily_limit(due, items, now):
    """At most as many new videos a day as the channel has daily times, at most SPACE_PER_DAY of them about space (a space
    video over that waits for tomorrow), at most NEWS_PER_DAY of them news and none on the day after a news post (fresh first;
    news older than NEWS_MAX_HOURS is moved out of the queue). Other videos go out one per daily time passed
    today, since publish runs now happen at every series slot too. A video that already went out somewhere is always finished."""
    posted = [i for i in inbox({'action': 'list', 'status': 'posted', 'type': 'video', 'limit': 1000, 'order': 'newest'})['items']
              if mine(i)]
    times = [posted_at(i) for i in posted + items if posted_at(i)]
    LAST_POST[APP] = max(times) if times else None
    today = now.astimezone(IST).date()
    # Only queue posts count: a catch-up posted by hand or by a manual run (ITEM_ID, POST_NOW, or a card with no slot
    # that is not news) never uses up the day's time, so the scheduled video still goes out.
    out_today = [i for i in posted + items if posted_at(i) and posted_at(i).astimezone(IST).date() == today
                 and not (i.get('data') or {}).get('manualPost') and (is_news(i) or when(i))]
    started = [i for i in due if posted_at(i)]
    if not ITEM_ID:
        late_alert(items)
    if len(out_today) >= len(daily_times(APP)):
        print(f'{len(out_today)} posted today, the daily most; only unfinished posts go on')
        return started
    news_days = {posted_at(i).astimezone(IST).date() for i in posted + items if is_news(i) and posted_at(i)}
    # news at most every NEWS_EVERY_DAYS days, so with one post a day the evergreen queue still moves
    news_left = 0 if any(0 <= (today - d).days < NEWS_EVERY_DAYS for d in news_days) else NEWS_PER_DAY
    # How To Hero only: Anaadi's creation story would read as space words (universe, stars)
    space_left = SPACE_PER_DAY - sum(is_space(i) for i in out_today) if APP == DEFAULT_APP else len(due) + 1
    # Other videos keep to the channel's times: one per time passed today, so a late or missed run catches up at the next
    other_left = times_passed(now) - sum(not is_news(i) for i in out_today)
    keep = []
    for i in due:
        if posted_at(i):
            keep.append(i)
        elif is_space(i) and space_left <= 0:
            continue  # one space story a day: five space headlines in a week read as "another space page"
        elif is_news(i):
            if created(i) and now - created(i) > dt.timedelta(hours=NEWS_MAX_HOURS) and not (i.get('data') or {}).get('newsExpired'):
                expire_news(i)
            elif news_left > 0:
                keep.append(i)
                news_left -= 1
                space_left -= is_space(i)
        elif other_left > 0:
            keep.append(i)
            other_left -= 1
            space_left -= is_space(i)
    return keep


def expire_news(i):
    """A news video that never got a turn is out of date: take it out of the queue (status ready), saying why."""
    if DRY:
        print(f"would expire {i['id']}: older than {NEWS_MAX_HOURS} h")
        return
    try:
        fresh = inbox({'action': 'get', 'id': i['id']})['item']
        inbox({'action': 'update', 'id': i['id'], 'ifVersion': fresh['version'], 'set': {
            'status': 'ready', 'data': dict(fresh.get('data') or {}, newsExpired=True), 'note': f'Publisher: {EXPIRED} {NEWS_MAX_HOURS} hours (news posts at most every '
                                      f'{NEWS_EVERY_DAYS} days). Approve it again to post it anyway.'}})
        print(f"expired {i['id']}")
    except (RuntimeError, OSError, KeyError) as e:
        print(f"not expired {i['id']}: {e}")


def series_post_to(channel):
    """{platform: account} from "Posts to" of the Inbox channel whose name matches a serialized channel (Anaadi for
    "anaadi", The Last Signal for "thelastsignal"), or None when that channel has no Posts to (or the Inbox has no
    channelConfig): then the series config posts as it always did. A platform missing from Posts to is not posted;
    an account there wins over the series config's, an empty one keeps it (empty never means another channel's
    main account here). A cell the Inbox can't read stops this channel instead of guessing."""
    if channel not in _SERIES_POST_TO:
        try:
            channels = inbox({'action': 'channelConfig'}).get('channels', {})
        except RuntimeError as e:
            if 'unknown_action' not in str(e):
                raise
            channels = {}
        cfg = next((c for a, c in channels.items() if re.sub(r'[^a-z0-9]', '', a.lower()) == channel), None) or {}
        if cfg.get('postToError'):
            raise RuntimeError(f"Posts to for {channel} in the Inbox Channel config can't be read: {cfg['postToError']}")
        _SERIES_POST_TO[channel] = cfg.get('postTo') or None
    return _SERIES_POST_TO[channel]


_SERIES_POST_TO = {}  # {serialized channel: its Posts to, or None}, read once per run


def series_account(channel, platform, account):
    """The account a serialized channel posts to on platform, or None when its Inbox Posts to leaves the platform out."""
    if not switches.on(channel, platform, 'posting'):
        print(f'{channel} {platform}: posting is switched off in the Inbox (Platform switches); skipped')
        return None
    want = series_post_to(channel)
    if want is None:
        return account
    if platform not in want:
        return None
    return want[platform] or account


# Platforms not posted to yet and why, shown on the Inbox card. Drop one here when it goes live in post_to (or PLATFORMS).
NOT_YET = {
    'linkedin': 'Page posting not approved yet',
}


def post_to():
    """post_to_() without the platforms the owner switched off for this channel (Inbox, Platform switches)."""
    got = post_to_()
    off = [p for p in got if not switches.on(APP, p, 'posting')]
    if off:
        print(f"{APP}: posting is switched off for {', '.join(off)} in the Inbox (Platform switches); skipped")
    return {p: a for p, a in got.items() if p not in off}

def post_to_():
    """{platform: account} from the Inbox Channel config (post_to), else from PLATFORMS with the main accounts.

    PLATFORMS is used only when post_to is empty or the Inbox is too old to have channelConfig. Any other error,
    or a post_to cell the Inbox can't read, stops the run: guessing could post to the wrong account."""
    try:
        cfg = inbox({'action': 'channelConfig'}).get('channels', {}).get(APP) or {}
    except RuntimeError as e:
        if 'unknown_action' not in str(e):
            raise
        print('this Inbox has no channelConfig yet; using PLATFORMS')
        cfg = {}
    if cfg.get('postToError'):
        raise RuntimeError(f"post_to for {APP} in the Inbox Channel config can't be read: {cfg['postToError']}")
    wanted = cfg.get('postTo') or {}
    if wanted:
        print(f"posting where the Inbox says: {', '.join(p + (':' + a if a else '') for p, a in wanted.items())}")
        return wanted
    if APP != DEFAULT_APP:  # PLATFORMS are the default channel's own accounts: another channel must never post there
        print(f'{APP} has no post_to in the Inbox Channel config, so it posts nowhere')
        return {}
    return {p.strip(): '' for p in os.environ.get('PLATFORMS', 'instagram,facebook,youtube').split(',') if p.strip()}


def live_platforms():
    wanted = post_to()
    ACCOUNTS.clear()
    ACCOUNTS.update({p: a for p, a in wanted.items() if a})
    live, down = [], {}
    for p in wanted:
        try:
            social(dict({'action': 'channel', 'platform': p}, **({'account': ACCOUNTS[p]} if p in ACCOUNTS else {})))
            live.append(p)
        except RuntimeError as e:
            print(f'{p} is not connected: {e}')
            down[p] = f'channel not connected: {e}'
    return live, down


def inbox_file(item_id, path, drive_id=None):
    """Writes an Inbox item's file (or another file its data names) to path, in parts of up to 20 MB, so any size works."""
    base = {'action': 'download', 'id': item_id}
    if drive_id:
        base['driveId'] = drive_id
    with open(path, 'wb') as fh:
        start = 0
        while True:
            part = inbox(dict(base, start=start))
            fh.write(base64.b64decode(part['base64']))
            if 'end' not in part or part['end'] >= part['size'] - 1:  # an older Inbox sends the whole file at once
                return
            start = part['end'] + 1


def video_seconds(item, data, cache):
    """The video's length: from data.videoRef ("<file> | 47.3 s | ...") when the build wrote it, else from Drive's
    metadata through Social Media Publisher (no download), else measured with ffprobe."""
    m = re.search(r'\|\s*([\d.]+)\s*s\s*\|', str(data.get('videoRef') or ''))
    if m:
        return float(m.group(1))
    if 'seconds' not in cache:
        try:
            cache['seconds'] = social({'action': 'video', 'driveFileId': item['driveId']})['video']['seconds']
        except Exception as e:  # an older publisher without the video action, or Drive busy
            print(f"no length from Drive for {item['id']} ({e}); measuring it")
            cache['seconds'] = None
        if cache['seconds'] is None:
            with tempfile.TemporaryDirectory() as d:
                src = os.path.join(d, 'in.mp4')
                inbox_file(item['id'], src)
                cache['seconds'] = float(subprocess.check_output(
                    ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', src]).decode().strip())
    return cache['seconds']


def platform_file(platform, item, data, cache):
    """The Drive id this platform gets, or None when it needs its own version and has none yet. A video longer than
    the platform's maxSeconds (platforms/<name>.json) is never cut here: the video build makes a separate version
    (data.versions.<platform>) with its own hook, payoff and end card."""
    rules = RULES.get(platform) or {}
    limit, version = rules.get('maxSeconds'), (data.get('versions') or {}).get(platform)
    if item['id'].startswith('doc-'):
        return item['driveId']
    if version and rules.get('reelSeconds') and video_seconds(item, data, cache) > rules['reelSeconds']:
        return version  # a short version made for this platform beats posting the long one as a plain video
    if not limit or video_seconds(item, data, cache) <= limit:
        return item['driveId']  # the full video whenever it fits
    return version


GH_API = 'https://api.github.com'
IG_RELEASE = 'instagram-uploads'  # a release in this repository whose files are the public links Instagram fetches
IG_KEEP_DAYS = 3


def gh(method, url, data=None, content_type='application/json'):
    req = urllib.request.Request(url, data=data, method=method, headers={
        'Authorization': f"Bearer {os.environ['GITHUB_TOKEN']}", 'Accept': 'application/vnd.github+json',
        'Content-Type': content_type})
    with urllib.request.urlopen(req, timeout=300) as r:
        body = r.read()
    return json.loads(body.decode()) if body else None


def ig_release():
    repo = os.environ['GITHUB_REPOSITORY']
    try:
        return gh('GET', f'{GH_API}/repos/{repo}/releases/tags/{IG_RELEASE}')
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
    return gh('POST', f'{GH_API}/repos/{repo}/releases', json.dumps({
        'tag_name': IG_RELEASE, 'name': 'Instagram uploads', 'prerelease': True, 'make_latest': 'false',
        'body': 'Short-lived copies of videos on their way to Instagram, which fetches each one from its link here. '
                'publisher/publish.py adds and removes them.'}).encode())


def public_link(path, name, content_type='video/mp4'):
    """Puts the file on this repository's "instagram-uploads" release and returns its public link. Files older
    than IG_KEEP_DAYS are removed on the way."""
    rel = ig_release()
    old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=IG_KEEP_DAYS)
    for a in rel.get('assets') or []:
        if a['name'] == name or dt.datetime.fromisoformat(a['created_at'].replace('Z', '+00:00')) < old:
            gh('DELETE', a['url'])
    with open(path, 'rb') as fh:
        asset = gh('POST', f"https://uploads.github.com/repos/{os.environ['GITHUB_REPOSITORY']}/releases/{rel['id']}/assets?name={name}",
                   fh.read(), content_type)
    return asset['browser_download_url']


def remove_public_link(name):
    try:
        for a in ig_release().get('assets') or []:
            if a['name'] == name:
                gh('DELETE', a['url'])
    except (KeyError, OSError) as e:
        print(f'public link not removed: {e}')


COPY_BYTES = 40 * 1000 * 1000  # under the 45 MB Facebook takes a Reel in one request (social-media-publisher)


def copy_rate(src):
    """ffmpeg caps that keep the shared copy near COPY_BYTES. A busy video at crf 20 came out at 10 Mbps (Anaadi
    Lokas Ep 1, 81 MB for 62 s), which Facebook refused and Instagram failed on; the calm ones stay under the cap."""
    try:
        secs = float(subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', src],
                                    capture_output=True, text=True, check=True).stdout.strip())
    except (ValueError, subprocess.CalledProcessError):
        return []
    kbps = max(1500, min(6000, int(COPY_BYTES * 8 / 1000 / secs) - 200))  # minus audio and container
    return ['-maxrate', f'{kbps}k', '-bufsize', f'{2 * kbps}k']


def too_big(file_id, cache):
    """True when the Drive file is over COPY_BYTES (Drive's metadata through Social Media Publisher; unknown is not)."""
    if 'bytes' not in cache:
        try:
            cache['bytes'] = int(social({'action': 'video', 'driveFileId': file_id})['video'].get('size') or 0)
        except Exception as e:  # an older publisher, or Drive busy: post the file as before
            print(f'no size from Drive for {file_id} ({e})')
            cache['bytes'] = 0
    return cache['bytes'] > COPY_BYTES


def carry_copy(fresh, data):
    """The card's fresh data plus the shared copy this run made (data.igDriveId, data.igCompact)."""
    return dict(fresh, **{k: data[k] for k in ('igDriveId', 'igCompact') if data.get(k)})


def drop_stale_job(key, data):
    """A job that failed before anything went public (container, start, upload or process step) while holding a
    file from before the size cap (no data.igCompact yet) would fail again on it: cancel it, so this run starts a new
    job under the same key with a compact copy. A job that failed later, or never failed, carries on (no double post).
    Returns True when a job is still there to carry on."""
    try:
        job = social({'action': 'get', 'key': key})['job']
    except RuntimeError:
        return False
    early = re.match(r'(container|start|upload|process) step:', job.get('error') or '')  # nothing public yet
    if data.get('igCompact') or job['status'] not in ('queued', 'failed') or not early:
        return True
    try:
        if job['status'] == 'failed':
            social({'action': 'retry', 'id': job['id']})
        social({'action': 'cancel', 'id': job['id']})
    except RuntimeError as e:  # it uploaded already: let it carry on
        print(f'{key}: kept the earlier job ({e})')
        return True
    print(f"{key}: cancelled the earlier job ({job.get('error') or 'waiting'}); starting again with a smaller copy")
    return False


def drop_failed_youtube_upload(key):
    """A YouTube job that failed at the upload step holds the file it was made with (and its saved upload state), so
    retrying it repeats the same error after the card got a new video (Manojavam, 5 Dec: 'image/jpeg is not supported').
    Nothing is public yet: cancel it, so this run starts a new job under the same key from the card's current file.
    Returns True when a job is still there to carry on."""
    try:
        job = social({'action': 'get', 'key': key})['job']
    except RuntimeError:
        return False
    if job['status'] not in ('queued', 'failed') or not re.match(r'upload step:', job.get('error') or ''):
        return True
    try:
        if job['status'] == 'failed':
            social({'action': 'retry', 'id': job['id']})
        social({'action': 'cancel', 'id': job['id']})
    except RuntimeError as e:  # it carried on meanwhile
        print(f'{key}: kept the earlier job ({e})')
        return True
    print(f"{key}: cancelled the earlier YouTube job ({job.get('error')}); starting again from the card's file")
    return False


def instagram_video(item, data):
    """What Instagram gets: a public link to a copy of the video, which Instagram fetches itself, and the same copy
    in Drive as the fallback (data.igDriveId, made once). Sending the file to Meta's upload host instead was refused
    about two times in three, with any encoding (platforms/instagram.json). The copy is a plain libx264 re-encode
    with the index at the front (faststart), so it plays from a link."""
    name = f"{item['id']}-instagram.mp4"
    with tempfile.TemporaryDirectory() as d:
        src, out = os.path.join(d, 'in.mp4'), os.path.join(d, 'ig.mp4')
        inbox_file(item['id'], src)
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', src, '-c:v', 'libx264', '-preset', 'fast', '-crf', '20',
                        *copy_rate(src), '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '128k', '-movflags', '+faststart', out],
                       check=True)
        if not data.get('igDriveId') or not data.get('igCompact'):  # a copy made before the size cap is remade
            session = inbox({'action': 'uploadUrl', 'id': item['id'], 'name': name,
                             'size': os.path.getsize(out), 'replaceExisting': True})
            with open(out, 'rb') as fh:
                req = urllib.request.Request(session['uploadUrl'], data=fh.read(), method='PUT',
                                             headers={'Content-Type': 'video/mp4'})
            with urllib.request.urlopen(req, timeout=300) as r:
                data['igDriveId'] = json.loads(r.read().decode())['id']
            data['igCompact'] = True
        video = {'driveFileId': data['igDriveId']}
        try:
            video['url'] = public_link(out, name)
            print(f"instagram fetches its copy from {video['url']}")
        except (KeyError, OSError) as e:  # no GITHUB_TOKEN (a run outside Actions) or GitHub is down
            print(f'no public link for instagram ({e}); it gets the Drive file')
    return video


def facebook_video(item, data, cache, key, file_id):
    """What Facebook gets: the Drive file, plus the public link when it is longer than a Reel (Facebook then posts
    it as a normal Page video and fetches it from the link)."""
    video = {'driveFileId': file_id}
    if file_id == item['driveId'] and video_seconds(item, data, cache) <= RULES['facebook']['reelSeconds']:
        if not job_exists(key) and too_big(file_id, cache):
            video['driveFileId'] = shared_video(item, data, cache)['driveFileId']  # Facebook takes 45 MB in one go
    elif file_id == item['driveId']:
        video['url'] = (f"https://github.com/{os.environ.get('GITHUB_REPOSITORY', 'x/x')}/releases/download/{IG_RELEASE}/{item['id']}-instagram.mp4"
                        if job_exists(key) else shared_video(item, data, cache).get('url'))
        if not video['url']:
            raise ValueError('no public link for a long Facebook video (needs GITHUB_TOKEN)')
    return video


def shared_video(item, data, cache):
    """instagram_video, made once per run: Instagram and Threads fetch the same public copy."""
    if 'shared' not in cache:
        cache['shared'] = instagram_video(item, data)
    return cache['shared']


def instagram_cover(item, data):
    """A public link to the video's thumbnail (data.thumb, a Drive file the build made with pipeline2/thumb.mjs) for
    Instagram's cover_url, or None. The release sweep removes it after IG_KEEP_DAYS."""
    if not data.get('thumb') or not os.environ.get('GITHUB_TOKEN'):
        return None
    try:
        got = inbox({'action': 'download', 'id': item['id'], 'driveId': data['thumb']})
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, 'cover.jpg')
            with open(path, 'wb') as fh:
                fh.write(base64.b64decode(got['base64']))
            return public_link(path, f"{item['id']}-cover.jpg", 'image/jpeg')
    except (KeyError, OSError, RuntimeError) as e:  # no cover is better than no post
        print(f'no instagram cover ({e})')
        return None


def job_exists(key):
    try:
        return bool(social({'action': 'get', 'key': key})['job'])
    except RuntimeError:
        return False


def fallback_text(item, data):
    """Public text for a card that has no caption of its own. Built from the title and the card's hook/aha lines,
    never from the card's summary or note, which are internal."""
    lines = [str(data.get(k) or '').strip() for k in ('hook', 'aha')]
    # a card asking for a comment or a share keeps that as its one ask
    follow = '' if data.get('commentAsk') or data.get('shareAsk') else CHANNELS[APP].get('follow') or ''
    return '\n'.join([(item.get('title') or '').strip()] + [l for l in lines if l] + ([follow] if follow else [])).strip()


PLATFORMS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'platforms')


def limit(platform, name):
    """A text limit from platforms/<platform>.json (the numbers Social Media Publisher enforces)."""
    return json.load(open(os.path.join(PLATFORMS_DIR, f'{platform}.json')))[name]


def fit(text, most, what, unit='chars'):
    """Last resort for text a build wrote too long: cut at the last line break that fits, and say so.
    YouTube counts descriptions in UTF-8 bytes (Telugu takes 3 a letter), so unit='bytes' measures those."""
    # 'chars' counts as Social Media Publisher does (JavaScript length: an emoji is 2), so a cut text always passes;
    # 'threads' counts as Threads does (an emoji is its UTF-8 bytes)
    size = {'bytes': lambda t: len(t.encode()), 'threads': threads_len}.get(unit, lambda t: len(t.encode('utf-16-le')) // 2)
    if size(text) <= most:
        return text
    cut = text
    while size(cut) > most:
        cut = cut[:cut.rfind('\n')] if '\n' in cut else cut[:-1]
    print(f"WARNING: {what} was {size(text)} {unit}, over the limit of {most}; cut to {size(cut)}. Fix the build's text.")
    return cut.rstrip()


def cross_link(description, line):
    """Adds a channel's crossLink line (a pointer to its sister channel) to a YouTube description when it is not
    there yet and still fits; a description that is already full stays as it is."""
    if not line or line in description:
        return description
    out = f"{description}\n\n{line}" if description else line
    return out if len(out.encode()) <= limit('youtube', 'descriptionMaxBytes') else description


def threads_len(t):
    """Threads' length: an emoji counts as its UTF-8 bytes, every other character as one (as Social Media Publisher counts)."""
    # The same ranges as THREADS_EMOJI in Social Media Publisher's src/threads.js
    ranges = ((0x1F000, 0x1FAFF), (0x2190, 0x21FF), (0x2300, 0x23FF), (0x2600, 0x27BF), (0x2900, 0x297F), (0x2B00, 0x2BFF))
    single = (0x203C, 0x2049, 0x2122, 0x2139, 0x20E3, 0x3030, 0x303D, 0x3297, 0x3299, 0xFE0F, 0x200D)
    emoji = lambda c: c in single or any(lo <= c <= hi for lo, hi in ranges)
    return sum(len(ch.encode()) if emoji(ord(ch)) else 1 for ch in t)


def cap_hashtags(text, most, what):
    """Keeps the first `most` hashtags and drops the rest (Instagram refuses more than 5 since Dec 2025)."""
    tags = re.findall(r'(?<!\S)#[^\s#]+', text)
    if len(tags) <= most:
        return text
    drop = set(range(most, len(tags)))
    n = [-1]
    def keep(m):
        n[0] += 1
        return '' if n[0] in drop else m.group(0)
    out = re.sub(r'[ \t]*(?<!\S)#[^\s#]+', keep, text).rstrip()
    print(f"WARNING: {what} had {len(tags)} hashtags, over the limit of {most}; kept the first {most}. Fix the build's text.")
    return out


def first_comment(platform, data):
    """The channel's own first comment under the post: the card's data.pin question. None when there is none, or on
    Instagram when it holds a hashtag (Social Media Publisher refuses the whole post then, by the same test:
    Instagram counts those with the caption toward its limit of 5)."""
    pin = (data.get('pin') or '').strip() if isinstance(data.get('pin'), str) else ''
    if not pin or (platform == 'instagram' and re.search(r'(?<!\S)#[^\s#]+', pin)):
        return None
    return fit(pin, 2000, f'{platform} first comment')


def playlist_for(item, data):
    """The YouTube playlist a video joins: the card's data.playlist, else the channel's playlist for its kind
    (channels.json youtube.playlists: {"news": ..., "default": ...}). None for a channel without playlists."""
    lists = (CHANNELS[APP].get('youtube') or {}).get('playlists') or {}
    if isinstance(data.get('playlist'), str) and data['playlist'].strip():
        return data['playlist'].strip()
    return lists.get('news' if is_news(item) else data.get('kind')) or lists.get('default')


def post_for(platform, item, data, cache):
    # data.meta.<platform> (written by the build from platforms/<platform>.json "metadata") wins over the shared yt/ig text
    meta = ((data.get('meta') or {}).get(platform) or {}) if isinstance(data.get('meta'), dict) else {}
    title = (meta.get('title') or data.get('yt') or item.get('title') or '').strip()
    caption = (meta.get('text') or data.get('ig') or fallback_text(item, data)).strip()
    file_id = platform_file(platform, item, data, cache)
    key = f"{item['id']}-{platform}" + ('-version' if file_id != item['driveId'] else '')  # its own job
    if ACCOUNTS.get(platform):  # another account is another post: never reuse the main channel's job
        key += f"-{ACCOUNTS[platform]}"
    video = {'driveFileId': file_id}
    if platform == 'instagram' and file_id == item['driveId']:
        key = f"{item['id']}-instagram-link" + (f"-{ACCOUNTS['instagram']}" if ACCOUNTS.get('instagram') else '')
        if not job_exists(key):  # a job from an earlier run carries on with the video it has
            video = shared_video(item, data, cache)
    if platform == 'instagram':
        caption = fit(cap_hashtags(caption, limit('instagram', 'hashtagsMax'), f"{item['id']} Instagram caption"),
                      limit('instagram', 'captionMax'), f"{item['id']} Instagram caption")
        post = {'platform': platform, 'key': key, 'video': video, 'caption': caption}
        cover = None if job_exists(key) else instagram_cover(item, data)
        if cover:
            post['coverUrl'] = cover
        if first_comment(platform, data):  # a refused comment is only a warning on the job
            post['firstComment'] = first_comment(platform, data)
        if CHANNELS[APP].get('collaborators'):  # Collab invites to our sister account (it accepts in the app)
            post['collaborators'] = CHANNELS[APP]['collaborators']
        return post
    if platform == 'facebook':
        video = facebook_video(item, data, cache, key, file_id)
        post = {'platform': platform, 'key': key, 'video': video, 'title': fit(title.replace('#shorts', '').strip(), limit('facebook', 'titleMax'), f"{item['id']} Facebook title"),
                'description': fit(caption, limit('facebook', 'captionMax'), f"{item['id']} Facebook description")}
        if data.get('thumb'):  # the Reel's cover; a refused one is only a warning on the job
            post['thumbnail'] = {'driveFileId': data['thumb']}
        return post
    if platform == 'threads':
        if file_id != item['driveId']:
            raise ValueError('Threads takes only the full video, from the public link')
        # A job from an earlier run carries on with its own video; the link here only has to pass the check.
        link = (f"https://github.com/{os.environ.get('GITHUB_REPOSITORY', 'x/x')}/releases/download/{IG_RELEASE}/{item['id']}-instagram.mp4"
                if job_exists(key) else shared_video(item, data, cache).get('url'))
        if not link:
            raise ValueError('no public link for Threads (needs GITHUB_TOKEN)')
        what = f"{item['id']} Threads text"
        text = fit(cap_hashtags(caption, limit('threads', 'hashtagsMax'), what), limit('threads', 'captionMax'), what, 'threads')
        return {'platform': platform, 'key': key, 'video': {'url': link}, 'text': text}
    if platform == 'linkedin':
        text = '\n'.join(l for l in caption.splitlines() if not l.startswith('Follow @'))
        return {'platform': platform, 'key': key, 'video': video, 'text': text[:3000]}
    if platform == 'youtube':
        yt = CHANNELS[APP].get('youtube') or {}
        post = {'platform': platform, 'key': key, 'video': video, 'title': fit(title, limit('youtube', 'titleMax'), f"{item['id']} YouTube title"),
                'description': cross_link(fit(caption, limit('youtube', 'descriptionMaxBytes'), f"{item['id']} YouTube description", 'bytes'),
                                          yt.get('crossLink')),
                'privacy': 'public', 'categoryId': yt.get('categoryId', 28), 'madeForKids': bool(yt.get('madeForKids', False))}
        for k in ('tags', 'language'):  # optional per-channel defaults, e.g. Chinni Slokalu's tags and Telugu audio
            if yt.get(k):
                post[k] = yt[k]
        if data.get('thumb'):  # custom thumbnail (pipeline2/thumb.mjs); a refused one is only a warning on the job
            post['thumbnail'] = {'driveFileId': data['thumb']}
        if first_comment(platform, data):  # the video goes up public, so it can take a comment at once
            post['firstComment'] = first_comment(platform, data)
        if playlist_for(item, data):  # Social Media Publisher makes it on first use; a failure is only a warning
            post['playlists'] = [playlist_for(item, data)]
        return post
    raise ValueError(platform)


def video_links(item, data):
    """{label: url} for the Inbox card: the main video, each platform version (data.versions.<platform>) and the thumbnail."""
    links = {'Main': item['link']} if item.get('link') else {}
    for p, file_id in sorted((data.get('versions') or {}).items()):
        links[p.capitalize()] = f'https://drive.google.com/file/d/{file_id}/view'
    if data.get('thumb'):
        links['Thumbnail'] = f"https://drive.google.com/file/d/{data['thumb']}/view"
    return links


def sync_links():
    """Writes data.links on every pending or approved video whose links are missing or out of date."""
    for item in inbox({'action': 'list', 'status': 'pending,approved', 'type': 'video', 'limit': 1000})['items']:
        data = item['data'] if isinstance(item.get('data'), dict) else {}
        links = video_links(item, data)
        if len(links) < 2 or data.get('links') == links:
            continue  # one link is the item's own Open button already
        print(f"links for {item['id']}: {', '.join(links)}")
        if not DRY:
            inbox({'action': 'update', 'id': item['id'], 'ifVersion': item['version'], 'set': {'data': dict(data, links=links)}})

def series_name(item):
    """The serialized channel an item belongs to (platforms/youtube.json "channels"), or None for How To Hero and for
    a card the owner posts by hand (data.handPost), which no series, special or lane may take."""
    data = item.get('data') if isinstance(item.get('data'), dict) else {}
    name = str(data.get('channel') or '').strip().lower()
    return name if name in SERIES and not hand_post(item) else None


def series_groups(name):
    """The groups (sub-series) of a serialized channel: its main one ("group") plus any in "groups"."""
    cfg = SERIES[name]
    return [cfg.get('group', '')] + list(cfg.get('groups', {}))


def group_of(item, name):
    """An item's group key: data.group, or the channel's main group when it has none. None for an unknown group."""
    cfg = SERIES[name]
    g = str((item.get('data') or {}).get('group') or cfg.get('group', '')).strip().lower()
    return g if g in series_groups(name) else None


def episode_of(item):
    try:
        return int((item.get('data') or {}).get('episode'))
    except (TypeError, ValueError):
        return None


def run_series(name, group=''):
    """Uploads the next episode of one group of a serialized channel, scheduled on YouTube.
    Each group numbers its own episodes and has its own time, pace and playlist. Returns 1 on a failed upload."""
    cfg = {k: v for k, v in SERIES[name].items() if k != 'groups'}
    if group != cfg.get('group', ''):
        cfg.update(SERIES[name]['groups'][group])
        name = f'{name}/{group}'
    channel = name.split('/')[0]
    account = series_account(channel, 'youtube', cfg['account'])
    if account is None:
        print(f'{name}: YouTube is not in its Posts to in the Inbox, so nothing is uploaded')
        return 0
    cfg['account'] = account
    every = [i for i in inbox({'action': 'list', 'status': 'approved,posted', 'type': 'video', 'limit': 1000})['items']
             if series_name(i) == channel]
    if group == SERIES[channel].get('group', ''):  # once per channel: a mistyped data.group would never post
        for i in every:
            if i['status'] == 'approved' and group_of(i, channel) is None and not DRY and not (i.get('data') or {}).get('youtubeAt'):
                alert(f"alert-{i['id']}-group", f"{channel}: unknown group on \"{i.get('title')}\"",
                      f"data.group is \"{i['data'].get('group')}\"; use one of {', '.join(series_groups(channel))}. It will not post until fixed.", i)
    items = [i for i in every if group_of(i, channel) == group and episode_of(i)]
    last_ep = cfg['after']['episode']
    last_at = dt.datetime.fromisoformat(cfg['after']['publishAt'])
    for i in items:
        at = (i.get('data') or {}).get('publishAt')
        if i['status'] == 'posted' and at and episode_of(i) > last_ep:
            last_ep, last_at = episode_of(i), dt.datetime.fromisoformat(at)
    nxt = [i for i in items if i['status'] == 'approved' and episode_of(i) == last_ep + 1 and i.get('driveId')]
    if not nxt:
        print(f'{name}: episode {last_ep + 1} is not approved yet; later episodes wait for it')
        return 0
    item = nxt[0]
    data = dict(item['data'])
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    hh, mm = map(int, cfg['timeIST'].split(':'))
    at = (last_at.astimezone(ist) + dt.timedelta(days=cfg['everyDays'])).replace(hour=hh, minute=mm, second=0, microsecond=0)
    soon = utcnow().astimezone(ist) + dt.timedelta(hours=1)
    while at < soon:  # YouTube needs a future time; a gap in the bank pushes the next episode on
        at += dt.timedelta(days=cfg['everyDays'])
    meta = (data.get('meta') or {}).get('youtube') or {}
    post = {'action': 'publish', 'platform': 'youtube', 'account': cfg['account'], 'key': f"{item['id']}-youtube",
            'video': {'driveFileId': item['driveId']},
            'title': fit(meta.get('title') or item.get('title') or '', limit('youtube', 'titleMax'), f"{item['id']} YouTube title"),
            'description': cross_link(fit(meta.get('text') or fallback_text(item, data), limit('youtube', 'descriptionMaxBytes'),
                                          f"{item['id']} YouTube description", 'bytes'), cfg.get('crossLink')),
            'privacy': 'private', 'publishAt': at.isoformat(), 'categoryId': cfg['categoryId'],
            'language': cfg['language'], 'aiGenerated': cfg['aiGenerated'], 'madeForKids': False}
    if data.get('thumb'):
        post['thumbnail'] = {'driveFileId': data['thumb']}
    if cfg.get('playlist'):  # Social Media Publisher makes it on first use; a failure is only a warning
        post['playlists'] = [cfg['playlist']]
    print(f"{name}: uploading episode {episode_of(item)} ({item['id']}), goes live {at.isoformat()}")
    if DRY:
        return 0
    drop_failed_youtube_upload(post['key'])
    job = social(post)['job']
    deadline = time.time() + WAIT_SECONDS
    while job['status'] in ('queued', 'running') and time.time() < deadline:
        time.sleep(20)
        job = social({'action': 'get', 'id': job['id']})['job']
    fresh = inbox({'action': 'get', 'id': item['id']})['item']
    if job['status'] == 'done':
        url = (job.get('result') or {}).get('url')
        at = dt.datetime.fromisoformat(str((job.get('result') or {}).get('publishAt') or at.isoformat()).replace('Z', '+00:00')).astimezone(ist)
        posted = dict(data.get('posted') or {}, youtube=url)
        inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'], 'set': {
            'status': 'posted', 'data': dict(data, posted=posted, publishAt=at.isoformat(), postedAt=at.isoformat(),
                                             postedTimes=dict(data.get('postedTimes') or {}, youtube=at.isoformat()))}})
        print(f'{name}: scheduled {url}')
        return 0
    fails = int(data.get('publishFails', 0)) + 1 if job['status'] == 'failed' else int(data.get('publishFails', 0))
    inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'], 'set': {
        'data': dict(data, publishFails=fails), 'note': f"Publisher: YouTube {job['status']}: {job.get('error') or 'still running'}"}})
    if fails >= MAX_RUNS:
        alert(f"alert-{item['id']}-youtube-{fails}", f"{name}: episode {episode_of(item)} will not upload",
              f"YouTube failed {fails} runs in a row: {job.get('error')}. Later episodes wait until it goes out.", item)
    if job['status'] == 'failed' and job.get('id'):
        social({'action': 'retry', 'id': job['id']})  # the next run picks the same job up again
    return 1 if job['status'] == 'failed' else 0


def planned_youtube_pick(items):
    """Approved one-off specials of a serialized channel, earliest first: a card with data.youtubeAt whose data.group
    is one no series of its channel has (group_of None), so run_series, run_ig_series and the lanes never take it,
    and that is not on YouTube yet."""
    return sorted([i for i in items if i.get('driveId') and series_name(i) and stamp(i['data'].get('youtubeAt'))
                   and group_of(i, series_name(i)) is None and int(i['data'].get('publishFails') or 0) < MAX_RUNS
                   and not (i['data'].get('posted') or {}).get('youtube')], key=lambda i: stamp(i['data']['youtubeAt']))


def run_planned_youtube(now=None):
    """Uploads one approved one-off special (e.g. a long-form) per run to its channel's YouTube account (its Inbox
    Posts to, as for the series), scheduled with YouTube's own publish time data.youtubeAt and the channel's upload
    settings from platforms/youtube.json. An upload already started is only followed up. A time already too close is
    not posted: the card gets a note. Returns 1 on a failed upload."""
    now = now or utcnow()
    for item in planned_youtube_pick(inbox({'action': 'list', 'status': 'approved', 'type': 'video', 'limit': 1000})['items']):
        data, channel, key = dict(item['data']), series_name(item), f"{item['id']}-youtube"
        cfg = SERIES[channel]
        account = series_account(channel, 'youtube', cfg['account'])
        if account is None:
            print(f"{item['id']}: YouTube is not in {channel}'s Posts to in the Inbox, so it is not posted")
            continue
        at = stamp(data['youtubeAt'])
        started = job_exists(key) and (DRY or drop_failed_youtube_upload(key))  # a job from an earlier run keeps its own time: only follow it up
        if not started and at < now + dt.timedelta(hours=1):  # YouTube needs a future time, also after a long upload
            print(f"{item['id']}: youtubeAt {data['youtubeAt']} has passed; not posted")
            if not DRY and 'youtubeAt' not in (item.get('note') or ''):
                inbox({'action': 'update', 'id': item['id'], 'ifVersion': item['version'],
                       'set': {'note': 'Publisher: its YouTube time (data.youtubeAt) has passed; set a new one'}})
            continue
        meta = (data.get('meta') or {}).get('youtube') or {}
        post = {'action': 'publish', 'platform': 'youtube', 'account': account, 'key': key,
                'video': {'driveFileId': item['driveId']},
                'title': fit(meta.get('title') or item.get('title') or '', limit('youtube', 'titleMax'), f"{item['id']} YouTube title"),
                'description': cross_link(fit(meta.get('text') or fallback_text(item, data), limit('youtube', 'descriptionMaxBytes'),
                                              f"{item['id']} YouTube description", 'bytes'), cfg.get('crossLink')),
                'privacy': 'private', 'publishAt': at.isoformat(), 'categoryId': cfg['categoryId'],
                'language': cfg['language'], 'aiGenerated': cfg['aiGenerated'], 'madeForKids': False}
        if data.get('thumb'):
            post['thumbnail'] = {'driveFileId': data['thumb']}
        if isinstance(data.get('playlist'), str) and data['playlist'].strip():
            post['playlists'] = [data['playlist'].strip()]
        print(f"planned: uploading {item['id']}, goes live {at.isoformat()}")
        if DRY:
            return 0
        job = social(post)['job']
        deadline = time.time() + IG_SERIES_WAIT  # the same key picks the job up again next run
        while job['status'] in ('queued', 'running') and time.time() < deadline:
            time.sleep(20)
            job = social({'action': 'get', 'id': job['id']})['job']
        fresh = inbox({'action': 'get', 'id': item['id']})['item']
        if job['status'] == 'done':
            res = job.get('result') or {}
            at = stamp(res.get('publishAt')) or at
            cur = dict(fresh.get('data') or {})  # edits made during the upload are kept
            posted = dict(cur.get('posted') or {}, youtube=res.get('url'))
            inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'], 'set': {
                'status': 'posted', 'data': dict(cur, posted=posted, publishAt=at.isoformat(), postedAt=at.isoformat(),
                                                 postedTimes=dict(cur.get('postedTimes') or {}, youtube=at.isoformat()))}})
            print(f"planned: scheduled {res.get('url')}")
            return 0
        cur = dict(fresh.get('data') or {})
        fails = int(cur.get('publishFails') or 0) + (job['status'] == 'failed')  # MAX_RUNS fails: alerted, then skipped
        inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'], 'set': {
            'data': dict(cur, publishFails=fails), 'note': f"Publisher: YouTube {job['status']}: {job.get('error') or 'still running'}"}})
        if fails >= MAX_RUNS:
            alert(f"alert-{item['id']}-youtube-{fails}", f"{channel}: \"{item.get('title')}\" will not upload",
                  f"YouTube failed {fails} runs in a row: {job.get('error')}.", item)
        if job['status'] == 'failed' and job.get('id'):
            social({'action': 'retry', 'id': job['id']})  # the next run picks the same job up again
        return 1 if job['status'] == 'failed' else 0
    return 0


IG_SERIES_WAIT = 5 * 60  # keeps the whole run inside the workflow's 60 minutes
IG_SERIES = {k: v for k, v in RULES.get('instagram', {}).get('channels', {}).items() if not k.startswith('_')}


def ig_series_caption(item, data, cfg):
    """An episode's Instagram caption: data.meta.instagram.text, else its YouTube title and description, then the
    channel's follow line (unless the caption already asks for the follow, e.g. "Follow for Part 7"). Hashtags beyond Instagram's limit are cut (with a warning), never the story."""
    meta = (data.get('meta') or {}) if isinstance(data.get('meta'), dict) else {}
    ig, yt = meta.get('instagram') or {}, meta.get('youtube') or {}
    if ig.get('text'):
        text = ig['text'].strip()
    else:
        title = re.sub(r'\s*#shorts\b', '', yt.get('title') or item.get('title') or '', flags=re.I).strip()
        body = '\n'.join(l for l in (yt.get('text') or '').splitlines() if 'http' not in l)  # links don't open on Instagram
        text = '\n\n'.join(t for t in (title, body.strip()) if t)
    # one ask per post: a caption with its own follow line, a Part asking for a comment (data.commentAsk) or a post asking
    # to be shared (data.shareAsk, e.g. the "send this to someone" bhakti Reels) keeps its own ask
    if cfg.get('follow') and 'follow' not in text.lower() and not data.get('commentAsk') and not data.get('shareAsk'):
        text += '\n\n' + cfg['follow']
    what = f"{item['id']} Instagram caption"
    return fit(cap_hashtags(text, limit('instagram', 'hashtagsMax'), what), limit('instagram', 'captionMax'), what)


def ig_series_due(posts, cfg, now):
    """True when a new Instagram post is due: the latest of the channel's timesIST that has passed is later than
    its last Instagram post (posts: the datetimes of earlier ones)."""
    ist_now = now.astimezone(IST)
    slots = [dt.datetime.combine(ist_now.date() - dt.timedelta(days=d), dt.time.fromisoformat(t), IST)
             for d in (0, 1) for t in cfg['timesIST']]
    slot = max(s for s in slots if s <= ist_now)
    return not posts or max(posts) < slot


def ig_series_ready(item, now):
    d = item.get('data') or {}
    return bool(item.get('driveId') and d.get('publishAt') and dt.datetime.fromisoformat(d['publishAt']) <= now)


def ig_series_next(items, now, name, skip=()):
    """The episode Instagram posts next. Each group numbers its own episodes, so each group's head is its lowest
    episode not on Instagram yet, ready or not: a group never skips ahead, even after a failure. Of the heads that
    are live on YouTube, the earliest goes first. Returns it (or a waiting head, or None) and every ready episode."""
    left = [i for i in items if not (((i.get('data') or {}).get('posted') or {}).get('instagram'))
            and group_of(i, name) is not None and group_of(i, name) not in skip]
    if not left:
        return None, []
    far = dt.datetime.max.replace(tzinfo=dt.timezone.utc)
    at = lambda i: dt.datetime.fromisoformat(i['data']['publishAt']) if (i.get('data') or {}).get('publishAt') else far
    heads = {}
    for i in left:
        g, k = group_of(i, name), (episode_of(i) if episode_of(i) is not None else 10 ** 9, at(i))
        if g not in heads or k < heads[g][0]:
            heads[g] = (k, i)
    heads = [i for _, i in heads.values()]
    ready = [i for i in heads if ig_series_ready(i, now)]
    return min(ready or heads, key=at), [i for i in left if ig_series_ready(i, now)]


def run_ig_series(name):
    """Posts the oldest episode of a serialized channel that is live on YouTube but not yet on Instagram, when one of
    the channel's Instagram times has passed since its last Instagram post. Returns 1 on a failed post."""
    cfg = dict(IG_SERIES[name])
    account = series_account(name, 'instagram', cfg['account'])
    if account is None:
        print(f'{name} instagram: Instagram is not in its Posts to in the Inbox, so nothing is posted')
        return 0
    cfg['account'] = account
    now = utcnow()
    every = [i for i in inbox({'action': 'list', 'status': 'posted', 'type': 'video', 'limit': 1000})['items']
             if series_name(i) == name]
    done = [dt.datetime.fromisoformat(i['data']['igPostedAt']) for i in every if (i.get('data') or {}).get('igPostedAt')
            and group_of(i, name) is not None]  # a one-off special's post never uses up a series slot
    try:  # pilot series post to YouTube only until the owner promotes them
        skip = pipelines.pilot_groups(pipelines.patch_plan(lanes.load()), name)
    except Exception as e:
        print(f'{name} instagram: roles not read ({e}); posting every group')
        skip = set()
    item, live = ig_series_next(every, now, name, skip)
    if not item:
        print(f'{name} instagram: nothing new on YouTube to post')
        return 0
    if not ig_series_ready(item, now):  # strict order: a later episode never goes out before this one
        print(f"{name} instagram: next episodes are not live on YouTube yet (first: {item['id']}); later ones wait")
        return 0
    if not ig_series_due(done, cfg, now):
        print(f"{name} instagram: next is {item['id']}, waiting for the next of {', '.join(cfg['timesIST'])} IST")
        return 0
    try:
        social({'action': 'channel', 'platform': 'instagram', 'account': cfg['account']})
    except RuntimeError as e:  # not connected yet is a setup step, not a failed run
        print(f"{name} instagram: account {cfg['account']} not usable ({e}); {len(live)} episodes wait")
        return 0
    print(f"{name} instagram: posting {item['id']} to account {cfg['account']}; {len(live) - 1} more waiting")
    return ig_series_post(name, item, cfg, now, f"episode {episode_of(item)}", 'Later episodes wait until it goes out.')


def ig_series_post(name, item, cfg, now, what, waits=''):
    """Posts one item of a serialized channel to its Instagram account cfg['account'] and records it on the card
    (posted.instagram, igPostedAt), or counts a failure (igFails, an alert after MAX_RUNS). 1 on a failed post."""
    data = dict(item['data'])
    key = f"{item['id']}-instagram-link-{cfg['account']}"
    if DRY:
        print(ig_series_caption(item, data, cfg))
        return 0
    post = {'action': 'publish', 'platform': 'instagram', 'account': cfg['account'], 'key': key,
            'caption': ig_series_caption(item, data, cfg)}
    if cfg.get('collaborators'):  # Collab invites to our sister account (it accepts in the app)
        post['collaborators'] = cfg['collaborators']
    if drop_stale_job(key, data):  # a job from an earlier run carries on with the video it has
        post['video'] = {'driveFileId': data.get('igDriveId') or item['driveId']}
    else:
        post['video'] = instagram_video(item, data)
        cover = instagram_cover(item, data)
        if cover:
            post['coverUrl'] = cover
    job = social(post)['job']
    deadline = time.time() + IG_SERIES_WAIT  # a job still running is picked up by the next run, under the same key
    while job['status'] in ('queued', 'running') and time.time() < deadline:
        time.sleep(20)
        job = social({'action': 'get', 'id': job['id']})['job']
    fresh = inbox({'action': 'get', 'id': item['id']})['item']
    data = carry_copy(fresh['data'], data)
    if job['status'] == 'done':
        remove_public_link(f"{item['id']}-instagram.mp4")
        url = (job.get('result') or {}).get('url')
        inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'], 'set': {
            'data': dict(data, posted=dict(data.get('posted') or {}, instagram=url), igPostedAt=now.isoformat(),
                                postedIds=dict(data.get('postedIds') or {}, instagram=post_id(job)),
                                postedAccounts=dict(data.get('postedAccounts') or {}, instagram=cfg['account']),
                                postedTimes=dict(data.get('postedTimes') or {}, instagram=now.isoformat()))}})
        print(f'{name} instagram: posted {url}')
        return 0
    fails = int(data.get('igFails', 0)) + (job['status'] == 'failed')
    inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'], 'set': {
        'data': dict(data, igFails=fails), 'note': f"Publisher: Instagram {job['status']}: {job.get('error') or 'still running'}"}})
    if fails >= MAX_RUNS:
        alert(f"alert-{item['id']}-instagram-{fails}", f"{name}: {what} will not post on Instagram",
              f"Instagram failed {fails} runs in a row: {job.get('error')}. {waits}".strip(), item)
    if job['status'] == 'failed' and job.get('id'):
        social({'action': 'retry', 'id': job['id']})
    return 1 if job['status'] == 'failed' else 0


def planned_instagram_pick(items, now):
    """One-off specials (see planned_youtube_pick) that run_planned_youtube scheduled, live on YouTube now and not on
    Instagram yet, earliest first: a one-off follows its channel's order, YouTube first, then Instagram. Only Shorts
    (#shorts in the YouTube title): a long-form stays on YouTube, as the bhakti long videos do."""
    def ok(i):
        d, name = i.get('data') or {}, series_name(i)
        yt = ((d.get('meta') or {}).get('youtube') or {}) if isinstance(d.get('meta'), dict) else {}
        return (name in IG_SERIES and group_of(i, name) is None and stamp(d.get('youtubeAt'))
                and re.search(r'#shorts\b', yt.get('title') or i.get('title') or '', re.I)
                and (d.get('posted') or {}).get('youtube') and not (d.get('posted') or {}).get('instagram')
                and ig_series_ready(i, now) and int(d.get('igFails') or 0) < MAX_RUNS)
    return sorted(filter(ok, items), key=lambda i: stamp(i['data']['publishAt']))


def run_planned_instagram(now=None):
    """Posts one one-off special to its channel's Instagram account (Posts to in the Inbox, else platforms/instagram.json)
    once it is live on YouTube. It does not wait for the series' Instagram times and holds no episode back. 1 on a failure."""
    now = now or utcnow()
    for item in planned_instagram_pick(inbox({'action': 'list', 'status': 'posted', 'type': 'video', 'limit': 1000})['items'], now):
        name = series_name(item)
        cfg = dict(IG_SERIES[name])
        cfg['account'] = series_account(name, 'instagram', cfg['account'])
        if cfg['account'] is None:
            print(f"{item['id']}: Instagram is not in {name}'s Posts to in the Inbox, so it is not posted")
            continue
        try:
            social({'action': 'channel', 'platform': 'instagram', 'account': cfg['account']})
        except RuntimeError as e:  # not connected yet is a setup step, not a failed run
            print(f"planned instagram: account {cfg['account']} not usable ({e}); {item['id']} waits")
            return 0
        print(f"planned instagram: posting {item['id']} to account {cfg['account']}")
        return ig_series_post(name, item, cfg, now, f'"{item.get("title")}"')
    return 0


ENGINE_PLATFORMS = ('facebook', 'threads')  # lanes the series engine posts itself (the switch-over, stage 1)
ENGINE_WAIT = 4 * 60  # per post; a job still running is picked up by the next run under the same key


def engine_text(platform, item, data):
    """An episode's Facebook or Threads text: its Instagram caption (ig_series_caption), fitted to this platform."""
    cfg = IG_SERIES.get(str(data.get('channel') or '').strip().lower()) or {}
    text, what = ig_series_caption(item, data, cfg), f"{item['id']} {platform} text"
    if platform == 'threads':
        return fit(cap_hashtags(text, limit('threads', 'hashtagsMax'), what), limit('threads', 'captionMax'), what, 'threads')
    return fit(text, limit(platform, 'captionMax'), what)


def engine_post(platform, account, item, data, cache):
    """The publish body for one engine lane, or raises ValueError when this platform can't take the video."""
    key = f"{item['id']}-{platform}-{account or 'main'}"
    post = {'action': 'publish', 'platform': platform, 'key': key}
    if account:
        post['account'] = account
    if platform_file(platform, item, data, cache) != item['driveId']:
        raise ValueError(f"the engine posts only the full video, and {platform} needs its own version of this one")
    if platform == 'facebook':
        if video_seconds(item, data, cache) <= RULES['facebook']['reelSeconds'] and \
                too_big(item['driveId'], cache):
            # A Reel too big for one request: its earlier job holds the full file. data.igCompact says only that
            # Instagram's copy is small, so it must not keep this job (Lokas Ep 1 failed on Facebook 3 runs, 1 Dec).
            drop_stale_job(key, dict(data, igCompact=False))
        yt = ((data.get('meta') or {}).get('youtube') or {}) if isinstance(data.get('meta'), dict) else {}
        title = re.sub(r'\s*#shorts\b', '', yt.get('title') or item.get('title') or '', flags=re.I).strip()
        post.update(video=facebook_video(item, data, cache, key, item['driveId']), title=fit(title, limit('facebook', 'titleMax'), f"{item['id']} Facebook title"),
                    description=engine_text('facebook', item, data))
        if data.get('thumb'):
            post['thumbnail'] = {'driveFileId': data['thumb']}
        return post
    if platform == 'threads':
        link = (f"https://github.com/{os.environ.get('GITHUB_REPOSITORY', 'x/x')}/releases/download/{IG_RELEASE}/{item['id']}-instagram.mp4"
                if job_exists(key) else shared_video(item, data, cache).get('url'))
        if not link:
            raise ValueError('no public link for Threads (needs GITHUB_TOKEN)')
        post.update(video={'url': link}, text=engine_text('threads', item, data))
        return post
    raise ValueError(f'the engine does not post to {platform} yet')


def run_engine(now=None):
    """Posts what the series engine (lanes.py, series.json) plans for the ENGINE_PLATFORMS lanes at this run.
    Every other lane still goes through run_series, run_ig_series and run_channel. Returns 1 on a failed post."""
    now = now or utcnow()
    cfg = pipelines.patch_plan(lanes.load())
    items = inbox({'action': 'list', 'status': 'approved,posted', 'type': 'video', 'limit': 1000})['items']
    channels = inbox({'action': 'channelConfig'}).get('channels', {})
    post_to = {a: c.get('postTo') or {} for a, c in channels.items()}
    failed = 0
    for row in lanes.plan(cfg, items, now, post_to, DEFAULT_APP):
        p, account = row['platform'], row['account']
        if p not in ENGINE_PLATFORMS or not row['id'] or cfg['series'][row['series']].get('platforms') == 'post_to':
            continue  # a post_to series (How To Hero, Chinni Slokalu) still posts through run_channel
        if cfg['series'][row['series']].get('role') == 'pilot':
            continue  # a pilot posts to YouTube only until promoted
        channel = cfg['series'][row['series']].get('channel')
        if channel:
            try:
                account = series_account(channel, p, account)
            except RuntimeError as e:  # one channel's bad Posts to cell never stops another channel's lanes
                print(f"{row['series']} {p}: {e}")
                failed = 1
                continue
            if account is None:
                print(f"{row['series']} {p}: not in {channel}'s Posts to in the Inbox; skipped")
                continue
        item = next(i for i in items if i['id'] == row['id'])
        print(f"{row['series']} {p}: posting {item['id']} to account {account or 'main'} ({row['why']})")
        try:
            social(dict({'action': 'channel', 'platform': p}, **({'account': account} if account else {})))
        except RuntimeError as e:  # not connected is a setup step, not a failed run
            print(f'{row["series"]} {p}: account {account} not usable ({e}); it waits')
            continue
        data = dict(item['data'])
        if DRY:
            continue
        try:
            job = social(engine_post(p, account, item, data, {}))['job']
        except (RuntimeError, OSError, ValueError, KeyError, subprocess.CalledProcessError) as e:
            print(f"{row['series']} {p}: not started: {e}")
            failed = 1
            continue
        deadline = time.time() + ENGINE_WAIT
        while job['status'] in ('queued', 'running') and time.time() < deadline:
            time.sleep(20)
            job = social({'action': 'get', 'id': job['id']})['job']
        fresh = inbox({'action': 'get', 'id': item['id']})['item']
        fdata = carry_copy(fresh['data'], data)
        if job['status'] == 'done':
            url, stamp = (job.get('result') or {}).get('url'), dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
            inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'], 'set': {'data': dict(
                fdata, posted=dict(fdata.get('posted') or {}, **{p: url}), postedTimes=dict(fdata.get('postedTimes') or {}, **{p: stamp}),
                postedIds=dict(fdata.get('postedIds') or {}, **{p: post_id(job)}),
                postedAccounts=dict(fdata.get('postedAccounts') or {}, **{p: account or ''}))}})
            print(f"{row['series']} {p}: posted {url}")
            continue
        print(f"{row['series']} {p}: {job['status']}: {job.get('error') or 'still running, the next run carries on'}")
        if job['status'] != 'failed' and fdata != fresh['data']:  # keep the copy this run made (igCompact)
            inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'], 'set': {'data': fdata}})
        if job['status'] == 'failed':
            failed = 1
            fails = dict(fdata.get('engineFails') or {})
            fails[p] = fails.get(p, 0) + 1
            inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'], 'set': {
                'data': dict(fdata, engineFails=fails), 'note': f"Publisher: {p} failed: {job.get('error')}"}})
            if fails[p] >= MAX_RUNS:
                alert(f"alert-{item['id']}-{p}-{fails[p]}", f"{row['series']}: {item.get('title')} will not post on {p}",
                      f"{p} failed {fails[p]} runs in a row: {job.get('error')}. Later episodes wait until it goes out.", item)
            if job.get('id'):
                social({'action': 'retry', 'id': job['id']})  # the next run picks the same job up again
    return failed


LATE_HOURS = 24  # a channel with overdue videos that has put nothing out for this long is stuck
NEWS_PER_DAY = 1
NEWS_EVERY_DAYS = 2  # owner choice 2026-11-29: How To Hero posts 1 a day, news every other day (evergreen in between)
NEWS_MAX_HOURS = 72
SPACE_PER_DAY = 1  # owner-approved 2026-11-28 (Instagram audit): at most one space story a day, news or not
EXPIRED = 'not posted, the story is older than'  # expired cards also get data.newsExpired, so approving one again posts it


def alert(alert_id, title, summary, item=None):
    """A to-do in the Inbox, which Telegram sends as a message. The fixed id makes each alert go out once. It is filed
    under the item's own channel: APP is only the channel run_channel posted last (an Anaadi alert showed as Chinni)."""
    try:
        inbox({'action': 'add', 'id': alert_id, 'type': 'todo', 'status': 'pending', 'title': title, 'summary': summary,
               'data': {'app': item_app(item) if item else APP, 'icon': '🚨'}})
        print(f'alert sent: {title}')
    except (RuntimeError, OSError) as e:  # an id that exists already means this alert went out before
        print(f'alert not sent ({e})')


def close_late_alert(item_id):
    """Once a late video is posted, its "Publishing is behind" to-do is out of date, so close it."""
    try:
        alert = inbox({'action': 'get', 'id': f'alert-late-{item_id}'})['item']
        if alert.get('status') == 'pending':
            inbox({'action': 'update', 'id': alert['id'], 'ifVersion': alert['version'], 'set': {'status': 'done'}})
            print(f'closed {alert["id"]}')
    except (RuntimeError, OSError, KeyError):  # no alert for this video, or the Inbox said no: nothing to close
        pass


def late_alert(items):
    """Only for a real fault: videos are overdue and the channel has put nothing out for LATE_HOURS. A video that waits
    because the day's posts are used up is normal and gets no alert."""
    now = utcnow()
    last = LAST_POST.get(APP)
    # Two hours' grace: with a queue (after a "Post next" too) each video posts about a day after its slot, and a run
    # that starts a few minutes later than yesterday's finished must not read as a fault.
    if last and now - last < dt.timedelta(hours=LATE_HOURS + 2):
        return
    late = [i for i in items if when(i) and now - when(i) > dt.timedelta(hours=LATE_HOURS)]
    if late and not DRY:
        i = late[0]
        alert(f"alert-late-{i['id']}", f"Publishing is behind: {len(late)} video(s) missed their slot",
              f"\"{i.get('title')}\" was due at {i.get('slot')} and is still not posted. Check the latest publish runs in GitHub Actions.")


def carousel_window(cfg, now):
    """True when a new carousel may start now: one of cfg's days (Mon..Sun), at or after its time (IST), before its
    until date, and no carousel started yet today."""
    local = now.astimezone(IST)
    if local.strftime('%a') not in cfg.get('days', []) or local.strftime('%H:%M') < cfg.get('time', '13:00'):
        return False
    return not cfg.get('until') or local.date().isoformat() < cfg['until']


def carousel_pick(items, now):
    """The video whose carousel goes next: one already started (it finishes first, on any day), else the newest
    posted How To Hero video with slides (data.carousel) whose Reel is on Instagram. None when none is due."""
    cfg = CHANNELS[DEFAULT_APP].get('carousel') or {}
    mine_ = [i for i in items if item_app(i) == DEFAULT_APP and not series_name(i)
             and isinstance(i.get('data'), dict) and len(i['data'].get('carousel') or []) >= 2]
    started = [i for i in mine_ if i['data'].get('carouselStartedAt') and not i['data'].get('carouselPostedAt')
               and not i['data'].get('carouselFailed')]
    if started:
        return started[0]
    today = now.astimezone(IST).date()
    if not cfg or not carousel_window(cfg, now) or any(
            (stamp(i['data'].get('carouselStartedAt')) or now - dt.timedelta(days=9)).astimezone(IST).date() == today for i in mine_):
        return None
    fresh = [i for i in mine_ if not i['data'].get('carouselStartedAt') and not i['data'].get('carouselFailed')
             and (i['data'].get('posted') or {}).get('instagram')]
    return max(fresh, key=lambda i: stamp(i['data'].get('postedAt')) or now - dt.timedelta(days=999), default=None)


def planned_carousel_pick(items, now):
    """An approved one-off carousel whose time has come: any channel's item with slides (data.carousel, Drive ids in
    slide order), data.carouselAt (ISO time) and data.igAccount. One already started finishes first; else the earliest due."""
    mine_ = [i for i in items if isinstance(i.get('data'), dict) and isinstance(i['data'].get('carousel'), list)
             and len(i['data']['carousel']) >= 2 and all(isinstance(x, str) for x in i['data']['carousel'])
             and isinstance(i['data'].get('igAccount'), str) and i['data']['igAccount']  # never the last channel's account
             and stamp(i['data'].get('carouselAt')) and not i['data'].get('carouselPostedAt')
             and not i['data'].get('carouselFailed')]
    started = [i for i in mine_ if i['data'].get('carouselStartedAt')]
    due = [i for i in mine_ if stamp(i['data']['carouselAt']) <= now]
    return (started or sorted(due, key=lambda i: stamp(i['data']['carouselAt'])) or [None])[0]


def carousel_alert(item, why):
    day = str((item.get('data') or {}).get('carouselAt') or '')[:10]  # a new date set by the owner alerts again
    alert(f"alert-carousel-{item['id'][:70]}-{day}", f"Carousel not posted: {item.get('title') or item['id']}", why, item)


def carousel_give_up(item, why):
    """Marks a carousel that can never post as failed, so carousel_pick passes over it. 1 (this run is red)."""
    fresh = inbox({'action': 'get', 'id': item['id']})['item']
    data = dict(fresh.get('data') or {}, carouselFailed=why)
    inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'], 'set': {'data': data}})
    print(f'carousel FAILED: {why}')
    carousel_alert(item, why)
    return 1


def run_carousel(now=None):
    """run_carousel_ as the default channel: APP and ACCOUNTS still hold whichever channel run_channel posted last,
    and the pilot is How To Hero's (its account, its follow line in a fallback caption)."""
    global APP
    app, APP = APP, DEFAULT_APP
    try:
        return run_carousel_(now)
    finally:
        APP = app


def run_carousel_(now=None):
    """Posts one Instagram carousel: first an approved one-off carousel whose data.carouselAt has come (any channel,
    account data.igAccount, caption data.ig; an approved 'file' item), else How To Hero's on the days in
    channels.json "carousel" (the 4-week pilot of 29 Nov 2026), made from a posted video's own frames
    (pipeline2/carousel.mjs, data.carousel = Drive ids in slide order). 1 if it failed."""
    now = now or utcnow()
    item = planned_carousel_pick(inbox({'action': 'list', 'status': 'approved', 'type': 'file', 'limit': 1000})['items'], now)
    if not item:
        items = inbox({'action': 'list', 'status': 'posted', 'type': 'video', 'limit': 1000})['items']
        item = carousel_pick(items, now)
    if not item:
        return 0
    data, key = dict(item['data']), f"{item['id']}-carousel"
    started_at = stamp(data.get('carouselStartedAt'))
    if data.get('carouselAt') and started_at and now - started_at > dt.timedelta(hours=12) and not job_exists(key):  # keeps failing; a job may have posted it
        return carousel_give_up(item, 'not posted 12 hours after it started') | run_carousel_(now)
    print(f"--- carousel: {item['id']} ({len(data['carousel'])} slides)")
    if DRY:
        return 0
    post = {'action': 'publish', 'platform': 'instagram', 'key': key}
    # a planned carousel names its account; the pilot takes the default channel's, never the stale ACCOUNTS
    account = data.get('igAccount') or post_to().get('instagram')
    if account:
        post['account'] = account
    if not job_exists(key):  # a job from an earlier run carries on with the links it has
        urls = []
        with tempfile.TemporaryDirectory() as d:
            for n, drive_id in enumerate(data['carousel'][:10], 1):
                path = os.path.join(d, f'{n}.jpg')
                for attempt in (1, 2):  # the Inbox reports a passing Drive error as not_found too: ask twice
                    try:
                        inbox_file(item['id'], path, drive_id)
                        break
                    except RuntimeError as e:
                        if 'not_found' not in str(e):
                            raise  # a passing Inbox or network problem: the next run tries again
                        if attempt == 1:
                            time.sleep(30)
                            continue
                        # a slide that is gone stays gone: give this carousel up so the runs after it stay green,
                        # and take the next video's carousel in this run instead
                        return carousel_give_up(item, f'slide {n} is missing from Drive ({drive_id})') | run_carousel_(now)
                urls.append(public_link(path, f"{item['id']}-carousel-{n}.jpg", 'image/jpeg'))
        meta = ((data.get('meta') or {}).get('instagram') or {}) if isinstance(data.get('meta'), dict) else {}
        caption = (meta.get('text') or data.get('ig') or fallback_text(item, data)).strip()
        post.update(images=urls, caption=fit(cap_hashtags(caption, limit('instagram', 'hashtagsMax'), f"{key} caption"),
                                              limit('instagram', 'captionMax'), f"{key} caption"))
    if not data.get('carouselStartedAt'):  # saved before posting, so a run that fails later never starts a second one today
        data['carouselStartedAt'] = now.isoformat(timespec='seconds')
        fresh = inbox({'action': 'get', 'id': item['id']})['item']
        inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'],
               'set': {'data': dict(fresh.get('data') or {}, carouselStartedAt=data['carouselStartedAt'])}})
    # An earlier run's job is followed by its key: a publish without the slides is refused (the body is checked before the key).
    job = social({'action': 'get', 'key': key})['job'] if 'images' not in post else social(post)['job']
    deadline = time.time() + 5 * 60
    while job['status'] in ('queued', 'running') and time.time() < deadline:
        time.sleep(20)
        job = social({'action': 'get', 'id': job['id']})['job']
    if job['status'] == 'done':
        data.update(carouselPostedAt=dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds'),
                    carouselUrl=(job.get('result') or {}).get('url'))
        print(f"carousel: {data['carouselUrl']}")
    elif job['status'] == 'failed':
        data['carouselFailed'] = job.get('error') or 'failed'
        print(f"carousel FAILED: {data['carouselFailed']}")
        carousel_alert(item, data['carouselFailed'])
    else:
        print('carousel still processing; the next run carries on')
    fresh = inbox({'action': 'get', 'id': item['id']})['item']
    inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'],
           'set': {'data': dict(fresh.get('data') or {}, **{k: v for k, v in data.items() if k.startswith('carousel')})}})
    return 1 if job['status'] == 'failed' else 0


def run():
    global APP
    try:
        apply_settings()
    except Exception as e:  # a settings problem never stops a post: the defaults stay
        print(f'settings not applied: {e}')
    declare_card_rules()
    try:
        sync_links()
    except (RuntimeError, OSError, KeyError) as e:  # never let this stop a post
        print(f'links not synced: {e}')
    if LINKS_ONLY:
        return 0
    if not (ITEM_ID or POST_NOW or DRY):
        hold_for_slot()
    started = utcnow()  # the engine plans for the slot this run was started for (after any wait for a post time)
    failed = 0
    # The channels' due posts go first: serial uploads take minutes each and would make them miss the post time.
    for app in CHANNELS:
        try:
            failed |= run_channel(app)
        except Exception as e:  # one channel's problem never stops another's post or the serials after it
            print(f'{app}: {e!r}')
            failed = 1
    APP = DEFAULT_APP  # the series post as the default channel, not as whichever channel posted last
    ACCOUNTS.clear()
    series_failed = 0
    if not ITEM_ID:
        for name in SERIES:
            for group in series_groups(name):
                try:
                    series_failed |= run_series(name, group)
                except (RuntimeError, OSError, KeyError, ValueError) as e:  # never let it stop How To Hero's post
                    print(f'{name}/{group}: {e}')
                    series_failed = 1
        for name in IG_SERIES:
            try:
                series_failed |= run_ig_series(name)
            except (RuntimeError, OSError, KeyError, ValueError, TypeError) as e:  # never let it stop another channel's post
                print(f'{name} instagram: {e}')
                series_failed = 1
    failed |= series_failed
    if not ITEM_ID:
        try:  # one-off specials of a serialized channel, scheduled on YouTube as soon as they are approved
            failed |= run_planned_youtube()
        except (RuntimeError, OSError, KeyError, ValueError, TypeError) as e:
            print(f'planned youtube: {e}')
            failed = 1
        try:  # and on Instagram once live on YouTube, the channel's order
            failed |= run_planned_instagram()
        except (RuntimeError, OSError, KeyError, ValueError, TypeError) as e:
            print(f'planned instagram: {e}')
            failed = 1
    if not ITEM_ID:
        try:  # after the channels, so a carousel never delays a video
            failed |= run_carousel()
        except (RuntimeError, OSError, KeyError, ValueError, TypeError) as e:
            print(f'carousel: {e}')
            failed = 1
    if not ITEM_ID:
        try:  # last, so a slow post here never costs How To Hero its run; planned at the run's start time
            failed |= run_engine(started)
        except (RuntimeError, OSError, KeyError, ValueError, TypeError, StopIteration) as e:
            print(f'series engine: {e}')
            failed = 1
    return failed

def run_channel(app):
    """Posts the next due video of one channel to every platform in its post_to. 1 if a platform failed."""
    global APP
    APP = app
    print(f'--- {app}')
    items = due_items()
    if not items:
        print('nothing due')
        return 0
    item = items[0]
    data = dict(item.get('data')) if isinstance(item.get('data'), dict) else {}
    platforms, down = live_platforms()
    print(f"posting {item['id']} (slot {item.get('slot')}) to {', '.join(platforms) or 'nothing'}; {len(items) - 1} more due")
    if DRY or not platforms:
        return 0 if platforms or not down else 1  # no post_to at all is a setup step, not a failure

    # A platform whose channel is down counts as a failed post, so the video stays approved and the
    # next run tries it again instead of marking it posted without that platform.
    jobs = {p: {'id': None, 'status': 'failed', 'error': e} for p, e in down.items()}
    cache, no_version = {}, {}
    for p in platforms:
        if any(k.lower() == p and u for k, u in (data.get('posted') or {}).items()):  # "+ Posted" by hand writes "YouTube"
            continue  # already there: never post a platform twice, whatever key its job had
        try:
            if platform_file(p, item, data, cache) is None:
                no_version[p] = f"needs its own {p} version of {RULES[p]['versionSeconds']} s or less (the video build makes it)"
                print(f'skip {p}: {no_version[p]}')
                continue
            body = dict(post_for(p, item, data, cache), action='publish')
            if p in ACCOUNTS:
                body['account'] = ACCOUNTS[p]
            jobs[p] = social(body)['job']
        except (RuntimeError, OSError, subprocess.CalledProcessError, ValueError, KeyError) as e:
            jobs[p] = {'id': None, 'status': 'failed', 'error': f'not started: {e}'}
    retries = {}
    deadline = time.time() + WAIT_SECONDS
    while True:
        for p, j in list(jobs.items()):
            if j['status'] == 'failed' and j['id'] and retries.get(p, 0) < MAX_RETRIES:
                retries[p] = retries.get(p, 0) + 1
                print(f"{p} failed ({j['error']}), retry {retries[p]}")
                jobs[p] = social({'action': 'retry', 'id': j['id']})['job']
            elif j['status'] in ('queued', 'running'):
                jobs[p] = social({'action': 'get', 'id': j['id']})['job']
        if all(j['status'] in ('done', 'failed') for j in jobs.values()) or time.time() > deadline:
            break
        time.sleep(30)

    # Instagram and Threads fetch the same copy: remove it once every one of them that posted this run is up.
    # A long Facebook video (posted as a Page video) fetches it too.
    users = ('instagram', 'threads') + (('facebook',) if 'facebook' in jobs and platform_file('facebook', item, data, cache) == item['driveId']
                                        and video_seconds(item, data, cache) > RULES['facebook']['reelSeconds'] else ())
    fetchers = [jobs[p] for p in users if p in jobs and jobs[p].get('id')]  # a platform that never started fetches nothing
    if fetchers and all(j['status'] == 'done' for j in fetchers) and os.environ.get('GITHUB_TOKEN'):
        remove_public_link(f"{item['id']}-instagram.mp4")
    posted = dict(data.get('posted') or {})
    posted.update({p: j['result'].get('url') for p, j in jobs.items() if j['status'] == 'done'})
    posted_ids = dict(data.get('postedIds') or {}, **{p: post_id(j) for p, j in jobs.items() if j['status'] == 'done'})
    posted_accounts = dict(data.get('postedAccounts') or {}, **{p: ACCOUNTS.get(p, '') for p, j in jobs.items() if j['status'] == 'done'})
    failed = {p: j['error'] for p, j in jobs.items() if j['status'] == 'failed'}
    waiting = [p for p, j in jobs.items() if j['status'] in ('queued', 'running')]
    for p, u in posted.items():
        print(f'{p}: {u}')
    for p, e in failed.items():
        print(f'{p} FAILED: {e}')

    fails = dict(data.get('publishFails') or {})
    for p in failed:
        fails[p] = fails.get(p, 0) + 1
    retry_later = [p for p in failed if fails[p] < MAX_RUNS]
    # failed holds only destinations still without a post, so the Inbox card shows a cross for each.
    still_failed = {p: e for p, e in dict(data.get('failed') or {}, **failed).items() if p not in posted}
    # Platforms this run did not post to: the Inbox card shows them as yellow "not posted yet" chips.
    later = {p: why for p, why in dict(NOT_YET if APP == DEFAULT_APP else {}, **no_version).items() if p not in posted and p not in still_failed}
    new_data = dict(data, posted=posted, postedIds=posted_ids, postedAccounts=posted_accounts, failed=still_failed, pending=later, publishFails=fails)
    new_data.pop('publishRetries', None)
    stamp = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
    # When each platform got it (the series engine paces every platform by its own last post)
    if (ITEM_ID or POST_NOW) and posted and not data.get('postedAt'):
        new_data['manualPost'] = True  # a manual run's post never counts toward the channel's daily most
    new_data['postedTimes'] = dict({p: stamp for p in posted if not (data.get('posted') or {}).get(p)}, **(data.get('postedTimes') or {}))
    if posted and not data.get('postedAt'):  # the Inbox Channels page dates posts by this
        new_data['postedAt'] = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
    fresh = inbox({'action': 'get', 'id': item['id']})['item']
    set_ = {'data': new_data}
    if not waiting and not retry_later:
        # Every platform is done or given up. Nothing posted at all: move it out of the queue
        # so it doesn't block the videos behind it.
        set_['status'] = 'posted' if posted else 'ready'
    if failed:
        set_['note'] = 'Publisher: ' + '; '.join(
            f'{p} failed ({fails[p]} of {MAX_RUNS} runs): {e}' for p, e in failed.items())
    inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'], 'set': set_})
    print('marked posted' if set_.get('status') == 'posted' else 'left approved; the next run carries on')
    if set_.get('status') == 'posted':
        close_late_alert(item['id'])
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(run())
