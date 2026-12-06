"""Writes festivals.json: the Telugu (Amanta) festival and vrat calendar for Hyderabad, computed from the Sun and Moon.

    pip install ephem && python3 publisher/make_festivals.py 2026-11-25 2028-01-31

Each festival is a (lunar month, tithi, time of day) rule, so the file is regenerated, never typed in. A tithi that
spans two reference times counts on the first; one that spans none (kshaya) counts on the day it begins. Ayanamsa is
Lahiri (linear), good to a few minutes for the solar months. Spot-checked against drikpanchang (Delhi) for Dec 2026.
Dates can differ by a day from a printed panchang near a tithi boundary; the posting window is a week, so that's fine.
"""
import datetime as dt
import json
import math
import os
import sys

import ephem

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
OBS = ephem.Observer()
OBS.lat, OBS.lon, OBS.elevation = '17.385', '78.4867', 500
MONTHS = ['Chaitra', 'Vaishakha', 'Jyeshtha', 'Ashadha', 'Shravana', 'Bhadrapada', 'Ashwin', 'Kartika', 'Margashirsha',
          'Pausha', 'Magha', 'Phalguna']
SIGNS = ['Mesha', 'Vrishabha', 'Mithuna', 'Karka', 'Simha', 'Kanya', 'Tula', 'Vrischika', 'Dhanu', 'Makara', 'Kumbha', 'Meena']
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'festivals.json')


def lon(body, t):
    body.compute(t, epoch=t)
    return math.degrees(ephem.Ecliptic(body, epoch=t).lon)


def ayanamsa(t):
    return 23.853 + (ephem.Date(t) - ephem.Date('2000/1/1')) / 365.25 * 50.29 / 3600


def sid_sun(t):
    return (lon(ephem.Sun(), t) - ayanamsa(t)) % 360


