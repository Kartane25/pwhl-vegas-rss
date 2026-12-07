#!/usr/bin/env python3
"""Build the Vegas Vanguards RSS feed from official PWHL structured news."""
import datetime as dt
import email.utils
import json
import mimetypes
import os
from html import escape
from pathlib import Path
from urllib.parse import urljoin, urlsplit
import xml.etree.ElementTree as ET

import requests
from bs4 import BeautifulSoup

BASE = 'https://www.thepwhl.com'
API = BASE + '/api/featuredContent'
NEWS = BASE + '/en/news'
LIVE = 'https://kartane25.github.io/pwhl-vegas-rss/feed.xml'
OUT = Path('site/feed.xml')
STATE = Path('article_timestamps.json')
LIMIT = 20
TAGS = ['Vegas', 'Las-Vegas', 'Las Vegas']
UTC = dt.timezone.utc
MEDIA = 'http://search.yahoo.com/mrss/'
CONTENT = 'http://purl.org/rss/1.0/modules/content/'
ATOM = 'http://www.w3.org/2005/Atom'
for prefix, ns in [('media', MEDIA), ('content', CONTENT), ('atom', ATOM)]:
    ET.register_namespace(prefix, ns)


def stamp(value):
    date = dt.datetime.fromisoformat(value.replace('Z', '+00:00'))
    return (date if date.tzinfo else date.replace(tzinfo=UTC)).astimezone(UTC)


def rss_date(value):
    return email.utils.format_datetime(value.astimezone(UTC), usegmt=True)


def normalize(value):
    return ''.join(c for c in value.casefold() if c.isalnum())


def slug(url):
    return urlsplit(url).path.rstrip('/').split('/')[-1]


def fetch_articles():
    payload = {'contentFilter': {'content_types': {'article': {
        'entries_available': 1820, 'entries_loaded': 0}},
        'content_tags': TAGS, 'match_all_tags': False, 'limit': LIMIT,
        'more_entries_to_load': True}, 'langCode': 'en'}
    response = requests.post(API, json=payload, headers={
        'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json',
        'Origin': BASE, 'Referer': NEWS}, timeout=40)
    response.raise_for_status()
    entries = response.json()['entries']
    if not isinstance(entries, list) or not entries:
        raise RuntimeError('No API articles; existing feed preserved.')
    articles, seen = [], set()
    for entry in entries:
        categories = [t['title'] for t in entry.get('tags', []) if t.get('title')]
        if not any(normalize(t) in {'vegas', 'lasvegas'} for t in categories):
            continue
        uid = entry['uid']
        url = urljoin(BASE, entry['url'])
        if urlsplit(url).hostname not in {'www.thepwhl.com', 'thepwhl.com'}:
            continue
        if uid in seen:
            continue
        seen.add(uid)
        description = BeautifulSoup(entry.get('description') or '', 'html.parser').get_text(' ', strip=True)
        description = ' '.join(description.split())
        if len(description) > 250:
            description = description[:247] + '...'
        images = entry.get('preview_image') or entry.get('thumbnail_image') or []
        image = images[0] if images else {}
        image_url = image.get('secure_url') or image.get('url') or ''
        if image_url.startswith('http://'):
            image_url = 'https://' + image_url[7:]
        articles.append(dict(uid=uid, url=url, title=entry['title'],
            date=stamp(entry['date']), description=description, categories=categories,
            image=image_url, image_bytes=image.get('bytes') or 0,
            image_type=mimetypes.guess_type(urlsplit(image_url).path)[0] or 'image/jpeg'))
    if not articles:
        raise RuntimeError('No matching Vegas articles; existing feed preserved.')
    return sorted(articles, key=lambda a: a['date'], reverse=True)[:LIMIT]


def load_state():
    if STATE.exists():
        saved = json.loads(STATE.read_text(encoding='utf-8'))
    else:
        r = requests.get(LIVE, timeout=30)
        r.raise_for_status()
        saved = {}
        for item in ET.fromstring(r.content).findall('./channel/item'):
            url = item.findtext('link') or item.findtext('guid')
            date = item.findtext('pubDate')
            if url and date:
                saved[url] = email.utils.parsedate_to_datetime(date).astimezone(UTC).isoformat()
    if not saved:
        raise RuntimeError('Timestamp history missing; refusing to publish.')
    return saved


def build():
    articles = fetch_articles()
    saved = load_state()
    # Preserve URL GUIDs and timestamps even if the league moves an article.
    aliases = {}
    for url in saved:
        aliases.setdefault(slug(url), []).append(url)
    now = dt.datetime.now(UTC)
    # First migration: backfill older stories with their official dates.
    # Subsequent runs also use official dates for newly encountered stories.
    rss = ET.Element('rss', version='2.0')
    channel = ET.SubElement(rss, 'channel')
    def add(parent, name, value, **attrs):
        ET.SubElement(parent, name, attrs).text = str(value)
    add(channel, 'title', 'Vegas Vanguards | Official Team News')
    add(channel, 'link', NEWS)
    add(channel, 'description', 'Latest official PWHL news tagged Vegas')
    add(channel, 'language', 'en-US')
    add(channel, 'lastBuildDate', rss_date(now))
    add(channel, 'ttl', 10)
    ET.SubElement(channel, f'{{{ATOM}}}link', href=LIVE, rel='self', type='application/rss+xml')
    for tag in TAGS:
        add(channel, 'category', tag)
    used_guids = set()
    for a in articles:
        url = a['url']
        matches = aliases.get(slug(url), [])
        guid = url if url in saved else (matches[0] if len(matches) == 1 else url)
        if guid in used_guids:
            continue
        used_guids.add(guid)
        if guid not in saved:    
            latest = max(stamp(value) for value in saved.values())
            article_time = max(
                now.replace(microsecond=0),
                latest.replace(microsecond=0) + dt.timedelta(seconds=1)
            )
            saved[guid] = article_time.isoformat()
            print('NEW:', a['title'])
        item = ET.SubElement(channel, 'item')
        add(item, 'title', a['title'])
        add(item, 'link', url)
        add(item, 'guid', guid, isPermaLink='true')
        add(item, 'pubDate', rss_date(stamp(saved[guid])))
        if a['description']:
            add(item, 'description', a['description'])
        for category in a['categories']:
            add(item, 'category', category)
        body = '<p>' + escape(a['description']) + '</p>' if a['description'] else ''
        if a['image']:
            ET.SubElement(item, 'enclosure', url=a['image'], length=str(a['image_bytes']), type=a['image_type'])
            ET.SubElement(item, f'{{{MEDIA}}}content', url=a['image'], medium='image', type=a['image_type'])
            body = '<p><img src="' + escape(a['image'], quote=True) + '" alt="" /></p>' + body
        if body:
            add(item, f'{{{CONTENT}}}encoded', body)
        print('OK:', a['title'])
    items = channel.findall('item')
    items.sort(
        key=lambda item: email.utils.parsedate_to_datetime(
            item.findtext('pubDate')
        ),
        reverse=True
    )
    for item in items:
        channel.remove(item)
        channel.append(item)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(rss, space='  ')
    temporary = OUT.with_suffix('.tmp')
    ET.ElementTree(rss).write(temporary, encoding='utf-8', xml_declaration=True)
    ET.parse(temporary)
    state_tmp = STATE.with_suffix('.tmp')
    state_tmp.write_text(json.dumps(saved, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    os.replace(state_tmp, STATE)
    os.replace(temporary, OUT)
    print('Wrote', OUT, 'articles:', len(used_guids))


if __name__ == '__main__':
    build()
