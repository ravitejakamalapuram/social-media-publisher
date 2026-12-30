"""Sends approved Inbox videos and carousels to Cadence, and writes the published links back to their cards.

Cadence posts every platform. Run before publish.py:
    python3 -B -u scheduler/publisher/cadence_sync.py
Needs INBOX_URL, INBOX_TOKEN, SOCIAL_URL, SOCIAL_TOKEN and CADENCE_TOKEN (a Cadence access token with
channels:read, posts:read and posts:write). Without CADENCE_TOKEN it does nothing. DRY_RUN=1 only prints.

A card is never sent twice: a post that already uses its file (or was made by the first move, id inbox_<card>_…)
counts as sent. Story-series episodes are not scheduled here, because their order needs a person: an alert asks.
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import publish as p
import switches

URL = os.environ.get('CADENCE_URL') or 'https://cadence.echo-kit.com'
CHANNELS = {k: v for k, v in json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cadence.json'))).items()
            if not k.startswith('_')}
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
NEWS_TIME = '12:30'  # news goes ahead of the daily backlog, in a slot of its own
ALERT_AFTER = dt.timedelta(hours=24)  # an unsent card is the mover's job this long before the owner hears of it
LEAD = dt.timedelta(minutes=20)  # a time closer than this may pass while the file uploads
# platform: (most bytes, most seconds) a video may have there
LIMITS = {'instagram': (300_000_000, 900), 'threads': (1_000_000_000, 300),
          'bluesky': (100_000_000, 180), 'telegram': (50_000_000, None)}
SHRINK_BYTES = 40_000_000  # size aimed at for the smaller Telegram copy
SHRINK_MIN_KBPS = 1500  # below this video bitrate (a video over about 3 minutes) the copy looks bad: skip Telegram


def data_of(item):
    return item['data'] if isinstance(item.get('data'), dict) else {}


def cadence(tool, args):
    body = {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {'name': tool, 'arguments': args}}
    req = urllib.request.Request(f'{URL}/api/mcp', data=json.dumps(body).encode(), headers={
        'Content-Type': 'application/json', 'Authorization': f"Bearer {os.environ['CADENCE_TOKEN']}"})
    with urllib.request.urlopen(req, timeout=180) as r:
        out = json.loads(r.read().decode())
    if out.get('error'):
        raise RuntimeError(f"cadence {tool}: {out['error'].get('message')}")
    return json.loads(out['result']['content'][0]['text'])


def all_posts():
    """Every Cadence post. Any error stops the run: a partial list would send videos twice."""
    posts, cursor = [], None
    while True:
        page = cadence('list_posts', dict({'limit': 100}, **({'cursor': cursor} if cursor else {})))
        posts += page['posts']
        cursor = page.get('nextCursor')
        if not cursor:
            return posts


def posts_of(item, posts):
    data = data_of(item)
    ids = [i for i in [item.get('driveId'), *(data.get('carousel') or [])[:1]] if i]

    def uses(post):
        return str(post['id']).startswith(f"inbox_{item['id']}_") or any(
            str(m.get('name', '')).startswith((f"inbox-{item['id']}.", f"inbox-{item['id']}-clean.")) or
            any(re.match(rf'gdrive://{re.escape(i)}(/|$)', m.get('url', '')) for i in ids)
            for m in post.get('media') or [])
    return [x for x in posts if uses(x)]


def platform_of(channel_id):
    return channel_id.split('_')[1]


def write_back(item, mine, owed):
    """The card change that records what Cadence published for it, or None. owed: platforms the Inbox still posts."""
    data = data_of(item)
    links, ids = {}, {}
    for post in mine:
        for channel_id, url in (post.get('links') or {}).items():
            name = platform_of(channel_id)
            video = re.search(r'[?&]v=([\w-]{11})', url)
            if name == 'youtube' and video:  # the address Social Media Publisher uses, which the stats job matches
                url, ids[name] = f'https://youtu.be/{video[1]}', video[1]
            links[name] = url
    posted = dict(data.get('posted') or {})
    new = {k: v for k, v in links.items() if not posted.get(k)}
    done = mine and all(x['status'] == 'published' for x in mine) and not set(owed) - set(posted)
    mark = done and item['status'] == 'approved'
    if not new and not mark:
        return None
    change = {'data': dict(data, posted=dict(posted, **new), postedIds=dict(data.get('postedIds') or {}, **{
        k: v for k, v in ids.items() if k in new}))}
    at = sorted(x.get('publishedAt') for x in mine if x.get('publishedAt'))
    if at and not data.get('publishAt'):
        change['data']['publishAt'] = at[0]
    if mark:
        change['status'] = 'posted'
    return change


def parse(value):
    try:
        at = dt.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=IST)


def post_time(item, app, taken, now):
    """When to schedule a card: its own time if still ahead, else (daily channels) the next free day. taken holds
    the times already used on the channel. A one-off with a past time gives None: a person picks a new one."""
    data = data_of(item)
    own = parse(data.get('carouselAt') or data.get('youtubeAt') or item.get('slot'))
    if own and own > now + LEAD:
        return own
    if data.get('carouselAt') or data.get('youtubeAt') or app not in p.CHANNELS:
        return None
    hhmm = NEWS_TIME if p.is_news(item) else (p.CHANNELS[app].get('times') or [p.CHANNELS[app].get('time', '19:30')])[0]
    hour, minute = map(int, hhmm.split(':'))
    at = now.astimezone(IST).replace(hour=hour, minute=minute, second=0, microsecond=0)
    used = {(t.astimezone(IST).date(), t.astimezone(IST).hour) for t in taken}
    while at <= now + LEAD or (at.date(), at.hour) in used:
        at += dt.timedelta(days=1)
    return at


def short(text, most):
    text = text.strip()
    return text if len(text) <= most else text[:most - 1].rsplit(None, 1)[0] + '…'


def texts(item, app):
    """{platform: create_post fields without media and time}. Raises ValueError when a one-off has no caption."""
    data = data_of(item)
    if data.get('carousel'):
        meta = (data.get('meta') or {}).get('instagram') or {}
        caption = meta.get('text') or data.get('ig')
        if not caption:
            raise ValueError('no Instagram caption (data.ig)')
        return {name: {'content': caption} for name in ('instagram', 'facebook')}
    out = {}
    if app in p.CHANNELS:
        p.APP = app
        p.ACCOUNTS.clear()
        yt = p.post_for('youtube', item, data, {})
        out['youtube'] = {'content': yt['description'], 'youtube': {
            'title': yt['title'], 'categoryId': str(yt['categoryId']), 'madeForKids': yt['madeForKids'],
            **({'language': yt['language']} if yt.get('language') else {})},
            'playlist': (yt.get('playlists') or [None])[0], 'firstComment': yt.get('firstComment')}
        for name in ('instagram', 'threads'):  # not post_for: it makes public video copies that Cadence does not need
            meta = (data.get('meta') or {}).get(name) or {}
            caption = (meta.get('text') or data.get('ig') or p.fallback_text(item, data)).strip()
            caption = p.cap_hashtags(caption, p.limit(name, 'hashtagsMax'), f"{item['id']} {name}")
            out[name] = {'content': p.fit(caption, p.limit(name, 'captionMax'), f"{item['id']} {name}", name),
                         'firstComment': p.first_comment(name, data)}
        out['facebook'] = {'content': out['instagram']['content'], 'firstComment': p.first_comment('facebook', data)}
    else:  # a one-off of a story series (Anaadi): only the card's own words, never its internal title
        meta = data.get('meta') or {}
        yt = meta.get('youtube') or {}
        if not yt.get('title') or not yt.get('text'):
            raise ValueError('no caption (data.meta.youtube title and text)')
        series = p.SERIES[app.lower()]
        caption = (meta.get('instagram') or {}).get('text') or yt['text']
        out['youtube'] = {'content': p.cross_link(yt['text'], series.get('crossLink')), 'youtube': {
            'title': yt['title'], 'categoryId': str(series['categoryId']), 'language': series['language'],
            'aiGenerated': series['aiGenerated'], 'madeForKids': False}, 'playlist': data.get('playlist'),
            'firstComment': p.first_comment('youtube', data)}
        out['instagram'] = {'content': caption, 'firstComment': p.first_comment('instagram', data)}
        out['threads'] = {'content': short(caption, 500)}
        out['facebook'] = {'content': caption, 'firstComment': p.first_comment('facebook', data)}
    for name in ('bluesky', 'telegram'):
        out[name] = {'content': short(out['instagram']['content'], 300)}
    return out


def shrink(src, out):
    """Re-encodes src to about SHRINK_BYTES. False when it is too long to look decent at that size."""
    try:
        seconds = float(subprocess.check_output(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', src]).decode().strip())
        kbps = int(SHRINK_BYTES * 8 / seconds / 1000) - 128
        if kbps < SHRINK_MIN_KBPS:
            return False
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', src, '-c:v', 'libx264', '-preset', 'medium',
                        '-b:v', f'{kbps}k', '-maxrate', f'{kbps * 13 // 10}k', '-bufsize', f'{kbps * 2}k',
                        '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '128k', '-movflags', '+faststart', out],
                       check=True, timeout=600)
    except subprocess.SubprocessError as e:
        raise RuntimeError(f'could not make the smaller copy: {e}') from e
    return True


def upload(item_id, drive_id, name, mime, smaller=False):
    """A copy of the card's file that Cadence can open. Gives (mediaUrl, size in bytes, seconds or None).
    smaller: upload a re-encoded copy instead, or give None when the video is too long for one."""
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, name)
        p.inbox_file(item_id, path, drive_id)
        if smaller:
            small = os.path.join(d, 'small.mp4')
            if not shrink(path, small):
                return None
            path = small
        with open(path, 'rb') as f:
            head = f.read(4)
            f.seek(0)
            if mime == 'image':
                mime = 'image/png' if head == b'\x89PNG' else 'image/jpeg'
            made = cadence('create_media_upload', {'fileName': name, 'mimeType': mime})
            size = os.path.getsize(path)
            req = urllib.request.Request(made['uploadUrl'], data=f, method='PUT',
                                         headers={'Content-Type': mime, 'Content-Length': str(size)})
            urllib.request.urlopen(req, timeout=900).close()
        seconds = None
        if mime.startswith('video/'):
            seconds = p.video_seconds({'id': item_id, 'driveId': drive_id}, {}, {})
        return made['mediaUrl'], size, seconds


def fits(platform, size, seconds):
    most_bytes, most_seconds = LIMITS.get(platform, (None, None))
    return not (most_bytes and size > most_bytes or most_seconds and seconds and seconds > most_seconds)


def schedule(item, app, at, channels, playlists):
    """Creates one Cadence post per channel. channels: {platform: channel id} still missing for this card."""
    data = data_of(item)
    words = texts(item, app)  # before any upload, so a card without a caption costs nothing
    if data.get('carousel'):
        media = [upload(item['id'], i, f"inbox-{item['id']}.{n}.jpg", 'image')[0] for n, i in enumerate(data['carousel'][:20], 1)]
        size, seconds, thumb = 0, None, None
    else:
        url, size, seconds = upload(item['id'], item['driveId'], f"inbox-{item['id']}.mp4", 'video/mp4')
        media = [url]
        thumb = upload(item['id'], data['thumb'], f"inbox-{item['id']}-thumb.jpg", 'image')[0] if data.get('thumb') else None
    small = None  # Telegram alone gets a smaller copy of a video over its limit
    failed = []
    if 'telegram' in channels and not data.get('carousel') and not fits('telegram', size, seconds):
        try:
            small = upload(item['id'], item['driveId'], f"inbox-{item['id']}.tg.mp4", 'video/mp4', smaller=True)
            if small and not fits('telegram', small[1], small[2]):
                small = None
            if not small:
                print(f"{item['id']}: telegram skipped, the video cannot be made small enough and still look decent")
        except (RuntimeError, OSError, ValueError, ArithmeticError) as e:  # the other channels still go; a later run tries again
            failed = ['telegram']
            print(f"{item['id']}: telegram NOT sent this run: {e}")
    for platform, channel_id in channels.items():
        shrunk = platform == 'telegram' and small
        if platform not in words or not (shrunk or fits(platform, size, seconds)):
            continue
        w = words[platform]
        post = {'channelIds': [channel_id], 'content': w['content'], 'mediaUrls': [small[0]] if shrunk else media, 'scheduledAt': at.isoformat()}
        if w.get('firstComment'):
            post['firstComment'] = w['firstComment']
        if platform == 'youtube' and w.get('youtube'):
            post['youtube'] = dict(w['youtube'], **({'thumbnailUrl': thumb} if thumb else {}))
            if w.get('playlist'):
                if channel_id not in playlists:
                    playlists[channel_id] = cadence('list_youtube_playlists', {'channelId': channel_id})
                found = next((x['id'] for x in playlists[channel_id] if x['title'] == w['playlist']), None)
                if found:
                    post['youtube']['playlistId'] = found
                else:
                    print(f"{item['id']}: no playlist named {w['playlist']}; posted without one")
        if platform == 'instagram' and thumb and not data.get('carousel'):
            post['instagram'] = {'coverUrl': thumb}
        cadence('create_post', post)
        print(f"{item['id']}: {platform} scheduled {at.isoformat()}")
    return [k for k in channels if not fits(k, size, seconds) and not (k == 'telegram' and (small or failed))]


def too_big(item):
    """Platforms an earlier run found would refuse this card's file, so it is not uploaded again for them."""
    seen = data_of(item).get('refused') or {}
    return seen.get('platforms', []) if seen.get('file') == item.get('driveId') else []


