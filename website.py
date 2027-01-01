from flask import abort, make_response, redirect, render_template, request, url_for, g, session
from werkzeug.exceptions import TooManyRequests

import threading
import time
import hashlib
import hmac

import pandas as pd
import os


from website_translations import t

def register(app):
    import app as botapp
    globals()['botapp'] = botapp

    # ---- Language resolution -------------------------------------------------
    # Priority: ?lang= URL param > cookie > default 'en'
    # When ?lang= is provided, the value is stored in a cookie for persistence.

    @app.before_request
    def _resolve_lang():
        lang = request.args.get('lang')
        if lang not in ('en', 'ru'):
            lang = request.cookies.get('lang', 'en')
        g.lang = lang

    @app.after_request
    def _set_lang_cookie(response):
        lang = request.args.get('lang')
        if lang in ('en', 'ru'):
            response.set_cookie('lang', lang, max_age=365 * 24 * 60 * 60)
        return response

    # Expose translation function and current lang to Jinja2
    app.jinja_env.globals['t'] = t
    app.jinja_env.globals['g'] = g
    app.jinja_env.globals['bot_username'] = botapp.BOT_USERNAME
    app.jinja_env.globals['dev_login_enabled'] = os.environ.get('FLASK_ENV') == 'development'

    # ---- Admin / Telegram OAuth ---------------------------------------------
    _OAUTH_MAX_AGE = 86400  # 24 hours

    app.secret_key = os.environ.get('ADMIN_SECRET_KEY') or os.urandom(32)

    def _verify_telegram_oauth(data, bot_token):
        """Verify Telegram Login Widget payload.

        Returns the Telegram user id on success, None on failure.
        """
        received_hash = data.get('hash', '')
        if not received_hash or not bot_token:
            return None

        check_items = {k: v for k, v in data.items() if k != 'hash'}
        data_check_string = '\n'.join(
            f"{k}={v}" for k, v in sorted(check_items.items())
        )
        secret_key = hashlib.sha256(bot_token.encode()).digest()
        calculated_hash = hmac.new(
            secret_key, data_check_string.encode(), hashlib.sha256
        ).hexdigest()

        if not hmac.compare_digest(calculated_hash, received_hash):
            return None

        auth_date = int(data.get('auth_date', 0) or 0)
        if abs(time.time() - auth_date) > _OAUTH_MAX_AGE:
            return None

        return int(data.get('id', 0) or 0)

    def _require_admin(view_func):
        from functools import wraps

        @wraps(view_func)
        def wrapped(*args, **kwargs):
            if _current_admin_id() not in botapp.ADMINS:
                return redirect(url_for('admin_login'))
            return view_func(*args, **kwargs)
        return wrapped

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
    app.add_url_rule('/admin', 'admin', _require_admin(admin_view))
    app.add_url_rule('/admin/login', 'admin_login', admin_login, methods=['GET', 'POST'])
    app.add_url_rule('/admin/logout', 'admin_logout', admin_logout)
    app.add_url_rule('/admin/exec', 'admin_exec', admin_exec, methods=['POST'])
    app.add_url_rule('/admin/log', 'admin_log', admin_log, methods=['GET'])
    app.add_url_rule('/dev-login', 'dev_login', dev_login, methods=['GET', 'POST'])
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
    return [(n, botapp._set_label(ds, g.lang)) for n, ds in botapp._ordered_sets()]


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
                err1 = err2 = t('err_wrong_numbers', g.lang)
                title = t('top_title_rc' if rc_only else 'top_title_full', g.lang)
                begin, end = _parse_range(args, n, n, err1, err2)
                label = botapp._set_label(botapp.SETS[set_name], g.lang)
                key = ('top', which, set_name, begin, end, rc_only, g.lang)

                def build():
                    # Slice + scoring live inside _cached so a warm hit skips
                    # them; score_frame does an astype(str) per level column.
                    sl = top.iloc[begin:end]
                    pts = botapp.score_frame(sl)
                    rows = [_top_row(begin + k + 1, _normalize_row(r), pts[k])
                            for k, r in enumerate(sl.to_dict('records'))]
                    return render_template(
                        'top.html', sets=_sets_nav(), set_name=set_name,
                        label=botapp._set_label(botapp.SETS[set_name], g.lang), title=title,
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
                key = ('player', which, set_name, pid, g.lang)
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
                        label=botapp._set_label(botapp.SETS[set_name], g.lang),
                        bilingual=bilingual,
                        player=prow['id'],
                        player_name=prow['player'],
                        flag=info['flag'],
                        country_ru=info['russian_name'],
                        country_en=info['english_name'],
                        place=index + 1,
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
                        'label': botapp._set_label(ds, g.lang),
                        'levels': len(botapp.levels),
                        'world': len(botapp.world),
                    })
            return render_template('sets.html', sets=_sets_nav(), cards=cards)
        return _cached(('index', g.lang), build)


