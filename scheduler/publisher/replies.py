#!/usr/bin/env python3
"""Comment replies for every channel, approved one by one in the Inbox.

Runs at the start of every publish run (see .github/workflows/publish.yml), in two steps. The Inbox also starts
.github/workflows/replies.yml (step 1 only, --post-only) the moment a reply is approved.

1. Posts approved replies. Each Inbox item of type "reply" that is approved goes out through Social Media Publisher,
   then is marked "posted". An approved reply always posts the draft; a note on it is only a remark for Claude.
   A rejected reply whose reason dictates the text in quotes (`just say "🙏 Thank you"`) posts that text; other
   rejection reasons are redrafted by Claude (SKILL.md "Comment replies"). data.replaceReplyId deletes a wrong
   earlier reply before posting. Social Media Publisher returns the first reply when the same text is sent
   to the same comment again, so a rerun never posts twice; each
   item is claimed first, so two runs at once (replies.yml and publish.yml) never post it twice either.
2. Pulls new comments. Each viewer comment from the last MAX_AGE_DAYS that the channel hasn't answered becomes
   a "reply" item in status "building" (no Telegram message yet). The daily manager run, the scout and the build
   run draft the answer (SKILL.md "Comment replies") and set it "pending", which sends it to Telegram for approval.

The channels and their accounts come from the Inbox Channel config (post_to: platform, or platform:account for a
Social Media Publisher account other than the main one), as in stats.py; without it, How To Hero's main accounts.
Needs INBOX_URL, INBOX_TOKEN, SOCIAL_URL and SOCIAL_TOKEN. Covers the platforms in COMMENT_PLATFORMS (YouTube, Instagram, Facebook, Threads); an account
that fails (say, Meta before the comment permissions are granted, or a channel not connected yet) is skipped with
a note, and the others still run.
"""
import datetime as dt
import hashlib
import os
import re
import sys

from publish import inbox, social, DEFAULT_APP, DRY, SERIES
import dms
import switches

MAX_AGE_DAYS = 14
COMMENT_PLATFORMS = ['youtube', 'instagram', 'facebook', 'threads']
SHORT = {'youtube': 'yt', 'instagram': 'ig', 'facebook': 'fb', 'threads': 'th'}


def when(s):
    """Parses YouTube's '...Z' and Meta's '...+0000' times."""
    s = s.replace('Z', '+00:00')
    if len(s) > 5 and s[-5] in '+-' and s[-3] != ':':
        s = s[:-2] + ':' + s[-2:]
    return dt.datetime.fromisoformat(s)


# "just say "X"", "reply 'X'": an instruction word, then the reply in quotes
INSTRUCTION = re.compile(r"""\b(?:say|reply|write|post)\b\W*?(?:"([^"]*)"|“([^”]*)”|'([^']*)')""", re.I)

def quoted_reply(note):
    """The reply a rejection note dictates (`just say "🙏 Thank you"`), or ''."""
    if re.search(r"^\s*no reply|\b(?:don'?t|do not|never|not)\b", note or '', re.I):
        return ''  # "don't say "sorry"" forbids a text, it doesn't dictate one
    quoted = [x for m in INSTRUCTION.findall(note or '') for x in m if x.strip()]
    return quoted[-1].strip() if quoted else ''

def to_post():
    """[(item, text)]: approved replies post their draft as is (a note is only a remark for Claude); a rejected
    reply whose reason dictates the reply in quotes posts that text. Other rejections wait for Claude to redraft."""
    out = [(it, (it.get('data') or {}).get('reply', '').strip()) for it in inbox({'action': 'list', 'type': 'reply', 'status': 'approved', 'limit': 100})['items']]
    for it in inbox({'action': 'list', 'type': 'reply', 'status': 'rejected', 'limit': 1000})['items']:
        d = it.get('data') if isinstance(it.get('data'), dict) else {}
        if not d.get('replied') and not d.get('redrafted') and quoted_reply(it.get('note')):
            out.append((it, quoted_reply(it.get('note'))))
    return out

