"""The owner's channel x platform switches, set in the Inbox (Settings, "Platform switches").

Per channel and platform two ticks: Comments (read new comments and draft replies) and Posting (post there), plus a
"Whole channel" Posting tick that pauses the channel everywhere. Everything defaults to on, and a settings problem
never stops a job: when the Inbox can't be read, every switch stays on."""
import os
import re

APP = 'Platform switches'
ALL = 'Whole channel'
KINDS = {'comments': 'Comments', 'posting': 'Posting'}
PLATFORM_NAMES = {'youtube': 'YouTube', 'instagram': 'Instagram', 'facebook': 'Facebook', 'threads': 'Threads', 'linkedin': 'LinkedIn'}

_values = {}  # {key: bool}, set by load() or by publish.apply_settings


def slug(channel):
    return re.sub(r'[^a-z0-9]', '', str(channel).lower())


def key(channel, platform, kind):
    return f'{slug(channel)}.{platform}.{kind}'


def declare(channels):
    """The settings list from the Inbox channelConfig {channel: {postTo: {platform: account}}}."""
    out = []
    for channel, c in sorted((channels or {}).items()):
        plats = [p for p in (c.get('postTo') or {})]
        if not plats:
            continue
        out.append({'key': f'{slug(channel)}.all.posting', 'section': channel, 'col': ALL, 'label': 'Posting', 'type': 'bool', 'default': True,
                    'help': f'Off pauses every post of {channel}. Nothing is lost: videos wait in the queue.'})
        for p in plats:
            for kind, label in KINDS.items():
                out.append({'key': key(channel, p, kind), 'section': channel, 'col': PLATFORM_NAMES.get(p, p.title()), 'label': label, 'type': 'bool', 'default': True,
                            'help': ('Read new comments and draft replies for approval.' if kind == 'comments' else f'Post to {PLATFORM_NAMES.get(p, p)}.')})
    return out


def use(values):
    """Takes {key: bool} from the Inbox's answer."""
    _values.clear()
    _values.update({k: v for k, v in (values or {}).items() if isinstance(v, bool)})


def load(inbox):
    """Reads the owner's switches. Any problem leaves every switch on."""
    try:
        use(((inbox({'action': 'settings'}).get('apps') or {}).get(APP) or {}).get('values'))
    except Exception as e:
        print(f'switches not read, all on: {e}')


def on(channel, platform, kind):
    """False when the owner turned this off, for the platform or for the whole channel (posting only), and for posting
    on a platform that has moved to Cadence (MOVED_TO_CADENCE in publish.yml)."""
    if kind == 'posting' and platform in os.environ.get('MOVED_TO_CADENCE', '').split(','):
        return False
    if kind == 'posting' and _values.get(f'{slug(channel)}.all.posting') is False:
        return False
    return _values.get(key(channel, platform, kind), True)
