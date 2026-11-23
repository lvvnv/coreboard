from flask import abort, make_response, redirect, render_template, request, url_for
from werkzeug.exceptions import TooManyRequests
import threading
import time

import pandas as pd


def register(app):
    import app as botapp
    globals()['botapp'] = botapp
    app.add_url_rule('/', 'index', index)
    app.add_url_rule('/<set_name>/board', 'board', _top_view('world'))
    app.add_url_rule('/<set_name>/board/rc', 'board_rc', _top_view('world', rc_only=True))
    app.add_url_rule('/<set_name>/board/player/<name>', 'world_player',
                     _player_view('world'))
    app.add_url_rule('/<set_name>/country', 'country', country_view)
    app.add_url_rule('/<set_name>/levels', 'levels', levels_view)
    app.add_url_rule('/<set_name>/try', 'try', try_view)
    app.add_url_rule('/<set_name>/trynew', 'trynew', trynew_view)
    app.add_url_rule('/<set_name>/search', 'search', search_view)
    app.add_url_rule('/healthz', 'health', health_view)
    app.add_url_rule('/favicon.ico', 'favicon', favicon_view)
    app.add_url_rule('/req', 'req', req_view, methods=['GET', 'POST'])
    app.add_url_rule('/rules', 'rules', rules_view)
    app.register_error_handler(404, _not_found)
    app.register_error_handler(400, _bad_request)
    app.register_error_handler(429, _too_many)
    app.before_request(_rate_limit)


def _not_found(e):
    return render_template('404.html', sets=_sets_nav()), 404


def _bad_request(e):
    return render_template('400.html', sets=_sets_nav(),
                           message=e.description), 400


def _too_many(e):
    # Keep headers given to abort(), e.g. Retry-After on rate-limited pages.
    response = make_response(
        render_template('429.html', sets=_sets_nav(), message=e.description), 429)
    for key, value in e.get_headers():
        response.headers[key] = value
    return response


def _sets_nav():
    return [(n, botapp._set_label(ds)) for n, ds in botapp._ordered_sets()]


def _valid_set(set_name):
    if set_name not in botapp.SETS:
        abort(404)
    return set_name


_country_cache = {}
_COUNTRY_CACHE_MAX = 5000


def _country(raw):
    # get_country_info() does a pycountry fuzzy search; the country set is
    # small and stable, so cache across requests (not just within one).
    # Cleared wholesale when it grows past the cap (user-supplied /country
    # queries are the only unbounded input).
    cached = _country_cache.get(raw)
    if cached is None:
        if len(_country_cache) >= _COUNTRY_CACHE_MAX:
            _country_cache.clear()
        cached = botapp.get_country_info(raw)
        _country_cache[raw] = cached
    return cached


def _records(row):
    """Record strings; if a cell contains 'text|url', render text as a link to url."""
    out = []
    for i in range(1, botapp.FORMULA_NUM + 1):
        v = row[f'level{i}']
        if v != botapp.no_level:
            v = str(v)
            if '|' in v:
                text, url = v.split('|', 1)
                out.append({'text': text, 'url': url})
            else:
                out.append({'text': v, 'url': None})
    return out


def _normalize_row(row):
    # dict access instead of ~7 pandas scalar lookups per row
    for i in range(1, botapp.RECORDS_NUM + 1):
        v = row.get(f'level{i}')
        row[f'level{i}'] = botapp.no_level if (v is None or not pd.notna(v)) else str(v)
    return row


def _level_names():
    names = set()
    if 'level' in botapp.levels.columns:
        for v in botapp.levels['level']:
            if pd.notna(v) and str(v).strip() not in ('', '0'):
                names.add(str(v).strip())
    if 'splevel' in botapp.special_levels.columns:
        for v in botapp.special_levels['splevel']:
            if pd.notna(v) and str(v).strip():
                names.add(str(v).strip())
    return sorted(names)


def _top_row(rank, row, points=None):
    info = _country(row['country'])
    if points is None:
        points = botapp.main_formula(botapp.get_places(row, botapp.RECORDS_NUM))
    return {
        'rank': rank,
        'player': row['player'],
        'id': row.get('id', ''),
        'flag': info['flag'],
        'country_ru': info['russian_name'],
        'country_en': info['english_name'],
        'points': f"{points:.2f}",
        'records': _records(row),
    }