def post_approved():
    failed = 0
    for it, text in to_post():
        d = it.get('data') if isinstance(it.get('data'), dict) else {}
        if not text or not d.get('commentId'):
            print(f"skip {it['id']}: no reply text or comment id")
            continue
        print(f"reply to {it['id']}: {text[:80]}")
        if DRY:
            continue
        try:  # replies.yml and publish.yml can run at once: whoever claims the item posts it, the other skips it
            got = inbox({'action': 'claim', 'id': it['id'], 'by': 'replies-' + os.environ.get('GITHUB_RUN_ID', str(os.getpid())), 'ttlMinutes': 10}).get('item') or {}
        except RuntimeError as e:
            print(f"  skipped: {e}")
            continue
        if got.get('status', it['status']) != it['status']:
            print(f"  skipped: now {got.get('status')}")
            continue
        acct = {'account': d['account']} if d.get('account') else {}
        try:
            if d.get('replaceReplyId') and d.get('platform') in ('instagram', 'facebook'):  # a wrong earlier reply: take it back first
                social(dict({'action': 'deleteReply', 'platform': d.get('platform', 'youtube'), 'replyId': d['replaceReplyId']}, **acct))
                d = {k: v for k, v in d.items() if k != 'replaceReplyId'}
            r = social(dict({'action': 'reply', 'platform': d.get('platform', 'youtube'), 'commentId': d['commentId'], 'text': text}, **acct))['reply']
        except (RuntimeError, OSError) as e:
            failed += 1
            print(f"  FAILED: {e}")
            inbox({'action': 'update', 'id': it['id'], 'set': {'data': dict(d, error=str(e)[:500])}})
            continue
        inbox({'action': 'update', 'id': it['id'], 'set': {
            # posted is {platform: link} (Inbox FAQ): the Inbox's LIVE card shows a button per link. The reply itself goes in replied.
            'status': 'posted', 'data': dict(d, **({'posted': {d.get('platform', 'youtube'): d['url']}} if str(d.get('url', '')).startswith('http') else {}),
                                             replied={'text': text, 'replyId': r['id'], 'at': dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')}, error=None)}})
    return failed


def item_id(platform, comment_id):
    """Inbox ids allow only lowercase letters, digits and dashes (max 100), but comment ids carry capitals and
    underscores. The hash keeps ids that differ only in case apart, and is the same on every run."""
    slug = re.sub(r'[^a-z0-9]+', '-', str(comment_id).lower()).strip('-')[:60]
    return f"reply-{SHORT[platform]}-{slug}-{hashlib.sha1(str(comment_id).encode()).hexdigest()[:8]}"


def accounts(channels):
    """[(channel, icon, platform, account)] to read comments from, built as stats.py plans its reads. The default
    channel starts with PLATFORMS on the main accounts and each serialized channel (platforms/youtube.json) with
    its own YouTube account; a channel's post_to in the Inbox Channel config then replaces its entry. '' is a
    platform's main account, which only the default channel may use. channels: the Inbox's channelConfig "channels"."""
    plan = {DEFAULT_APP: {p.strip(): '' for p in os.environ.get('PLATFORMS', 'instagram,facebook,youtube').split(',') if p.strip()}}
    plan.update({c['app']: {'youtube': c['account']} for c in SERIES.values() if c.get('app') and c.get('account')})
    for app, c in (channels or {}).items():
        wanted = {p: a or '' for p, a in (c.get('postTo') or {}).items() if a or app == DEFAULT_APP}
        if wanted:
            plan[app] = wanted
    icon = lambda app: (channels or {}).get(app, {}).get('icon') or ('🦸' if app == DEFAULT_APP else '💬')
    return [(app, icon(app), p, a) for app, wanted in plan.items() for p, a in wanted.items()
            if p in COMMENT_PLATFORMS and switches.on(app, p, 'comments')]  # the owner's tick, Inbox Platform switches


def pull_new():
    switches.load(inbox)
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=MAX_AGE_DAYS)
    added = 0
    try:
        channels = inbox({'action': 'channelConfig'}).get('channels', {})
    except RuntimeError as e:  # an older Inbox: How To Hero's comments still come in
        print(f'channelConfig unavailable, reading the main accounts only: {e}')
        channels = {}
    try:  # keyword comments on a "comment X for Part 2" post are answered by dms.py, not by an Inbox reply card
        cards = inbox({'action': 'list', 'status': 'posted', 'type': 'video', 'limit': 1000})['items']
    except RuntimeError as e:
        print(f'video cards unavailable, keyword comments not filtered: {e}')
        cards = []
    for app, icon, platform, account in accounts(channels):
        try:
            comments = social(dict({'action': 'comments', 'platform': platform, 'limit': 50}, **({'account': account} if account else {})))['comments']
        except (RuntimeError, OSError) as e:
            print(f"{app} {platform}{':' + account if account else ''}: comments skipped: {e}")
            continue
        for c in comments:
            if c['replied'] or when(c['at']) < since or not c.get('text'):  # a sticker or photo comment has no text
                continue
            if dms.is_ask_comment(cards, platform, c.get('videoId'), c['text']):
                continue
            item = {'action': 'add', 'id': item_id(platform, c['id']), 'type': 'reply', 'status': 'building',
                    'title': f"Reply to {c['author']} on \"{c['videoTitle']}\" ({platform})"[:200], 'summary': c['text'][:3000], 'link': c['url'],
                    'data': {'app': app, 'icon': icon, 'platform': platform, 'account': account, 'commentId': c['id'], 'author': c['author'],
                             'comment': c['text'], 'videoId': c['videoId'], 'videoTitle': c['videoTitle'], 'url': c['url'], 'at': c['at']}}
            if DRY:
                print(f"new {app} {platform} comment {c['id']}: {c['text'][:80]}")
                continue
            try:
                inbox(item)
                added += 1
            except RuntimeError as e:
                if 'conflict' not in str(e):  # already in the Inbox
                    raise
    print(f'{added} new comment(s) waiting for a draft')


if __name__ == '__main__':
    bad = post_approved()
    if '--post-only' not in sys.argv:  # replies.yml, started by the Inbox on approval, only posts
        pull_new()
    sys.exit(1 if bad else 0)
