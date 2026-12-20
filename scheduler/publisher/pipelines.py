"""One settings card per publishing pipeline, for the Inbox's Settings console.

A pipeline is one stream of videos with its own times and rules: How To Hero reels, news and carousels, each Anaadi
series, Chinni Slokalu, The Last Signal. declare(ctx) builds each pipeline's list of settings from the live config
files (so the defaults are exactly what runs today); apply(ctx, values) writes the owner's values back into the same
in-memory config, which publish.py, lanes.py and stats.py already read. Nothing here posts anything.

ctx: {'channels': channels.json, 'series': youtube.json channels, 'ig': instagram.json channels, 'times': function
(app) -> a channel's daily times, 'plan': series.json}.
"""
import copy
import datetime as dt
import json
import os

import occasions

HTH, CHINNI = 'How To Hero', 'Chinni Slokalu'
DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']
PLAN_NOTE = 'Leave empty to keep the plan\'s own times (publisher/series.json).'
OWN = {}  # {(pipeline, key): the owner's value}, filled by apply(); publish.py reads the daily times from here

# Anaadi series: Inbox app name, series key in series.json, group key in youtube.json
ANAADI = [('Anaadi · Mahagatha', 'Anaadi: Mahagatha', ''), ('Anaadi · Lokas', 'Anaadi: Lokas', 'lokas'),
          ('Anaadi · Divya Sampada', 'Anaadi: Divya Sampada', 'divya'),
          ('Anaadi · Garuda Purana', 'Anaadi: Garuda Purana', 'garuda'),
          ('Anaadi · Pooja Vidhanam', 'Anaadi: Pooja Vidhanam', 'vidhi'),
          ('Anaadi · Bhakti', 'Anaadi: Bhakti', 'bhakti')]
ENGINE_LANES = ('facebook', 'threads')  # the lanes the series engine posts itself
ROLES = ['main', 'proven', 'pilot', 'paused']
PRIORITY = 'Anaadi · Build priority'
# Defaults of the Build card (the live values are the owner's, on the card). They mirror .claude/skills/anaadi/flow.json in
# the studio repo, which is only the build job's offline fallback; this scheduler no longer reads that file.
ANAADI_BUILD = {'paused': True, 'maxPerRun': 1, 'budgetMinutes': 120}
ANAADI_FIX = {'maxFixes': 3, 'maxPerRun': 1}
NEWS = f'{HTH} · News'
WAKES = {'wakes': HTH}  # a times setting the Inbox also starts publish runs at (How To Hero holds the publish link)
OCCASION_DAYS = 7  # Chinni Slokalu: days ahead a sloka's festival may pull it (occasions.py)
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def S(key, section, label, type_, default, **kw):
    return dict(key=key, section=section, label=label, type=type_, default=default, **kw)


def info(key, section, label, value, where):
    return {'key': key, 'type': 'info', 'section': section, 'label': label, 'value': value, 'where': where}


def day_names(days):
    return ', '.join(d.title() for d in days)


def parse_days(text, fallback):
    got = [d.strip()[:3].lower() for d in str(text or '').replace(';', ',').split(',') if d.strip()]
    got = [d for d in got if d in DAYS]
    return [d.title() for d in dict.fromkeys(got)] or fallback


def group_cfg(ctx, channel, group):
    base = ctx['series'][channel]
    return base['groups'][group] if group else base


def lane_default(plan, series, p, field):
    """The clock times (IST) of the slots a lane uses, for the help text: "16:00 every day" or "Mon 20:00, Tue 19:00, …"."""
    lane = plan['series'][series]['platforms'][p]
    out = []
    for name in lane.get(field) or plan['series'][series].get(field) or []:
        t = plan.get('slots', {}).get(name, name)
        out.append(', '.join(f'{d.title()} {t[d]}' for d in DAYS if d in t) if isinstance(t, dict) else f'{t} every day')
    return '; '.join(out) or 'none'



