#!/usr/bin/env python3
"""Comment-to-DM: "comment KEYWORD for Part 2", then a DM with the link when Part 2 is live.

A video card that asks for it carries data.commentAsk = {"keyword": ["Nachiketa", "నచికేత"], "dm": "... {title} ... {url}"}
("dm" is optional; {title} and {url} are the next part's). The next part is the card of the same channel and group
(data.channel, data.group) with data.episode one higher. Once that part is live on Instagram or Facebook, every
comment on the asking post that contains a keyword (any case) gets one private reply with the link, through Social
Media Publisher's privateReply action. Comments that come in later get theirs on a later run.

Meta's rules decide the rest: one private reply per comment, only within 7 days of the comment, so the next part must
go live within a few days of the ask. Older comments are counted as expired and skipped. Each run sends at most
MAX_PER_RUN per post; the card keeps a cursor (data.commentDms) so a run never rereads what it handled, and the
publisher answers a repeat for the same comment with the first send, so a rerun never DMs twice.
Keyword comments on an asking post don't become Inbox reply cards (replies.py asks is_ask_comment).

Needs INBOX_URL, INBOX_TOKEN, SOCIAL_URL and SOCIAL_TOKEN. --dry-run prints what it would send.
"""
import datetime as dt
import sys
import unicodedata

from publish import inbox, social, DRY, episode_of

PLATFORMS = ['instagram', 'facebook']
WINDOW_DAYS = 7  # Meta: a private reply only within 7 days of the comment
KEEP_DAYS = 30  # how long after the next part goes live late comments still get their DM
MAX_PER_RUN = 60  # each send is one Apps Script call; keeps the step well inside its 10 minutes
DEFAULT_DM = '🙏 {title} is live: {url}'


def when(s):
    s = str(s).replace('Z', '+00:00')
    if len(s) > 5 and s[-5] in '+-' and s[-3] != ':':
        s = s[:-2] + ':' + s[-2:]
    return dt.datetime.fromisoformat(s)


def letters(text):
    """Only the letters, marks and digits, lower case: "Nachiketa 🙏!!" -> "nachiketa", Telugu vowel signs kept."""
    return ''.join(ch for ch in (text or '').casefold() if unicodedata.category(ch)[0] in 'LMN')


def keywords(item):
    ask = (item.get('data') or {}).get('commentAsk') or {}
    k = ask.get('keyword') or []
    return [letters(w) for w in ([k] if isinstance(k, str) else k) if len(letters(w)) >= 3]