def _parse_range(args, n, default_end, err1, err2):
    f, t = args.get('from'), args.get('to')
    if n == 0:
        return 0, 0
    single = f is not None and t is None
    try:
        begin = int(f) - 1 if f is not None else 0
        end = int(t) if t is not None else default_end
    except (TypeError, ValueError):
        abort(400, err1 if single else err2)
    if end < 1 or end > n or begin < 0 or begin >= n or begin >= end:
        abort(400, err1 if single else err2)
    return begin, end


def _top_view(which, rc_only=False):
    def view(set_name):
        _valid_set(set_name)
        args = request.args
        with botapp.data_lock:
            with botapp.use_set(set_name):
                top = botapp.world
                if rc_only:
                    top = top[top['in_rc'] == 'Yes']
                n = len(top)
                err1 = err2 = "Wrong numbers for command"
                title = 'Топ РК' if rc_only else 'Board'
                begin, end = _parse_range(args, n, n, err1, err2)
                label = botapp._set_label(botapp.SETS[set_name])
                key = ('top', which, set_name, begin, end, rc_only)

                def build():
                    # Slice + scoring live inside _cached so a warm hit skips
                    # them; score_frame does an astype(str) per level column.
                    sl = top.iloc[begin:end]
                    pts = botapp.score_frame(sl)
                    rows = [_top_row(begin + k + 1, _normalize_row(r), pts[k])
                            for k, r in enumerate(sl.to_dict('records'))]
                    return render_template(
                        'top.html', sets=_sets_nav(), set_name=set_name,
                        label=botapp._set_label(botapp.SETS[set_name]), title=title,
                        rc_only=rc_only, rows=rows,
                        total=n, begin=begin, end=end, which=which)

                return _cached(key, build)
    view.__name__ = f'{which}_top_view'
    return view


def _player_view(which):
    def view(set_name, name):
        _valid_set(set_name)
        bilingual = (which == 'world')
        with botapp.data_lock:
            with botapp.use_set(set_name):
                top = botapp.world
                # Look up by player id
                try:
                    pid = int(name)
                    matches = top.loc[top['id'] == pid]
                    if matches.empty:
                        abort(404)
                    index = matches.index[0]
                except (ValueError, TypeError):
                    abort(404)
                if index is None or index < 0 or index >= len(top):
                    abort(404)
                key = ('player', which, set_name, pid)
                # Points/records/country are computed inside _cached().
                def build():
                    prow = _normalize_row(top.iloc[index].to_dict())
                    info = _country(prow['country'])
                    best = prow['best_place']
                    if pd.isna(best):
                        best = '-'
                    country_num = botapp.place_in_country(top.loc[index])
                    rc_num = None
                    if str(prow.get('in_rc', '')).lower() == 'yes':
                        rc_top = top[top['in_rc'] == 'Yes'].reset_index(drop=True)
                        rc_match = rc_top.loc[rc_top['id'] == pid]
                        if not rc_match.empty:
                            rc_num = int(rc_match.index[0]) + 1
                    return render_template(
                        'player.html',
                        sets=_sets_nav(),
                        set_name=set_name,
                        label=botapp._set_label(botapp.SETS[set_name]),
                        bilingual=bilingual,
                        player=prow['id'],
                        player_name=prow['player'],
                        flag=info['flag'],
                        country_ru=info['russian_name'],
                        country_en=info['english_name'],
                        place=index + 1,
                        top_label='мира',
                        country_num=country_num if country_num is not None else '-',
                        best_place=best,
                        points=f"{botapp.main_formula(botapp.get_places(prow, botapp.RECORDS_NUM)):.2f}",
                        records=_records(prow),
                        rc_num=rc_num)
                return _cached(key, build)
    view.__name__ = f'{which}_player_view'
    return view


def index():
    with botapp.data_lock:
        def build():
            cards = []
            for name, ds in botapp._ordered_sets():
                with botapp.use_set(name):
                    cards.append({
                        'name': name,
                        'label': botapp._set_label(ds),
                        'levels': len(botapp.levels),
                        'world': len(botapp.world),
                    })
            return render_template('sets.html', sets=_sets_nav(), cards=cards)
        return _cached(('index',), build)