def declare(ctx):
    """{pipeline app name: [settings]} from the config files as they are now."""
    out = {}
    ch, plan = ctx['channels'], ctx['plan']
    times = lambda app: sorted(ctx['times'](app))
    car = ch[HTH].get('carousel') or {}
    out[HTH] = [
        S('postTimes', 'Schedule', 'Post times (every day)', 'times', times(HTH), **WAKES,
          help='When a video goes out; each time takes one video, so this is also how many a day. Also the times the Inbox wakes the publisher.'),
        S('spacePerDay', 'Strategy', 'Space stories: most in a day', 'int', 1, min=0, max=5, unit='posts',
          help='From the Instagram audit (28 Nov): more than one space video a day reads as repetitive. 0 holds them all.'),
        info('postsTo', 'Platforms', 'Posts to (in this order)', 'How To Hero page, Where it posts',
             'Inbox, the How To Hero channel page: "Where it posts". The publisher posts in that order.'),
        info('build', 'Build', 'Build trigger and limits', 'System › Automation; "How To Hero · Jobs"',
             'Inbox, System › Automation: "Build-on-approve: least time between calls". Approving an idea or story starts a build. '
             'The build, fix and scout limits are on the "How To Hero · Jobs" card.'),
    ]
    out[NEWS] = [
        S('newsTimes', 'Schedule', 'News: post at', 'times', list(ctx.get('news') or []), **WAKES,
          help='Approving a news video posts it right away; one held back by the rules below goes out at the next of these times.'),
        S('newsEveryDays', 'Strategy', 'News: at most one post every', 'int', 2, min=1, max=14, unit='days',
          help='With 1 video a day, 2 means news every other day and evergreen videos in between.'),
        S('newsPerDay', 'Strategy', 'News: most posts in a day', 'int', 1, min=0, max=5, unit='posts',
          help='0 stops news posts. They still count against the day\'s video times.'),
        S('newsMaxHours', 'Strategy', 'News: drop from the queue after', 'int', 72, min=12, max=336, unit='hours',
          help='News that never got a turn by then is out of date: it goes back to Ready with a note; approving it again posts it anyway.'),
    ]
    out[f'{HTH} · Carousels'] = [
        S('days', 'Schedule', 'Days', 'text', day_names(parse_days(','.join(car.get('days', [])), ['Wed', 'Sat'])),
          help='Weekdays, comma separated (Wed, Sat). Changing Anaadi or other lane times reaches the Inbox at the next daily stats run. One carousel a day at most, from a posted video\'s own frames.'),
        S('time', 'Schedule', 'Not before', 'times', [car.get('time', '13:00')], **WAKES, help='One time (IST). The first publish run after it posts the carousel.'),
        S('until', 'Schedule', 'Pilot ends', 'text', car.get('until', ''), help='A date like 2026-12-27; none start on or after it. Empty runs for ever.'),
    ]
    if CHINNI in ch:
        out[CHINNI] = [
            S('postTimes', 'Schedule', 'Post times (every day)', 'times', times(CHINNI), **WAKES, help='When a video goes out; each time takes one video.'),
            info('build', 'Build', 'Build trigger and limits', 'System › Automation', 'Inbox, System › Automation: "Build-on-approve: least time between calls".'),
            S('reelsPerRun', 'Build', 'Reels made in one run', 'int', 1, min=0, max=5, unit='reels',
              help='The video job (chinni-slokalu jobs/video.md) makes at most this many. 0 pauses it.'),
            S('maxPendingIdeas', 'Build', 'Scout: add no ideas while this many wait for you', 'int', 3, min=1, max=50, unit='ideas',
              help='The scout job (jobs/scout.md) stops when this many sloka ideas are still pending your review.'),
            S('buildAheadDays', 'Build', 'Build a festival\'s sloka first when the festival is within', 'int', 21, min=0, max=60, unit='days',
              help='The video job builds the approved idea whose festival comes soonest in this window first, so it is ready in time. 0: oldest first.'),
            S('occasionDays', 'Strategy', 'Festival window', 'int', OCCASION_DAYS, min=0, max=14, unit='days',
              help='A sloka whose festival or vrat (Ekadashi, Pradosham, Hanuman Jayanti, ...) falls within this many days goes out '
                   'on that day, or the nearest free day before it; one waiting further back in the queue moves up. Never held '
                   'longer than this for a festival. 0 turns it off.'),
            S('occasionWeekdays', 'Strategy', 'Prefer the deity\'s weekday', 'bool', True,
              help='With no festival in the window, a new sloka takes the first free day this week that is its deity\'s '
                   '(Monday Shiva, Tuesday and Saturday Hanuman, Friday Lakshmi, ...), else the normal queue.'),
            info('calendar', 'Strategy', 'Festival calendar', occasions.upcoming(dt.datetime.now(IST).date()),
                 'publisher/festivals.json in howtohero-studio, a Telugu (Amanta, Hyderabad) calendar made by make_festivals.py. '
                 'Each reel says which festivals and weekdays are its own (data.occasion on its card).'),
        ]
    for app, series, group in ANAADI:
        cfg = group_cfg(ctx, 'anaadi', group)
        card = [
            S('youtubeTime', 'Schedule', 'YouTube: time', 'times', [cfg['timeIST']], help='One time (IST). The next episode is scheduled at this time on YouTube.'),
            S('youtubeEveryDays', 'Schedule', 'YouTube: one episode every', 'int', int(cfg.get('everyDays', 1)), min=1, max=30, unit='days'),
        ]
        card.insert(0, S('role', 'Strategy', 'Role', 'choice', plan['series'][series].get('role', 'proven'), choices=ROLES,
                         help='main and proven post everywhere and are built to their stock targets (see "Anaadi · Build priority"). '
                              'pilot: YouTube only, built up to the pilot cap until judged. paused: no new builds.'))
        order = plan['series'][series]['order']
        card.append(S('order', 'Strategy', 'Order on other platforms', 'choice', order, choices=['strict', 'loose'],
                      help='Strict: Facebook and Threads post only what is already live on YouTube, in episode order. Loose: any order.'))
        pilot = ' YouTube only while this series is a pilot.' if plan['series'][series].get('role') == 'pilot' else ''
        for p in ENGINE_LANES:
            lane = plan['series'][series]['platforms'][p]
            card.append(S(f'{p}Times', 'Schedule', f'{p.title()}: times', 'times', [], **WAKES,
                          help=f'{PLAN_NOTE} Empty: {lane_default(plan, series, p, "slots")}.{pilot}'))
            card.append(S(f'{p}CatchUp', 'Schedule', f'{p.title()}: catch-up times', 'times', [], **WAKES,
                          help=f'When episodes it missed go out. {PLAN_NOTE} Empty: {lane_default(plan, series, p, "catchUpSlots")}.{pilot}'))
            card.append(S(f'{p}EveryDays', 'Schedule', f'{p.title()}: at most one post every', 'int', int(lane.get('everyDays') or 1),
                          min=1, max=30, unit='days'))
        card.append(info('instagram', 'Platforms', 'Instagram', 'See "Anaadi · Instagram"', 'Its times are shared by every Anaadi series.' + pilot))
        out[app] = card
    fb, ff = ANAADI_BUILD, ANAADI_FIX
    out[PRIORITY] = [
        S('buildPaused', 'Build run', 'Pause all Anaadi builds', 'bool', bool(fb.get('paused', True)),
          help='On: the Anaadi build run makes no episode and fixes nothing. Turn it off to let it build, after the art is ready.'),
        S('lightSfx', 'Build run', 'Light sound effects', 'bool', False,
          help='On: new Anaadi episodes get a quiet whoosh on every cut and a soft boom on the hook, and the build run may add a fitting sound per scene. Off: built as before.'),
        S('buildMaxPerRun', 'Build run', 'Episodes built in one run', 'int', int(fb.get('maxPerRun', 1)), min=1, max=5, unit='episodes'),
        S('buildBudgetMinutes', 'Build run', 'Time a run may take', 'int', int(fb.get('budgetMinutes', 120)), min=30, max=480, unit='min',
          help='A run stops starting new work after this long.'),
        S('maxFixes', 'Build run', 'Fix attempts per rejected item', 'int', int(ff.get('maxFixes', 3)), min=1, max=10, unit='tries'),
        S('fixesPerRun', 'Build run', 'Rejected items fixed in one run', 'int', int(ff.get('maxPerRun', 1)), min=1, max=10, unit='items'),
        S('mainStockDays', 'Build', 'Main series: keep this many days built ahead', 'int', 14, min=1, max=60, unit='days',
          help='Mahagatha is built first whenever it has fewer days of episodes waiting (pending review, approved or scheduled).'),
        S('provenStockDays', 'Build', 'Proven side series: days built ahead', 'int', 9, min=1, max=60, unit='days'),
        S('pilotEpisodes', 'Build', 'Pilot: most episodes before it is judged', 'int', 3, min=1, max=12, unit='episodes',
          help='A pilot is judged once it has this many scored episodes (not "Judge a series after"), then proposed as proven or paused.'),
        S('reviewEveryDays', 'Review', 'Compare series every', 'int', 14, min=7, max=60, unit='days',
          help='The Anaadi build run does this review: median day-7 views per episode of each series against Mahagatha. It proposes each change as an Inbox decision; nothing changes without you.'),
        S('minEpisodes', 'Review', 'Judge a series after', 'int', 5, min=2, max=20, unit='episodes'),
        S('fasterAbove', 'Review', 'Post faster when above', 'number', 1.3, min=1, max=5, unit='x Mahagatha',
          help='Moves the series one step faster (for example every 3 days to every 2).'),
        S('pauseBelow', 'Review', 'Pause when below (two reviews running)', 'number', 0.6, min=0, max=1, unit='x Mahagatha'),
    ]
    ig = ctx['ig'].get('anaadi')
    if ig:
        out['Anaadi · Instagram'] = [S('times', 'Schedule', 'Post times (every day)', 'times', list(ig['timesIST']), **WAKES,
                                       help='At most one Instagram post per time; a backlog goes out a few a day.')]
    if 'thelastsignal' in ctx['series']:
        c = ctx['series']['thelastsignal']
        out['The Last Signal'] = [
            S('youtubeTime', 'Schedule', 'YouTube: time', 'times', [c['timeIST']], help='One time (IST).'),
            S('youtubeEveryDays', 'Schedule', 'YouTube: one episode every', 'int', int(c.get('everyDays', 1)), min=1, max=30, unit='days'),
        ]
    return out