def matches(text, words):
    """True when the comment is just the keyword, once or repeated ("Govinda Govinda 🙏"). A comment that only
    mentions it ("Who was Nachiketa's father?") is a question, not an ask: it gets a reply card, not a DM."""
    t = letters(text)
    return bool(t) and any(len(t) % len(w) == 0 and t == w * (len(t) // len(w)) for w in words)


def next_part(item, items):
    d = item.get('data') or {}
    n = episode_of(item)
    if n is None:
        return None
    key = (d.get('channel'), d.get('group'))
    return next((i for i in items if ((i.get('data') or {}).get('channel'), (i.get('data') or {}).get('group')) == key
                 and episode_of(i) == n + 1 and i['id'] != item['id']), None)


def asking(items):
    return [i for i in items if keywords(i)]


def is_ask_comment(items, platform, video_id, text, now=None):
    """True for a keyword comment on an asking post that dms.py will answer, so it needs no Inbox reply card."""
    now = now or dt.datetime.now(dt.timezone.utc)
    if platform not in PLATFORMS:
        return False
    for i in asking(items):
        if str(((i.get('data') or {}).get('postedIds') or {}).get(platform)) != str(video_id) or not matches(text, keywords(i)):
            continue
        nxt = next_part(i, items)
        live = ((nxt or {}).get('data') or {}).get('postedTimes', {}).get(platform) if nxt else None
        return not (live and now - when(live) > dt.timedelta(days=KEEP_DAYS))
    return False


def save(item, state):
    """Writes data.commentDms; a version conflict gets one more try. False when it could not be saved."""
    for _ in range(2):
        try:
            fresh = inbox({'action': 'get', 'id': item['id']})['item']
            inbox({'action': 'update', 'id': item['id'], 'ifVersion': fresh['version'],
                   'set': {'data': dict(fresh['data'], commentDms=state)}})
            return True
        except (RuntimeError, OSError) as e:
            err = e
    print(f"{item['id']}: DM counts not saved: {err}")
    return False


def run(now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    items = inbox({'action': 'list', 'status': 'posted', 'type': 'video', 'limit': 1000})['items']
    failed = 0
    for item in asking(items):
        nxt = next_part(item, items)
        if not nxt:
            continue
        d, nd = item['data'], nxt.get('data') or {}
        state = dict(d.get('commentDms') or {})
        for p in PLATFORMS:
            vid, url = (d.get('postedIds') or {}).get(p), (nd.get('posted') or {}).get(p)
            live = (nd.get('postedTimes') or {}).get(p)
            if not vid or not url or not live or now - when(live) > dt.timedelta(days=KEEP_DAYS):
                continue
            account = (d.get('postedAccounts') or {}).get(p, d.get('channel') or '')  # the account that posted it
            st = dict(state.get(p) or {'sent': 0, 'expired': 0, 'failed': 0})
            cursor, seen = (when(st['cursor']) if st.get('cursor') else None), set(st.get('cursorIds') or [])
            try:
                res = social(dict({'action': 'comments', 'platform': p, 'videoId': vid, 'limit': 1000},
                                  **({'account': account} if account else {})))
            except (RuntimeError, OSError) as e:
                print(f"{item['id']} {p}: comments skipped: {e}")
                failed = 1
                continue
            if res.get('truncated'):
                print(f"{item['id']} {p}: more than 1,000 comments; some askers may be missed")
                failed = 1
            todo = sorted((c for c in res['comments'] if matches(c.get('text'), keywords(item))
                           and (cursor is None or when(c['at']) >= cursor) and c['id'] not in seen), key=lambda c: c['at'])
            try:
                text = (d['commentAsk'].get('dm') or DEFAULT_DM).format(title=nxt.get('title') or f'Part {episode_of(nxt)}', url=url)
            except (KeyError, IndexError, ValueError):
                text = DEFAULT_DM.format(title=nxt.get('title') or f'Part {episode_of(nxt)}', url=url)
            for c in todo[:MAX_PER_RUN]:
                if now - when(c['at']) > dt.timedelta(days=WINDOW_DAYS):
                    st['expired'] += 1
                elif DRY:
                    print(f"{item['id']} {p}: would DM {c['author']} ({c['id']}): {text}")
                else:
                    try:
                        r = social(dict({'action': 'privateReply', 'platform': p, 'commentId': c['id'], 'text': text},
                                        **({'account': account} if account else {})))
                        st['sent'] += 0 if r['privateReply'].get('existing') else 1
                    except (RuntimeError, OSError) as e:  # stop here; the next run starts again from this comment
                        print(f"{item['id']} {p}: DM to {c['id']} failed, retried next run: {e}")
                        st['failed'] += 1
                        failed = 1
                        break
                seen = seen if st.get('cursor') == c['at'] else set()
                seen.add(c['id'])
                st['cursor'], st['cursorIds'] = c['at'], sorted(seen)
            st['checkedAt'] = now.isoformat(timespec='seconds')
            state[p] = st
            print(f"{item['id']} {p}: {st['sent']} sent, {st['expired']} too old, {st['failed']} failed so far")
            if not DRY and state != (d.get('commentDms') or {}) and not save(item, state):  # saved per platform
                failed = 1
            d = dict(d, commentDms=dict(state))
    return failed


if __name__ == '__main__':
    sys.exit(run())
