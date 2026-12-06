"""Publish approved Session images through the existing TRPG Archive Pages site."""

import hashlib
import html
import io
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path


FIRST_CARD = '425adde6051f81369fe5d7dbc8f97998'
FIRST_TITLE = 'しんでしまう一週間後の君へ'
FIRST_BOARD_SHA = '89e25fedf400cb072ccbe526e15fdb1248687006944b1c06589323b8d8bce98f'
FIRST_BOARD_FILE = 'f67a2131-31cf-42a3-91df-92d54977873a'
NOTION_SITE = 'celestial-island-573.notion.site'
IMAGE_HOST = 'prod-files-secure.s3.us-west-2.amazonaws.com'
SITE = 'https://lalunecrot-design.github.io/trpg-share-card/'
REQUEST = 'SNS共有カードを発行'
RESULT = 'SNS共有URL'
TITLE = 'session Name'
IMAGE = 'Session Image'
PROPERTY_SELECTION = urllib.parse.urlencode([('filter_properties', name)
                                            for name in (REQUEST, RESULT, TITLE, IMAGE)])
DESCRIPTION = 'TRPGセッションの卓報告です。'
IMAGE_LIMIT = 15_000_000


class Unavailable(Exception):
    """A scoped read or write could not be confirmed."""


class RejectRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


opener = urllib.request.build_opener(RejectRedirect())


def read(url, *, limit, headers=None, method='GET', data=None):
    request = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with opener.open(request, timeout=20) as response:
            if response.status != 200:
                raise Unavailable('unexpected HTTP status')
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise Unavailable('response exceeded its limit')
            return raw, response.headers.get_content_type()
    except OSError:
        raise Unavailable('HTTP request did not complete') from None


def notion(token, endpoint, body=None, method=None):
    raw, _ = read(
        'https://api.notion.com/v1/' + endpoint, limit=8_000_000,
        headers={'Authorization': f'Bearer {token}', 'Notion-Version': '2026-12-01',
                 'Content-Type': 'application/json'},
        method=method or ('POST' if body is not None else 'GET'),
        data=json.dumps(body).encode('utf-8') if body is not None else None,
    )
    try:
        return json.loads(raw)
    except ValueError:
        raise Unavailable('Notion response was not JSON') from None


def get_session(token, page_id):
    return notion(token, f'pages/{page_id}?{PROPERTY_SELECTION}')


def requests(token, data_source, *, include_published):
    approved = {'property': REQUEST, 'checkbox': {'equals': True}}
    filters = approved if include_published else {
        'and': [approved, {'property': RESULT, 'url': {'is_empty': True}}]}
    body = {'filter': filters, 'page_size': 25}
    cursor = None
    while True:
        if cursor is not None:
            body['start_cursor'] = cursor
        response = notion(token, f'data_sources/{data_source}/query?{PROPERTY_SELECTION}', body)
        if response.get('object') != 'list' or not isinstance(response.get('results'), list):
            raise Unavailable('unexpected Notion query response')
        yield from response['results']
        if not response.get('has_more'):
            return
        next_cursor = response.get('next_cursor')
        if not next_cursor or next_cursor == cursor:
            raise Unavailable('Notion pagination did not advance')
        cursor = next_cursor


def card_url(page_id):
    return SITE if page_id == FIRST_CARD else f'{SITE}cards/{page_id}/'