def one(v, fallback):
    return v[0] if isinstance(v, list) and v else fallback


def apply(ctx, values):
    """Writes the owner's values (values: {pipeline: {key: value}}) into ctx's config. Only what differs from the
    declared default changes anything, so with nothing set the files run as they always did."""
    base = declare(ctx)
    for app, items in base.items():
        defaults = {x['key']: x['default'] for x in items if x['type'] != 'info'}
        v = dict(defaults, **{k: x for k, x in (values.get(app) or {}).items() if k in defaults})
        set_ = {k: x for k, x in v.items() if x != defaults[k]}
        for k, x in set_.items():
            OWN[(app, k)] = x
        ch, plan = ctx['channels'], ctx['plan']
        if app in (HTH, CHINNI) and 'postTimes' in set_ and set_['postTimes']:
            ch[app]['times'] = list(set_['postTimes'])
            ch[app].pop('time', None)
        if app == HTH and 'spacePerDay' in set_:
            pass  # a module constant, set by publish.py's SETTINGS_MAP
        if app == f'{HTH} · Carousels' and set_ and ch[HTH].get('carousel'):  # never recreates a block that was removed
            c = ch[HTH]['carousel']
            if 'days' in set_:
                c['days'] = parse_days(v['days'], c.get('days', []))
            if 'time' in set_ and set_['time']:
                c['time'] = one(v['time'], c.get('time', '13:00'))
            if 'until' in set_:
                try:
                    if v['until']:
                        dt.date.fromisoformat(v['until'])
                    c['until'] = v['until']
                except ValueError:
                    pass  # not a date like 2026-12-27: the file's own date stays
        if app == 'Anaadi · Instagram' and 'times' in set_ and set_['times']:
            ctx['ig']['anaadi']['timesIST'] = list(set_['times'])
        if app == 'The Last Signal':
            c = ctx['series']['thelastsignal']
            c['timeIST'], c['everyDays'] = one(v['youtubeTime'], c['timeIST']), v['youtubeEveryDays']
        for a, series, group in ANAADI:
            if a != app:
                continue
            c = group_cfg(ctx, 'anaadi', group)
            c['timeIST'], c['everyDays'] = one(v['youtubeTime'], c['timeIST']), v['youtubeEveryDays']
            OWN[(app, 'plan')] = {k: x for k, x in set_.items() if k in ('order', 'role') or k.startswith(ENGINE_LANES)}
    return OWN