def _country_choices():
    """Countries present in the active set, one entry each, with player counts.

    The stored country column holds several spellings of the same country
    ('Россия' and 'Russia', 'hr' and 'Хорватия'), so entries are grouped by the
    country they resolve to - otherwise the dropdown shows the same country
    once per spelling. Only countries that actually occur are offered, so the
    list stays as long as the data instead of the whole country list.
    """
    pairs = set()
    top = botapp.world
    if top is not None and 'country' in top.columns:
        sub = top.loc[top['country'].notna(), ['player', 'country']]
        for player, country in zip(sub['player'].astype(str), sub['country'].astype(str)):
            pairs.add((player, country))
    groups = {}
    for _, raw in pairs:
        info = _country(raw)
        key = info['russian_name'] if info['flag'] else raw.strip().lower()
        group = groups.setdefault(key, {'n': 0, 'spellings': {}})
        group['n'] += 1
        group['spellings'][raw] = group['spellings'].get(raw, 0) + 1
    out = []
    for key, group in groups.items():
        # Show the most common spelling, so a placeholder like 'Неизвестно'
        # keeps its usual capitalisation.
        raw = max(group['spellings'], key=group['spellings'].get)
        info = _country(raw)
        out.append({
            'value': info['russian_name'] if info['flag'] else raw,
            'label': f"{info['flag']}{info['english_name']}" if info['flag'] else raw,
            'n': group['n'],
        })
    out.sort(key=lambda d: d['label'])
    return out


def country_view(set_name):
    _valid_set(set_name)
    q = botapp._strip_zalgo(request.args.get('name', '').strip())
    err = botapp._check_query(q)
    if err:
        abort(400, err)

    def build():
        rows, resolved = [], None
        with botapp.use_set(set_name):
            countries = _country_choices()
            if q:
                info = _country(q)
                resolved = f"{info['flag']}{info['english_name']}"
                top = botapp.country_top(info['russian_name'])
                w_names = set(botapp.world['player'].astype(str).str.lower())
                pts = botapp.score_frame(top)
                for k, r in enumerate(top.to_dict('records')):
                    d = _top_row(k + 1, _normalize_row(r), pts[k])
                    low = str(d['player']).lower()
                    d['ptop'] = 'world' if low in w_names else None
                    rows.append(d)
        # An old link may name a country this board does not have: keep it
        # selectable so the query stays visible instead of silently resetting.
        if q and not any(c['value'] == q for c in countries):
            info = _country(q)
            countries.insert(0, {'value': q,
                                 'label': f"{info['flag']}{info['english_name'] or q}",
                                 'n': 0})
        return render_template('country.html', sets=_sets_nav(), set_name=set_name,
                               label=botapp._set_label(botapp.SETS[set_name]),
                               q=q, resolved=resolved, rows=rows, countries=countries)

    with botapp.data_lock:
        return _cached(('country', set_name, q), build)


def levels_view(set_name):
    _valid_set(set_name)

    def build():
        with botapp.use_set(set_name):
            levels, num = botapp.levels, botapp.levels_num
            challenge = bool(botapp.CHALLENGE_MSG)
            limit = min(len(levels), num)
            items = []
            for pos in range(limit):
                row = levels.iloc[pos]
                lname = row['level'] if 'level' in row.index and pd.notna(row['level']) else '?'
                items.append({
                    'pos': pos + 1,
                    'name': lname,
                    'T': botapp._format_percent_value(row['T'] if 'T' in row.index else None),
                    't': botapp._format_percent_value(row['t'] if 't' in row.index else None),
                })
            specials = []
            level_to_index = getattr(botapp, 'level_to_index', {})
            for _, row in botapp.special_levels.iterrows():
                sp = row['splevel'] if 'splevel' in row.index and pd.notna(row['splevel']) else '?'
                normal = row['level'] if 'level' in row.index and pd.notna(row['level']) else '?'
                num = (level_to_index.get(normal) + 1) if normal != '?' and level_to_index.get(normal) is not None else None
                specials.append({
                    'sp': sp,
                    'num': num if num is not None else '-',
                    'normal': normal,
                    'T': botapp._format_percent_value(row['T'] if 'T' in row.index else None),
                    't': botapp._format_percent_value(row['t'] if 't' in row.index else None),
                })
            return render_template(
                'levels.html', sets=_sets_nav(), set_name=set_name,
                label=botapp._set_label(botapp.SETS[set_name]),
                items=items, specials=specials,
                challenge=challenge)

    with botapp.data_lock:
        return _cached(('levels', set_name), build)