def validate(page, data_source, *, expected_id=None):
    try:
        page_id = uuid.UUID(page['id']).hex
        props = page['properties']
        known_first_url = f'https://{NOTION_SITE}/{FIRST_CARD}' if page_id == FIRST_CARD else ''
        dest = urllib.parse.urlsplit(page.get('public_url') or known_first_url)
        title = ''.join(part['plain_text'] for part in props[TITLE]['title']).strip()
        files = props[IMAGE]['files']
        source = urllib.parse.urlsplit(files[0]['file']['url']) if len(files) == 1 else None
        parent = page['parent']
        share_url = props[RESULT]['url']
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if (page.get('object') != 'page' or page.get('archived') or page.get('in_trash')
            or parent.get('type') != 'data_source_id' or parent.get('data_source_id') != data_source
            or (expected_id is not None and page_id != expected_id)
            or (page_id == FIRST_CARD and title != FIRST_TITLE)
            or props.get(REQUEST, {}).get('checkbox') is not True
            or props[RESULT].get('type') != 'url'
            or (share_url is not None and (share_url != card_url(page_id) or not page.get('public_url')))
            or not title or len(title) > 120
            or any(ord(character) < 32 for character in title)
            or not page.get('last_edited_time')
            or source is None or source.scheme != 'https' or source.netloc != IMAGE_HOST
            or not source.path or dest.scheme != 'https' or dest.netloc != NOTION_SITE
            or not dest.path.rstrip('/').lower().endswith(page_id) or dest.query or dest.fragment):
        return None
    return {'id': page_id, 'title': title, 'destination': dest.geturl(),
            'image_url': source.geturl(), 'image_path': source.path,
            'last_edit': page['last_edited_time'], 'published': share_url is not None}


def same_request(first, current):
    return current is not None and all(first[field] == current[field] for field in (
        'id', 'title', 'destination', 'image_path', 'last_edit', 'published'))


def render(request):
    card = SITE + 'cards/' + request['id'] + '/'
    title = html.escape(request['title'])
    alt = title + '：ココフォリアの盤面'
    return f'''<!doctype html>
<html lang="ja">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <meta property="og:title" content="{title}">
  <meta property="og:description" content="{DESCRIPTION}">
  <meta property="og:url" content="{card}">
  <meta property="og:image" content="{card}board.jpg">
  <meta property="og:image:width" content="1200">
  <meta property="og:image:height" content="600">
  <meta property="og:image:alt" content="{alt}">
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:title" content="{title}">
  <meta name="twitter:description" content="{DESCRIPTION}">
  <meta name="twitter:image" content="{card}board.jpg">
  <meta name="twitter:image:alt" content="{alt}">
</head>
<body>
  <main>
    <h1>{title}</h1>
    <p><a id="notion-link" href="{html.escape(request['destination'])}">Notionで卓報告を開く</a></p>
  </main>
  <script>window.location.replace(document.getElementById('notion-link').href);</script>
</body>
</html>
'''.encode('utf-8')