def tithi(t):
    """1..30 at ephem time t (1-15 shukla, 16-30 krishna; 15 purnima, 30 amavasya)."""
    return int(((lon(ephem.Moon(), t) - lon(ephem.Sun(), t)) % 360) // 12) + 1


def at_ist(day, hh, mm=0):
    return ephem.Date(dt.datetime.combine(day, dt.time(hh, mm), IST).astimezone(dt.timezone.utc).replace(tzinfo=None))


def sun_event(day, rising):
    OBS.date = at_ist(day, 0)
    return (OBS.next_rising if rising else OBS.next_setting)(ephem.Sun())


def month_of(t):
    """(month name, adhika) of the Amanta month holding time t: named by the Sun's sidereal sign at its new moon."""
    nm = ephem.previous_new_moon(t)
    sign = int(sid_sun(nm) // 30)
    nxt = int(sid_sun(ephem.next_new_moon(t)) // 30)
    return MONTHS[(sign + 1) % 12], nxt == sign


REF = {'sunrise': lambda d: sun_event(d, True), 'sunset': lambda d: sun_event(d, False),
       'midday': lambda d: at_ist(d, 12), 'afternoon': lambda d: at_ist(d, 14), 'night': lambda d: at_ist(d, 21),
       'midnight': lambda d: at_ist(d + dt.timedelta(days=1), 0)}


def table(start, end):
    rows, d = {}, start
    while d <= end:
        rise = REF['sunrise'](d)
        m, adhika = month_of(rise)
        rows[d] = {'month': m, 'adhika': adhika, 'wd': d.weekday(), **{k: tithi(f(d)) for k, f in REF.items()}}
        d += dt.timedelta(days=1)
    return rows


def find(rows, month, t, ref='sunrise'):
    """Days of (month, tithi t) at ref: the first day per occurrence; a skipped tithi takes the day it begins."""
    out, days = [], sorted(rows)
    for i, d in enumerate(days):
        r = rows[d]
        if r['month'] != month or r['adhika'] and month is not None:
            continue
        prev = rows[days[i - 1]][ref] if i else None
        if r[ref] == t and prev != t:
            out.append(d)
        elif prev is not None and prev == (t - 2) % 30 + 1 and r[ref] == t % 30 + 1:
            out.append(days[i - 1])  # kshaya: t began and ended between two reference times; it counts on the day it began
    return out


def every(rows, tset, ref):
    """[(day, tithi)] for every occurrence of a tithi in tset; a skipped one counts on the day it began."""
    out, days = [], sorted(rows)
    for i, d in enumerate(days):
        if not i:
            continue
        prev, cur = rows[days[i - 1]][ref], rows[d][ref]
        if cur in tset and prev != cur:
            out.append((d, cur))
        for t in tset:
            if t not in (prev, cur) and prev == (t - 2) % 30 + 1 and cur == t % 30 + 1:
                out.append((days[i - 1], t))
    return sorted(out)


def sankranti(sign, start, end):
    """The IST date the Sun enters sidereal sign (0 Mesha .. 11 Meena) between start and end."""
    t, stop = at_ist(start, 6), at_ist(end, 6)
    while t < stop:
        a, b = sid_sun(t), sid_sun(t + 1)
        if int(a // 30) != int(b // 30) and int(b // 30) == sign:
            return ephem.Date(t + 1).datetime().replace(tzinfo=dt.timezone.utc).astimezone(IST).date()
        t += 1
    return None


def build(start, end):
    rows = table(start - dt.timedelta(days=2), end)
    ev = []
    add = lambda days, key, name: ev.extend((d, key, name) for d in days if start <= d <= end)
    for d, t in every(rows, {11, 26}, 'sunrise'):
        r = rows[d]
        add([d], 'ekadashi', f"{r['month']} {'Shukla' if t == 11 else 'Bahula'} Ekadashi")
    for d, t in every(rows, {13, 28}, 'sunset'):
        add([d], 'pradosham', ['Soma', '', '', '', '', 'Shani', 'Ravi'][d.weekday()].strip() + ' Pradosham'
            if d.weekday() in (0, 5, 6) else 'Pradosham')
        if d.weekday() == 5:
            add([d], 'shani-trayodashi', 'Shani Trayodashi')
    for d, _ in every(rows, {29}, 'midnight'):
        add([d], 'masa-shivaratri', f"Masa Shivaratri ({rows[d]['month']})")
    for d, _ in every(rows, {19}, 'night'):
        add([d], 'sankashti-chaturthi', 'Sankashti Chaturthi')
    for d, _ in every(rows, {15}, 'sunrise'):
        add([d], 'purnima', f"{rows[d]['month']} Purnima")
    rules = [  # (key, name, month, tithi, reference time)
        ('kalabhairava-jayanti', 'Kalabhairava Jayanti', 'Kartika', 23, 'midnight'),
        ('karthika-masam-start', 'Karthika Masam begins', 'Kartika', 1, 'sunrise'),
        ('karthika-purnima', 'Karthika Purnima', 'Kartika', 15, 'sunrise'),
        ('vivah-panchami', 'Vivah Panchami (Sita Rama Kalyanam)', 'Margashirsha', 5, 'sunrise'),
        ('subrahmanya-shashti', 'Subrahmanya Shashti', 'Margashirsha', 6, 'sunrise'),
        ('gita-jayanti', 'Gita Jayanti (Mokshada Ekadashi)', 'Margashirsha', 11, 'sunrise'),
        ('hanuman-vratam', 'Hanuman Vratam', 'Margashirsha', 13, 'sunrise'),
        ('dattatreya-jayanti', 'Dattatreya Jayanti', 'Margashirsha', 15, 'sunset'),
        ('annapurna-jayanti', 'Annapurna Jayanti', 'Margashirsha', 15, 'sunrise'),
        ('vasant-panchami', 'Vasant Panchami', 'Magha', 5, 'sunrise'),
        ('ratha-saptami', 'Ratha Saptami', 'Magha', 7, 'sunrise'),
        ('maha-shivaratri', 'Maha Shivaratri', 'Magha', 29, 'midnight'),
        ('ugadi', 'Ugadi', 'Chaitra', 1, 'sunrise'),
        ('sri-rama-navami', 'Sri Rama Navami', 'Chaitra', 9, 'midday'),
        ('hanuman-jayanti-chaitra', 'Hanuman Jayanti (Chaitra Purnima)', 'Chaitra', 15, 'sunrise'),
        ('akshaya-tritiya', 'Akshaya Tritiya', 'Vaishakha', 3, 'sunrise'),
        ('narasimha-jayanti', 'Narasimha Jayanti', 'Vaishakha', 14, 'sunset'),
        ('hanuman-jayanti', 'Hanuman Jayanti (Telugu)', 'Vaishakha', 25, 'sunrise'),
        ('guru-purnima', 'Guru Purnima', 'Ashadha', 15, 'sunrise'),
        ('nag-panchami', 'Nag Panchami', 'Shravana', 5, 'sunrise'),
        ('raksha-bandhan', 'Raksha Bandhan', 'Shravana', 15, 'sunrise'),
        ('krishna-janmashtami', 'Krishna Janmashtami', 'Shravana', 23, 'midnight'),
        ('vinayaka-chaturthi', 'Vinayaka Chaturthi', 'Bhadrapada', 4, 'midday'),
        ('navaratri-start', 'Dasara Navaratri begins', 'Ashwin', 1, 'sunrise'),
        ('durgashtami', 'Durgashtami', 'Ashwin', 8, 'sunrise'),
        ('maha-navami', 'Maha Navami', 'Ashwin', 9, 'sunrise'),
        ('vijayadashami', 'Vijayadashami (Dasara)', 'Ashwin', 10, 'afternoon'),
        ('dhanteras', 'Dhanteras', 'Ashwin', 28, 'sunset'),
        ('naraka-chaturdashi', 'Naraka Chaturdashi', 'Ashwin', 29, 'sunrise'),
        ('diwali-lakshmi-puja', 'Deepavali (Lakshmi Puja)', 'Ashwin', 30, 'sunset'),
    ]
    for key, name, month, t, ref in rules:
        add(find(rows, month, t, ref), key, name)
    for d in find(rows, 'Shravana', 15, 'sunrise'):  # Varalakshmi Vratam: the Friday before Shravana Purnima
        add([d - dt.timedelta(days=(d.weekday() - 4) % 7 or 7)], 'varalakshmi-vratam', 'Varalakshmi Vratam')
    for d, r in rows.items():
        if r['month'] == 'Kartika' and not r['adhika'] and d.weekday() == 0:
            add([d], 'karthika-somavaram', 'Karthika Somavaram')
    for sign, key, name in ((8, 'dhanurmasam-start', 'Dhanurmasam begins'), (9, 'makar-sankranti', 'Makara Sankranti')):
        y = start
        while y <= end:
            d = sankranti(sign, y, min(end, y + dt.timedelta(days=366)))
            if not d:
                break
            add([d], key, name)
            if key == 'makar-sankranti':
                add([d - dt.timedelta(days=1)], 'bhogi', 'Bhogi')
            y = d + dt.timedelta(days=300)
    # Vaikuntha (Mukkoti) Ekadashi: the Shukla Ekadashi while the Sun is in Dhanu
    for d, t in every(rows, {11}, 'sunrise'):
        if int(sid_sun(REF['sunrise'](d)) // 30) == 8:
            add([d], 'vaikuntha-ekadashi', 'Vaikuntha (Mukkoti) Ekadashi')
    return sorted(set(ev))


if __name__ == '__main__':
    a, b = (dt.date.fromisoformat(x) for x in sys.argv[1:3])
    ev = build(a, b)
    with open(OUT, 'w') as f:
        json.dump({'_about': __doc__.strip().splitlines()[0] + f' {a} to {b}. Regenerate with make_festivals.py; never edit by hand.',
                   'events': [{'date': d.isoformat(), 'key': k, 'name': n} for d, k, n in ev]}, f, ensure_ascii=False, indent=0)
    print(f'{len(ev)} events written to {OUT}')
