"""Occasion-aware slots: a card whose devotional day is near goes out on that day.

A card opts in with data.occasion: {"keys": ["hanuman-jayanti", "hanuman-vratam"], "weekdays": ["tue", "sat"]}.
keys name events in festivals.json (a Telugu calendar, one row per date); weekdays are the deity's days.
The client app writes data.occasion; this module only matches it against the calendar. Nothing here posts.

Rules, with W the window in days (Inbox Settings, Chinni Slokalu, "Festival window"; 0 turns this off):
- An event of the card's within the next W days: the card goes out on that day, or the nearest free day before it.
- Else, with weekday matching on, the first free time in the next 7 days on one of its weekdays.
- Else the normal queue. A card is never held beyond W days for an occasion.
"""
import datetime as dt
import json
import os

FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'festivals.json')
DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']
_EVENTS = None


def events():
    """[(date, key, name)] from festivals.json, sorted; [] when the file can't be read (slots then fall back to the queue)."""
    global _EVENTS
    if _EVENTS is None:
        try:
            with open(FILE) as f:
                rows = json.load(f)['events']
            _EVENTS = sorted((dt.date.fromisoformat(r['date']), r['key'], r['name']) for r in rows)
        except (OSError, ValueError, KeyError, TypeError) as e:
            print(f'festivals.json not read, no occasion slots: {e}')
            _EVENTS = []
    return _EVENTS


def tags(item):
    """The card's (keys, weekdays), or None when it has no data.occasion."""
    data = item.get('data') if isinstance(item.get('data'), dict) else {}
    occ = data.get('occasion')
    if not isinstance(occ, dict):
        return None
    as_list = lambda v: [v] if isinstance(v, str) else v if isinstance(v, list) else []
    keys = {str(k).strip().lower() for k in as_list(occ.get('keys')) if str(k).strip()}
    days = {str(d).strip()[:3].lower() for d in as_list(occ.get('weekdays'))} & set(DAYS)
    return (keys, days) if keys or days else None


def next_event(item, today, window, evs=None):
    """(date, name) of the card's first event in [today, today + window], else None."""
    t = tags(item)
    if not t or window <= 0:
        return None
    for d, key, name in evs if evs is not None else events():
        if today <= d <= today + dt.timedelta(days=window) and key in t[0]:
            return d, name
    return None


def pick(item, free, today, window, weekdays=True, evs=None):
    """The slot (an aware datetime from free, which is sorted) this card should take, or None for the normal queue.
    free holds only times after now."""
    t = tags(item)
    if not t or not free:
        return None
    ev = next_event(item, today, window, evs)
    if ev:
        on = [f for f in free if f.date() == ev[0]]
        before = [f for f in free if f.date() < ev[0]]
        if on or before:
            return (on or before[::-1])[0]
    if weekdays and t[1]:
        week = today + dt.timedelta(days=7)
        for f in free:
            if f.date() <= week and DAYS[f.weekday()] in t[1]:
                return f
    return None


def upcoming(today, days=21, evs=None):
    """A short line of the calendar's next events, for the Settings card."""
    rows = [f'{d:%a %d %b} {name}' for d, _, name in (evs if evs is not None else events())
            if today <= d <= today + dt.timedelta(days=days)]
    # The Inbox refuses an info value over 200 characters, and with it the whole Settings card, so keep under that.
    line = ''
    for r in rows[:8]:
        if len(line) + len(r) + 2 > 200:
            break
        line = f'{line}; {r}' if line else r
    return line or 'none in the next three weeks'