_TRY_ERRMSG = "Wrong command format\n\nНеверный формат команды"
_TRY_ERRMSG_EN = "Wrong command format"
_TRY_NOTFOUND = "Player not found / no record counted\n\nИгрок не найден / ни один рекорд не засчитан"
_TRY_NOTFOUND_EN = "Player not found / no record counted"


def _simulate(which, player_name, records, blank, rc_only=False):
    top = botapp.world
    if rc_only:
        top = top[top['in_rc'] == 'Yes']
    num = botapp.RECORDS_NUM
    work = top.copy()
    if blank:
        new_id = int(work['id'].max()) + 1 if work['id'].notna().any() else 1
        row = [player_name] + [botapp.no_level] * num + ['Неизвестно', len(work) + 1, 'Yes' if rc_only else '', new_id]
        work.loc[len(work)] = row
    out = ""
    changed = None
    for record in records:
        if botapp.find_level_place(record) == botapp.levels_num:
            continue
        try:
            idx = work.loc[work['player'].str.lower() == player_name.lower()].index[0]
            player = work.loc[idx]
            player, status = botapp._prepare_player_for_record(player, record, num)
            if status == 'duplicate':
                raise IndexError()
            changed = botapp.sort_records(player, new_record=record)
            work.loc[idx] = changed
        except IndexError:
            pass
    # Only the rank after the last counted record is reported, so the top is
    # sorted once here instead of once per record (sort_list rescans every row).
    if changed is not None:
        work = botapp.sort_list(work)
        new_index = work.loc[work['player'].str.lower() == changed['player'].lower()].index[0]
        out = botapp.format_response(new_index, changed, num)
    return out


def _run_try(combined, fixed_name, rc_only=False):
    # Mirrors try_command / try_new_command parsing exactly: split on ',',
    # first item is the name (or the fixed 'Player'), rest are records.
    if not combined.strip():
        return {'ws': '', 'err': _TRY_ERRMSG, 'rc_only': rc_only}
    if fixed_name is None:
        items = [el.strip() for el in combined.split(',')]
        player_name, raw = items[0], items[1:]
    else:
        player_name = fixed_name
        raw = [el.strip() for el in combined.split(',')]
    records = [botapp.normalize_record(r) for r in raw if r.strip()]
    err = botapp._check_try_input(player_name, records)
    if err:
        return {'ws': '', 'err': err, 'rc_only': rc_only}
    ws = _simulate('world', player_name, records, blank=fixed_name is not None, rc_only=rc_only)
    return {'ws': ws, 'err': None, 'rc_only': rc_only}


def _try_result_context(result):
    if result is None:
        return {}
    ctx = {'err': None, 'ws': None, 'notfound': False}
    if result['err']:
        ctx['err'] = _TRY_ERRMSG_EN if result['err'] == _TRY_ERRMSG else result['err']
        return ctx
    if result['ws']:
        ctx['ws'] = [p for p in result['ws'].split('\n') if p]
    if not result['ws']:
        ctx['notfound'] = True
    return ctx


def try_view(set_name):
    _valid_set(set_name)
    player = botapp._strip_zalgo(request.args.get('player', ''))
    records = botapp._strip_zalgo(request.args.get('records', ''))
    rc_only = request.args.get('rc', '0') == '1'
    result = None
    with botapp.data_lock:
        with botapp.use_set(set_name):
            level_names = _level_names()
            if 'player' in request.args or 'records' in request.args:
                result = _run_try(f"{player},{records}", None, rc_only=rc_only)
            key = ('try', set_name, player, records, rc_only)
            return _cached(key, lambda: render_template('try.html', sets=_sets_nav(), set_name=set_name,
                                                        label=botapp._set_label(botapp.SETS[set_name]),
                                                        mode='try', player=player, records=records,
                                                        level_names=level_names, rc_only=rc_only,
                                                        **_try_result_context(result)))