def note_too_big(item, platforms):
    fresh = p.inbox({'action': 'get', 'id': item['id']})['item']  # write_back may have changed it this run
    data = dict(data_of(fresh), refused={'file': item.get('driveId'), 'platforms': sorted({*too_big(item), *platforms})})
    p.inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'], 'set': {'data': data}})


def app_of(item):
    return next((a for a in CHANNELS if a.lower() == str(p.item_app(item)).lower()), None)


def owed(item, app):
    """Platforms of this card that the Inbox publisher itself still posts (Facebook), so it is not marked posted early."""
    data = data_of(item)
    if data.get('carousel') or (p.series_name(item) and p.episode_of(item) is None):
        return []  # carousels and series one-offs never go to Facebook
    p.APP = app
    want = p.series_post_to(p.series_name(item)) if p.series_name(item) else p.post_to()
    return ['facebook'] if 'facebook' in (want or {}) and switches.on(app, 'facebook', 'posting') else []


def sendable(item):
    data = data_of(item)
    if item['status'] != 'approved' or p.hand_post(item):
        return False
    if item.get('type') == 'file':
        return bool(data.get('carousel') and data.get('carouselAt') and not data.get('carouselPostedAt'))
    # Facebook may have gone out first: only a platform Cadence posts to shows the video was published already
    return bool(item.get('driveId')) and not set(data.get('posted') or {}) - {'facebook'}