def pilot_groups(plan, channel='anaadi'):
    """The groups of a channel whose series is a pilot: they post to YouTube only."""
    return {str(s.get('group', '')).lower() for s in plan['series'].values()
            if s.get('channel') == channel and s.get('role') == 'pilot'}


def patch_plan(plan, own=None):
    """A copy of the series plan with the owner's lane times, order and spacing in it. Their times become slots of
    their own, named after the series and platform."""
    plan = copy.deepcopy(plan)
    for app, series, _ in ANAADI:
        set_ = (own if own is not None else OWN).get((app, 'plan')) or {}
        s = plan['series'].get(series)
        if not s:
            continue
        if 'order' in set_:
            s['order'] = set_['order']
        if set_.get('role') in ROLES:
            s['role'] = set_['role']
        for p in ENGINE_LANES:
            lane = (s.get('platforms') or {}).get(p)
            if not isinstance(lane, dict):
                continue
            for key, field in ((f'{p}Times', 'slots'), (f'{p}CatchUp', 'catchUpSlots')):
                if set_.get(key):
                    names = []
                    for i, hm in enumerate(set_[key]):
                        name = f'~{series}~{p}~{field}~{i}'
                        plan['slots'][name] = hm
                        names.append(name)
                    lane[field] = names
            if f'{p}EveryDays' in set_:
                lane['everyDays'] = set_[f'{p}EveryDays']
    return plan