def trynew_view(set_name):
    _valid_set(set_name)
    records = botapp._strip_zalgo(request.args.get('records', ''))
    rc_only = request.args.get('rc', '0') == '1'
    result = None
    with botapp.data_lock:
        with botapp.use_set(set_name):
            level_names = _level_names()
            if 'records' in request.args:
                result = _run_try(records, 'Player', rc_only=rc_only)
            key = ('trynew', set_name, records, rc_only)
            return _cached(key, lambda: render_template('try.html', sets=_sets_nav(), set_name=set_name,
                                                        label=botapp._set_label(botapp.SETS[set_name]),
                                                        mode='trynew', player='Player', records=records,
                                                        level_names=level_names, rc_only=rc_only,
                                                        **_try_result_context(result)))


def rules_view():
    return render_template('rules.html', sets=_sets_nav())


def health_view():
    return {'status': 'ok', 'sets': sorted(botapp.SETS)}


def favicon_view():
    return botapp.app.send_static_file('favicon.ico')


_REQ_LIMIT = 10
_REQ_WINDOW = 3600
# Global ceiling: protects requests.txt from a flood (many IPs / a botnet)
# without putting normal users on one shared-IP bucket.
_REQ_GLOBAL_LIMIT = 100
_req_posts = {}
_req_all = []


def _client_key():
    """Identify the visitor for rate limiting.

    request.remote_addr is often a single proxy address on shared hosting
    (and mobile carriers put many users behind one CGNAT address), so every
    visitor would otherwise share one bucket. Prefer the leftmost entry of
    X-Forwarded-For, which is the real client, and fall back to the socket
    peer. Spoofable by a determined client: an abuse guard, not auth.
    """
    fwd = request.headers.get('X-Forwarded-For', '')
    if fwd:
        first = fwd.split(',')[0].strip()
        if first:
            return first
    return request.remote_addr or 'unknown'


# Burst control for page requests. The site and the Telegram webhook share one
# worker, so a burst of heavy pages delays webhook replies; the site-wide cap
# is the part that actually protects the bot (the per-IP cap is spoofable and
# shared IPs share a bucket, which is why it is generous).
_RATE_WINDOW = 1.0
_RATE_PER_IP = 2
_RATE_GLOBAL = 20
_RATE_PRUNE_ABOVE = 512
_rate_lock = threading.Lock()
_rate_hits = {}
_rate_all = []
# Never limited: Telegram, static assets, favicon and unmatched URLs.
_RATE_EXEMPT = {'webhook', 'static', 'favicon'}


def _rate_limit():
    if request.endpoint is None or request.endpoint in _RATE_EXEMPT:
        return
    key = _client_key()
    now = time.time()
    with _rate_lock:
        _rate_all[:] = [t for t in _rate_all if now - t < _RATE_WINDOW]
        hits = [t for t in _rate_hits.get(key, []) if now - t < _RATE_WINDOW]
        if len(hits) >= _RATE_PER_IP or len(_rate_all) >= _RATE_GLOBAL:
            # abort(429, ..., headers=...) is not supported by Werkzeug's
            # _RetryAfter; retry_after is the supported way to set the header.
            exc = TooManyRequests('Too many requests, try later')
            exc.retry_after = 1
            raise exc
        hits.append(now)
        _rate_all.append(now)
        _rate_hits[key] = hits
        if len(_rate_hits) > _RATE_PRUNE_ABOVE:
            for stale in [k for k, v in _rate_hits.items()
                          if not any(now - t < _RATE_WINDOW for t in v)]:
                _rate_hits.pop(stale, None)

# Response cache: TTL-only (staleness ≤ _PAGE_TTL after an admin /save is
# accepted). All access happens under data_lock (single-lock discipline).
# Keys always include the set name. Never used for req form/POST, 4xx/429.
_PAGE_TTL = 60
_PAGE_MAX = 100
_page_cache = {}