def stuck(item, title, why, now):
    """A to-do for the owner only when a card is still not in Cadence a day after its last change (its approval):
    until then the thread that runs the move sorts it out."""
    changed = parse(item.get('updatedAt'))
    if changed and now - changed > ALERT_AFTER:
        p.alert(f"alert-{item['id']}-cadence", f"{title}: {item.get('title')}", why, item)


def run(now=None):
    if not os.environ.get('CADENCE_TOKEN'):
        print('CADENCE_TOKEN is not set: nothing sent to Cadence')
        return 0
    now = now or dt.datetime.now(dt.timezone.utc)
    dry = bool(os.environ.get('DRY_RUN'))
    switches.load(p.inbox)
    posts = all_posts()
    items = p.inbox({'action': 'list', 'status': 'approved,posted', 'type': 'video', 'limit': 1000})['items']
    items += p.inbox({'action': 'list', 'status': 'approved', 'type': 'file', 'limit': 1000})['items']
    playlists, failed = {}, 0
    # a card already partly in Cadence goes last, so filling its missing channels never starves a new approval
    order = lambda i: (bool(sendable(i) and posts_of(i, posts)), not p.is_news(i), i.get('slot') or '9999', i['id'])
    for item in sorted(items, key=order):
        app = app_of(item)
        if not app:
            continue
        try:
            mine = posts_of(item, posts)
            change = write_back(item, mine, owed(item, app)) if mine else None
            if change:
                print(f"{item['id']}: record {', '.join(change['data']['posted'])} {change.get('status', '')}")
                if not dry:
                    p.inbox({'action': 'update', 'id': item['id'], 'ifVersion': item['version'], 'set': change})
                continue
            # posts made by this script that are missing a channel (a run that stopped half way) are completed
            ours = all(str(m.get('name', '')).startswith('inbox-') for x in mine for m in x.get('media') or [])
            if not sendable(item) or not ours:
                continue
            have = {c for x in mine for c in x['channelIds']}
            channels = {k: v for k, v in CHANNELS[app].items() if v not in have and switches.on(app, k, 'posting')
                        and not (data_of(item).get('posted') or {}).get(k) and k not in too_big(item)}
            if item.get('type') == 'file':
                photos = ('instagram', 'facebook') if app == 'Anaadi' else ('instagram',)
                channels = {k: v for k, v in channels.items() if k in photos}
            if mine:  # keep the time the first posts got; a finished one means the rest was skipped on purpose
                at = parse(mine[0].get('scheduledAt'))
                if not at or at <= now + LEAD:
                    continue
            elif p.series_name(item) and p.episode_of(item) is not None and not data_of(item).get('youtubeAt'):
                print(f"{item['id']}: series episode, schedule by hand")
                if not dry:
                    stuck(item, 'Schedule in Cadence',
                          'A series episode is approved. Its order matters, so it is scheduled by hand.', now)
                continue
            else:
                brand = CHANNELS[app]['youtube']
                taken = [parse(x['scheduledAt']) for x in posts if brand in x['channelIds'] and x.get('scheduledAt')]
                at = post_time(item, app, taken, now)
            if not channels:
                continue
            if not at:
                print(f"{item['id']}: its posting time has passed")
                if not dry:
                    stuck(item, 'Not in Cadence', 'Its posting time has passed. Set a new time on the card.', now)
                continue
            print(f"{item['id']}: send to {', '.join(channels)} at {at.isoformat()}")
            if dry:
                continue
            refused = schedule(item, app, at, channels, playlists)
            posts.append({'id': f"inbox_{item['id']}_now", 'channelIds': list(channels.values()), 'scheduledAt': at.isoformat()})
            if refused:
                note_too_big(item, refused)
        except (RuntimeError, OSError, ValueError, KeyError) as e:  # one bad card must not stop the others
            failed = 1
            print(f"{item['id']}: NOT sent to Cadence: {e}")
            if not dry:
                stuck(item, 'Not in Cadence', str(e)[:300], now)
    return failed


if __name__ == '__main__':
    sys.exit(run())