def wake_times(ctx, plan):
    """Every time the Inbox must start a publish run (HH:MM, IST), each one from a setting: each channel's daily
    times, the news times, the Anaadi Instagram times, the carousel time and the slots of the lanes the series
    engine posts (ENGINE_LANES of a series with its own platforms). YouTube needs no run at its time: an episode is
    uploaded earlier, scheduled for it."""
    out = set()
    for c in ctx['channels'].values():
        out.update(c.get('times') or ([c['time']] if c.get('time') else []))
    out.update(OWN.get((NEWS, 'newsTimes')) or ctx.get('news') or [])
    for c in ctx['ig'].values():
        out.update(c.get('timesIST') or [])
    car = (ctx['channels'].get(HTH) or {}).get('carousel') or {}
    if car.get('time'):
        out.add(car['time'])
    used = set()
    for s in plan['series'].values():
        if not isinstance(s.get('platforms'), dict):
            continue  # a Posts to series (How To Hero, Chinni Slokalu) posts at its daily times
        for p in ENGINE_LANES:
            lane = s['platforms'].get(p) or {}
            used.update((lane.get('slots') or s.get('slots') or []) + (lane.get('catchUpSlots') or s.get('catchUpSlots') or []))
    for name in used:
        v = plan['slots'][name]
        out.update(v.values() if isinstance(v, dict) else [v])
    return sorted(out)