def _country_choices():
    """Countries present in the active set, one entry each, with player counts.

    The stored country column holds several spellings of the same country, so entries are grouped by the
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
        # Show the most common spelling, so a placeholder keeps its usual capitalisation.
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
                top = botapp.country_top(q)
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
                               label=botapp._set_label(botapp.SETS[set_name], g.lang),
                               q=q, resolved=resolved, rows=rows, countries=countries)

    with botapp.data_lock:
        return _cached(('country', set_name, q, g.lang), build)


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
                label=botapp._set_label(botapp.SETS[set_name], g.lang),
                items=items, specials=specials,
                challenge=challenge)

    with botapp.data_lock:
        return _cached(('levels', set_name, g.lang), build)


_TRY_ERRMSG_KEY = 'err_wrong_form'


def _simulate(which, player_name, records, blank, rc_only=False):
    top = botapp.world
    if rc_only:
        top = top[top['in_rc'] == 'Yes']
    num = botapp.RECORDS_NUM
    work = top.copy()
    if blank:
        new_id = int(work['id'].max()) + 1 if work['id'].notna().any() else 1
        row = [player_name] + [botapp.no_level] * num + ['Unknown', len(work) + 1, 'Yes' if rc_only else '', new_id]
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
        pts = botapp.main_formula(botapp.get_places(changed, num))
        points_limit = botapp.SETS[botapp._current_set_name].cfg.get('POINTS_LIMIT')
        place_override = "Above points limit:" if (points_limit is not None and pts > points_limit) else None
        out = botapp.format_response(new_index, changed, num, place_override=place_override)
    return out


def _run_try(combined, fixed_name, rc_only=False):
    # Mirrors try_command / try_new_command parsing exactly: split on ',',
    # first item is the name (or the fixed 'Player'), rest are records.
    if not combined.strip():
        return {'ws': '', 'err': _TRY_ERRMSG_KEY, 'rc_only': rc_only}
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
        ctx['err'] = t(result['err'], g.lang)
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
            key = ('try', set_name, player, records, rc_only, g.lang)
            return _cached(key, lambda: render_template('try.html', sets=_sets_nav(), set_name=set_name,
                                                        label=botapp._set_label(botapp.SETS[set_name], g.lang),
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
            key = ('trynew', set_name, records, rc_only, g.lang)
            return _cached(key, lambda: render_template('try.html', sets=_sets_nav(), set_name=set_name,
                                                        label=botapp._set_label(botapp.SETS[set_name], g.lang),
                                                        mode='trynew', player='Player', records=records,
                                                        level_names=level_names, rc_only=rc_only,
                                                        **_try_result_context(result)))


def rules_view():
    return render_template('rules.html', sets=_sets_nav())


_LOG_TAIL_LINES = 1000


def _read_log_lines():
    """Read the last _LOG_TAIL_LINES INFO lines from log.txt."""
    lines = []
    try:
        with open(botapp.log_path, 'r', encoding='utf-8') as f:
            lines = [line for line in f.readlines()[-_LOG_TAIL_LINES:]
                     if '[INFO]' in line]
    except FileNotFoundError:
        lines = []
    return lines


def admin_view():
    # Telegram OAuth verification placeholder.
    # When the Telegram Login Widget is implemented, verify the signed
    # payload here; reject unauthenticated requests with 403.
    return render_template('admin.html', sets=_sets_nav(), log_lines=_read_log_lines())


def admin_login():
    if request.method == 'GET':
        return render_template('admin_login.html', sets=_sets_nav())
    data = request.get_json(silent=True) or request.form
    telegram_id = _verify_telegram_oauth(data, botapp.TOKEN)
    if telegram_id is None:
        return {'error': 'Invalid OAuth data'}, 403
    if telegram_id not in botapp.ADMINS:
        return {'error': 'Not an admin'}, 403
    session['telegram_id'] = telegram_id
    username = data.get('username') or ''
    first = data.get('first_name') or ''
    last = data.get('last_name') or ''
    name = username or (first + ' ' + last).strip() or str(telegram_id)
    session['telegram_username'] = name
    return {'ok': True}


def admin_logout():
    session.pop('telegram_id', None)
    return redirect(url_for('index'))


def admin_log():
    """Return recent log lines as JSON for the admin panel log field."""
    if _current_admin_id() not in botapp.ADMINS:
        return {'error': 'Not authenticated'}, 403
    return {'log_lines': _read_log_lines()}


def _current_admin_id():
    return session.get('telegram_id')


def admin_exec():
    """Execute a Telegram bot command from the web admin panel.

    Finds the registered handler for the command and calls it directly with a
    fake message object — the handler runs unchanged (@admin_only, @locked,
    _admin_snapshot, ...). _reply is temporarily replaced with a capture
    function so output is returned as JSON instead of being sent to a real
    Telegram chat.
    """
    if _current_admin_id() not in botapp.ADMINS:
        return {'error': 'Not authenticated'}, 403

    data = request.get_json(silent=True) or {}
    command_text = (data.get('command') or '').strip()
    if not command_text:
        return {'error': 'No command provided'}, 400

    # Parse command name (first token after /)
    parts = command_text.split()
    cmd_name = parts[0].lstrip('/') if parts else ''

    # Commands blocked from web execution (use Telegram instead).
    _WEB_BLOCKED_CMDS = {'rc', 'w', 'world', 'list', 'c', 'country'}
    if cmd_name in _WEB_BLOCKED_CMDS:
        return {'output': [f'Команда /{cmd_name} недоступна из веб-панели']}

    # Find the registered handler for this command.
    handler = None
    for h in botapp.bot.message_handlers:
        cmds = h.get('filters', {}).get('commands', [])
        if cmd_name in cmds:
            handler = h['function']
            break

    if handler is None:
        return {'output': [f'Команда /{cmd_name} не найдена']}

    tg_id = _current_admin_id()

    # Fake Telegram message — handlers read message.text, message.from_user.id,
    # message.chat.id (via _reply, which we capture). content_type is needed for
    # telebot-style filter matching, though we bypass it by calling directly.
    from types import SimpleNamespace

    tg_username = session.get('telegram_username') or str(tg_id)

    fake_message = SimpleNamespace(
        text=command_text,
        content_type='text',
        from_user=SimpleNamespace(id=tg_id, username=tg_username, first_name=tg_username),
        chat=SimpleNamespace(id=tg_id, type='private'),
    )

    captured = []
    original_reply = botapp._reply

    def capture_reply(message, text, **kwargs):
        if isinstance(text, str):
            captured.append(text)
            # Also feed admin_only's output buffer so _cmd_log_end logs it.
            if botapp._cmd_log_outputs is not None:
                botapp._cmd_log_outputs.append(text)
        return None

    botapp._reply = capture_reply
    try:
        if cmd_name == 'set':
            # /set changes the active set; persist it for subsequent web
            # commands instead of restoring via use_set.
            with botapp.data_lock:
                handler(fake_message)
            botapp.default_set_name = botapp._current_set_name
        else:
            with botapp.use_set(botapp.default_set_name):
                handler(fake_message)
    except Exception:  # noqa: BLE001 — surface the error as output instead of 500
        captured.append('Ошибка выполнения команды')
    finally:
        botapp._reply = original_reply

    return {'output': captured, 'log_lines': _read_log_lines()}


def dev_login():
    """Dev-only: log in as a Telegram admin without the OAuth widget.

    Only enabled when FLASK_ENV=development. Accepts ?tg_id=<telegram_id>
    or a form POST with tg_id.
    """
    if os.environ.get('FLASK_ENV') != 'development':
        abort(404)
    tg_id = request.args.get('tg_id') or request.form.get('tg_id')
    if not tg_id:
        return render_template('dev_login.html', sets=_sets_nav())
    try:
        tg_id = int(tg_id)
    except ValueError:
        return {'error': 'Invalid tg_id'}, 400
    if tg_id not in botapp.ADMINS:
        return {'error': 'Not an admin'}, 403
    session['telegram_id'] = tg_id
    session['telegram_username'] = request.form.get('username') or str(tg_id)
    return redirect(url_for('admin'))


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
            prompt_text=t('req_desc', g.lang)), 200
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
                    num = int(idx) + 1
                    if num > botapp.levels_num:
                        continue
                    levels_hits.append({'num': num,
                                        'name': str(botapp.levels.loc[idx, 'level'])})
                    if len(levels_hits) >= _SEARCH_CAP:
                        break
                if 'splevel' in botapp.special_levels.columns:
                    smask = botapp.special_levels['splevel'].astype(str).str.lower().str.contains(m, na=False, regex=False)
                    for _, row in botapp.special_levels[smask].iterrows():
                        normal = str(row['level']) if 'level' in row.index and pd.notna(row['level']) else None
                        levels_hits.append({'num': (level_to_index.get(normal) + 1) if normal and level_to_index.get(normal) is not None else None,
                                            'name': str(row['splevel'])})
                        if len(levels_hits) >= _SEARCH_CAP:
                            break
        return render_template('search.html', sets=_sets_nav(), set_name=set_name,
                               label=botapp._set_label(botapp.SETS[set_name], g.lang),
                               q=q, players=players,
                               levels_hits=levels_hits, truncated=truncated)

    with botapp.data_lock:
        return _cached(('search', set_name, q, g.lang), build)