def board_jpeg(raw):
    from PIL import Image, ImageOps

    Image.MAX_IMAGE_PIXELS = 18_000_000
    try:
        with Image.open(io.BytesIO(raw), formats=('PNG', 'JPEG', 'WEBP')) as original:
            if original.width * original.height > Image.MAX_IMAGE_PIXELS or getattr(original, 'is_animated', False):
                raise ValueError('unsupported board image')
            upright = ImageOps.exif_transpose(original).convert('RGBA')
            thumb = ImageOps.contain(upright, (1200, 600), Image.Resampling.LANCZOS)
            canvas = Image.new('RGB', (1200, 600), (25, 24, 29))
            canvas.paste(thumb, ((1200 - thumb.width) // 2, (600 - thumb.height) // 2), thumb)
            result = io.BytesIO()
            canvas.save(result, 'JPEG', quality=91, optimize=True)
            return result.getvalue()
    except Image.DecompressionBombError:
        raise ValueError('unsupported board image') from None


def versioned_board_url(url, jpg):
    return f'{url}board.jpg?v={hashlib.sha256(jpg).hexdigest()[:16]}'


def already_live(folder, url):
    expected_html = (folder / 'index.html').read_bytes()
    expected_image = (folder / 'board.jpg').read_bytes()
    board_url = versioned_board_url(url, expected_image)
    if board_url.encode('ascii') not in expected_html:
        board_url = url + 'board.jpg'
    try:
        published_html, html_type = read(url, limit=65_536)
        published_image, image_type = read(board_url, limit=2_000_000)
    except Unavailable:
        return False
    return (html_type == 'text/html' and image_type == 'image/jpeg'
            and published_html == expected_html and published_image == expected_image)


def first_card_matches(root, request):
    return (FIRST_BOARD_FILE in request['image_path'].split('/')
            and hashlib.sha256((root / 'board.jpg').read_bytes()).hexdigest() == FIRST_BOARD_SHA
            and request['destination'].encode('utf-8') in (root / 'index.html').read_bytes())


def download_board(request):
    raw, mime = read(request['image_url'], limit=IMAGE_LIMIT)
    if mime not in ('image/png', 'image/jpeg', 'image/webp', 'application/octet-stream'):
        raise ValueError('unsupported image content type')
    return board_jpeg(raw)


def card_files(folder):
    return (folder.is_dir() and not folder.is_symlink()
            and all((folder / name).is_file() and not (folder / name).is_symlink()
                    for name in ('index.html', 'board.jpg')))


def refresh_board(token, data_source, root, request):
    page_id = request['id']
    url = card_url(page_id)
    target = root / 'cards' / page_id
    folder = root if page_id == FIRST_CARD and not target.exists() else target
    if not card_files(folder):
        raise ValueError('published card files are missing')
    if folder == root and first_card_matches(root, request):
        return False
    before_html = (folder / 'index.html').read_bytes()
    before_image = (folder / 'board.jpg').read_bytes()
    if html.escape(request['destination']).encode('utf-8') not in before_html:
        raise ValueError('published card destination changed')
    jpg = download_board(request)
    if jpg == before_image:
        if already_live(folder, url):
            return False
        current = validate(get_session(token, page_id), data_source, expected_id=page_id)
        if not same_request(request, current):
            raise ValueError('Notion request changed before deployment')
        return True

    # Preserve the page URL and its existing title, description and destination.
    board_ref = re.escape((url + 'board.jpg').encode('ascii')) + rb'(?:\?v=[0-9a-f]{16})?(?=")'
    updated_html = before_html
    for tag in (b'property="og:image"', b'name="twitter:image"'):
        prefix = b'<meta ' + tag + b' content="'
        replacement = prefix + versioned_board_url(url, jpg).encode('ascii')
        updated_html, count = re.subn(re.escape(prefix) + board_ref, replacement, updated_html)
        if count != 1:
            raise ValueError('published card image metadata is unexpected')
    current = validate(get_session(token, page_id), data_source, expected_id=page_id)
    if not same_request(request, current):
        raise ValueError('Notion request changed before update')
    target.mkdir(parents=True, exist_ok=True)
    (target / 'board.jpg').write_bytes(jpg)
    (target / 'index.html').write_bytes(updated_html)
    return True


def collect(token, data_source, root, *, create=True):
    pending = []
    held = 0
    needs_deploy = False
    if token:
        for row in requests(token, data_source, include_published=create):
            request = validate(row, data_source)
            if request is None:
                held += 1
                continue
            if request['published']:
                if create:
                    try:
                        needs_deploy |= refresh_board(token, data_source, root, request)
                    except (Unavailable, ValueError):
                        held += 1
                continue
            if request['id'] == FIRST_CARD:
                if (not (root / 'cards' / FIRST_CARD).exists()
                        and first_card_matches(root, request) and already_live(root, SITE)):
                    pending.append({'id': FIRST_CARD, 'last_edit': request['last_edit'],
                                    'sha256': FIRST_BOARD_SHA})
                else:
                    held += 1
                continue
            folder = root / 'cards' / request['id']
            if not create and not folder.exists():
                continue
            try:
                jpg = download_board(request)
            except (Unavailable, OSError, ValueError):
                held += 1
                continue
            page_id = request['id']
            planned_html = render(request)
            if folder.exists() and any(
                not (folder / name).is_file() or (folder / name).read_bytes() != content
                for name, content in (('index.html', planned_html), ('board.jpg', jpg))
            ):
                held += 1
                continue
            current = validate(get_session(token, page_id), data_source, expected_id=page_id)
            if not same_request(request, current):
                held += 1
                continue
            if not folder.exists():
                folder.parent.mkdir(exist_ok=True)
                with tempfile.TemporaryDirectory(dir=root) as temporary:
                    generated = Path(temporary) / page_id
                    generated.mkdir()
                    (generated / 'index.html').write_bytes(planned_html)
                    (generated / 'board.jpg').write_bytes(jpg)
                    generated.rename(folder)
            url = SITE + 'cards/' + page_id + '/'
            needs_deploy |= not already_live(folder, url)
            pending.append({'id': page_id, 'last_edit': request['last_edit'],
                            'sha256': hashlib.sha256(jpg).hexdigest()})
    return pending, held, needs_deploy


def confirm(token, data_source, root, pending):
    confirmed = 0
    for receipt in pending:
        page_id = uuid.UUID(receipt['id']).hex
        folder = root if page_id == FIRST_CARD else root / 'cards' / page_id
        url = SITE if page_id == FIRST_CARD else SITE + 'cards/' + page_id + '/'
        if hashlib.sha256((folder / 'board.jpg').read_bytes()).hexdigest() != receipt['sha256']:
            continue
        if not already_live(folder, url):
            continue
        current = validate(get_session(token, page_id), data_source, expected_id=page_id)
        if not current or current['published'] or current['last_edit'] != receipt['last_edit']:
            continue
        if page_id == FIRST_CARD and not first_card_matches(root, current):
            continue
        if page_id != FIRST_CARD and render(current) != (folder / 'index.html').read_bytes():
            continue
        try:
            notion(token, f'pages/{page_id}', {'properties': {RESULT: {'url': url}}}, 'PATCH')
        except Unavailable:
            pass  # Set the same URL only after a later read proves the previous value is absent.
        readback = get_session(token, page_id)
        if (uuid.UUID(readback['id']).hex == page_id
                and readback.get('parent', {}).get('data_source_id') == data_source
                and readback.get('properties', {}).get(RESULT, {}).get('url') == url):
            confirmed += 1
    return confirmed


def bundle(root, target):
    target.mkdir()
    original_update = root / 'cards' / FIRST_CARD
    original = original_update if original_update.exists() else root
    if not card_files(original):
        raise ValueError('invalid original card files')
    for name in ('index.html', 'board.jpg'):
        shutil.copyfile(original / name, target / name)
    if not (root / 'cards').exists():
        return
    for entry in sorted((root / 'cards').iterdir()):
        if entry.is_symlink() or not entry.is_dir() or not re.fullmatch(r'[0-9a-f]{32}', entry.name):
            raise ValueError('unexpected card path')
        if entry == original_update:
            continue
        directory = target / 'cards' / entry.name
        directory.mkdir(parents=True)
        for name in ('index.html', 'board.jpg'):
            source = entry / name
            if source.is_symlink():
                raise ValueError('unexpected public file link')
            shutil.copyfile(source, directory / name)


def main():
    root = Path.cwd()
    token = os.environ.get('NOTION_TOKEN')
    data_source = str(uuid.UUID(os.environ['NOTION_DATA_SOURCE_ID'])) if token else None
    manifest = Path(os.environ['RUNNER_TEMP']) / 'notion-card-requests.json'
    if sys.argv[1] == 'collect':
        pending, held, deploy = collect(token, data_source, root)
        manifest.write_text(json.dumps(pending), encoding='utf-8')
        with Path(os.environ['GITHUB_OUTPUT']).open('a', encoding='utf-8') as output:
            output.write(f'deploy={str(deploy).lower()}\n')
        print(f'発行候補 {len(pending)} 件、保留 {held} 件')
    elif sys.argv[1] == 'bundle':
        bundle(root, Path(os.environ['RUNNER_TEMP']) / 'notion-card-site')
    elif sys.argv[1] == 'confirm':
        pending = json.loads(manifest.read_text(encoding='utf-8'))
        confirmed = confirm(token, data_source, root, pending) if pending and token else 0
        print(f'Notion URL書戻し確認 {confirmed}/{len(pending)} 件')
    elif sys.argv[1] == 'confirm-live':
        pending, held, _ = collect(token, data_source, root, create=False)
        confirmed = confirm(token, data_source, root, pending) if pending and token else 0
        print(f'Notion URL書戻し確認 {confirmed}/{len(pending)} 件、保留 {held} 件')
    else:
        raise ValueError('unknown command')


if __name__ == '__main__':
    try:
        main()
    except (Unavailable, KeyError, ValueError, OSError):
        sys.exit('共有カード処理は結果を確認できないため停止しました。')