def _cached(key, build):
    now = time.time()
    hit = _page_cache.get(key)
    if hit and now - hit[0] < _PAGE_TTL:
        return hit[1]
    html = build()
    if len(_page_cache) >= _PAGE_MAX:
        _page_cache.pop(next(iter(_page_cache)))
    _page_cache[key] = (now, html)
    return html


def req_view():
    # Global (not per-set): proposals go to the shared requests.txt.
    if request.method == 'POST':
        return _req_submit()
    done = request.args.get('done') == '1'
    return render_template('req.html', sets=_sets_nav(),
                           done=done, name='', prompt=False)


def _req_submit():
    form = request.form
    if (form.get('website_url') or '').strip():
        return redirect(url_for('req', done=1), code=303)
    raw_name = (form.get('name') or '').strip()
    name = botapp._strip_zalgo(raw_name)[:50] or 'web'
    text = botapp._strip_zalgo((form.get('text') or '').strip())
    if not text:
        return render_template(
            'req.html', sets=_sets_nav(),
            done=False, name=raw_name, prompt=True,
            prompt_text='Please type your request:'), 200
    key = _client_key()
    with botapp.data_lock:
        now = time.time()
        _req_all[:] = [t for t in _req_all if now - t < _REQ_WINDOW]
        if len(_req_all) >= _REQ_GLOBAL_LIMIT:
            abort(429, 'Too many requests, try later')
        kept = [t for t in _req_posts.get(key, []) if now - t < _REQ_WINDOW]
        if len(kept) >= _REQ_LIMIT:
            abort(429, 'Too many requests, try later')
        kept.append(now)
        _req_posts[key] = kept
        _req_all.append(now)
        for stale in [k for k, v in _req_posts.items()
                      if not any(now - t < _REQ_WINDOW for t in v)]:
            _req_posts.pop(stale, None)
        clean = text[:500].replace('\r\n', '\n').replace('\r', '\n').replace('\n', ' / ')
        with open(botapp.req_path, 'a', encoding='utf-8') as f:
            f.write(f"{name} (web): {clean}\n")
    return redirect(url_for('req', done=1), code=303)


_SEARCH_CAP = 50


def search_view(set_name):
    _valid_set(set_name)
    q = botapp._strip_zalgo(request.args.get('q', '').strip())
    err = botapp._check_query(q)
    if err:
        abort(400, err)

    def build():
        players, levels_hits = [], []
        truncated = False
        if q:
            with botapp.use_set(set_name):
                m = q.lower()
                with botapp.use_set(set_name):
                    top = botapp.world
                    mask = top['player'].astype(str).str.lower().str.contains(m, na=False, regex=False)
                    for idx in top[mask].index:
                        pname = str(top.loc[idx, 'player'])
                        players.append({'name': pname, 'id': int(top.loc[idx, 'id']), 'which': 'world',
                                        'rank': int(idx) + 1,
                                        'prefix': pname.lower().startswith(m)})
                        if len(players) >= _SEARCH_CAP:
                            break
                players.sort(key=lambda h: (not h['prefix'], h['rank']))
                truncated = len(players) >= _SEARCH_CAP
                lmask = botapp.levels['level'].astype(str).str.lower().str.contains(m, na=False, regex=False)
                level_to_index = getattr(botapp, 'level_to_index', {})
                for idx in botapp.levels[lmask].index:
                    levels_hits.append({'num': int(idx) + 1,
                                        'name': str(botapp.levels.loc[idx, 'level'])})
                if 'splevel' in botapp.special_levels.columns:
                    smask = botapp.special_levels['splevel'].astype(str).str.lower().str.contains(m, na=False, regex=False)
                    for _, row in botapp.special_levels[smask].iterrows():
                        normal = str(row['level']) if 'level' in row.index and pd.notna(row['level']) else None
                        levels_hits.append({'num': (level_to_index.get(normal) + 1) if normal and level_to_index.get(normal) is not None else None,
                                            'name': str(row['splevel'])})
        return render_template('search.html', sets=_sets_nav(), set_name=set_name,
                               label=botapp._set_label(botapp.SETS[set_name]),
                               q=q, players=players,
                               levels_hits=levels_hits, truncated=truncated)

    with botapp.data_lock:
        return _cached(('search', set_name, q), build)
