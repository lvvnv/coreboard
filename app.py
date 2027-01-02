from flask import Flask, request
import telebot
from telebot import types
import numpy as np
import pandas as pd
import datetime
import os
import sqlite3
import re
import threading
import contextlib
import functools
import importlib.util
import shutil
import unicodedata
import pycountry
import json
import io
import logging
import urllib.request
from logging.handlers import RotatingFileHandler

# DEPLOYMENT: run ONE worker only (e.g. gunicorn --workers 1 --threads N app:app
# or waitress-serve app:app). DataFrame state lives in this process; a
# multi-worker setup would fork independent copies and lose updates.


def _load_env(path='.env'):
    """Minimal .env loader (no python-dotenv dependency)."""
    env_path = os.path.join(current_dir, path)
    try:
        with open(env_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                key, _, value = line.partition('=')
                os.environ.setdefault(key.strip(), value.strip())
    except FileNotFoundError:
        pass


current_dir = os.path.dirname(os.path.abspath(__file__))
_load_env()
TOKEN = os.environ.get('TOKEN', '')
BOT_USERNAME = "gdratingbot"

# Per-set values, swapped in by activate() on startup. Defaults below are
# only pre-activation placeholders / fallbacks for missing optional keys.
levels_num = 0
MOBILE_MSG = False
CHALLENGE_MSG = ""
RECORDS_NUM = 7
FORMULA_NUM = 6
UNRANKED_POINTS = 250  # очков больше этого = игрока ещё нет в топе
no_level = 'No'
DEFAULT_SET = 'main'
ADMINS = []
OWNER_ID = None

current_dir = os.path.dirname(os.path.abspath(__file__))
data_dir = os.path.join(current_dir, 'local_data')
os.makedirs(data_dir, exist_ok=True)
sets_dir = os.path.abspath(os.path.join(data_dir, 'sets'))
chat_sets_path = os.path.join(data_dir, 'chat_sets.json')
admins_path = os.path.join(data_dir, 'admins.json')
backup_dir = os.path.join(data_dir, 'backups')
levels_path = os.path.join(data_dir, 'levels.csv')
world_path = os.path.join(data_dir, 'world.csv')
special_levels_path = os.path.join(data_dir, 'special_levels.csv')
db_path = os.path.join(data_dir, 'bot.db')
log_path = os.path.join(data_dir, 'log.txt')
req_path = os.path.join(data_dir, 'requests.txt')
rujson_path = os.path.join(data_dir, 'ru.json')

logger = logging.getLogger('gdstats')
logger.setLevel(logging.INFO)
logger.handlers.clear()
_log_format = logging.Formatter(
    '%(asctime)s [%(levelname)s] %(message)s', datefmt='%Y-%m-%d %H:%M:%S'
)
_file_handler = RotatingFileHandler(
    log_path, maxBytes=1_000_000, backupCount=5, encoding='utf-8'
)
_file_handler.setFormatter(_log_format)
_stream_handler = logging.StreamHandler()
_stream_handler.setFormatter(_log_format)
logger.addHandler(_file_handler)
logger.addHandler(_stream_handler)
logger.propagate = False

def load_admins():
    """Load admin user IDs from local_data/admins.json (untracked).
    The OWNER from .env is always added automatically."""
    global ADMINS, OWNER_ID
    try:
        with open(admins_path, 'r', encoding='utf-8') as f:
            ADMINS = [int(x) for x in json.load(f)]
    except (FileNotFoundError, json.JSONDecodeError, ValueError):
        ADMINS = []

    owner = os.environ.get('OWNER', '').strip()
    if owner:
        try:
            owner_id = int(owner)
        except ValueError:
            owner_id = None
        if owner_id is not None:
            OWNER_ID = owner_id
            if owner_id not in ADMINS:
                ADMINS.append(owner_id)


def _ensure_state_files():
    """Create untracked state files if they don't exist."""
    os.makedirs(data_dir, exist_ok=True)
    if not os.path.exists(admins_path):
        with open(admins_path, 'w', encoding='utf-8') as f:
            json.dump([], f)
    if not os.path.exists(chat_sets_path):
        with open(chat_sets_path, 'w', encoding='utf-8') as f:
            json.dump({}, f)
    if not os.path.exists(req_path):
        with open(req_path, 'w', encoding='utf-8') as f:
            pass
    if not os.path.exists(log_path):
        with open(log_path, 'w', encoding='utf-8') as f:
            pass

try:
    import hashlib as _hashlib
    with open(__file__, 'rb') as _src:
        logger.info(f"app.py revision: {_hashlib.sha256(_src.read()).hexdigest()[:12]}")
except Exception:
    pass

with open(rujson_path, encoding='utf-8') as f:
    RUSSIAN_NAMES = json.load(f)

RUSSIAN_TO_CODE = {name.lower(): code for code, name in RUSSIAN_NAMES.items()}

# Country resolution (pycountry fuzzy search) is independent of the active set
# and the country set is small and stable, so cache across calls. Cleared
# wholesale past the cap; user-supplied /country queries are the only unbounded
# input.
_country_info_cache = {}
_COUNTRY_INFO_CACHE_MAX = 5000


def get_country_info(query: str) -> dict:
    cached = _country_info_cache.get(query)
    if cached is not None:
        return cached
    info = _get_country_info_uncached(query)
    if len(_country_info_cache) >= _COUNTRY_INFO_CACHE_MAX:
        _country_info_cache.clear()
    _country_info_cache[query] = info
    return info


def _get_country_info_uncached(query: str) -> dict:
    country = None
    normalized_query = query.strip()

    # 1. Проверка точного совпадения с русским названием (регистронезависимо)
    if normalized_query.lower() in RUSSIAN_TO_CODE:
        alpha2 = RUSSIAN_TO_CODE[normalized_query.lower()]
        country = pycountry.countries.get(alpha_2=alpha2)

    # 2. Поиск по кодам (если строка короткая)
    if country is None and len(normalized_query) <= 3:
        country = (
            pycountry.countries.get(alpha_2=normalized_query.upper()) or
            pycountry.countries.get(alpha_3=normalized_query.upper()) or
            pycountry.countries.get(numeric=normalized_query.zfill(3))
        )

    # 3. Нечёткий поиск по английским названиям
    if country is None:
        try:
            results = pycountry.countries.search_fuzzy(normalized_query)
            if results:
                country = results[0]
        except LookupError:
            pass

    if country is None:
        return {
            "russian_name": "Неизвестно",
            "english_name": "Unknown",
            "flag": ""
        }

    # Получение данных
    russian_name = RUSSIAN_NAMES.get(country.alpha_2, country.name)
    english_name = country.name
    flag = ''.join(chr(ord(ch) + 127397) for ch in country.alpha_2.upper())

    return {
        "russian_name": russian_name,
        "english_name": english_name,
        "flag": flag
    }


commands_message = '''
Рекорды
/add Player, Level, [Link], Level2, [Link2] - внести рекорды
/add -n Player, [Страна], Level, [Link] - новый игрок
/repost (/rp) Player, Level 60% > 80% - переписать пост; со стрелкой меняет базу, в том числе понижает: 80% > 60%
/addlink Player, Level, Link - добавить ссылку
/delete Player, Level, Level2 - удалить рекорды
/deletelink Player, Level - удалить ссылку

Флаги
Пишутся в /add и /repost. Сразу после команды - на все уровни. -v, -f, -frc, -fom можно и перед одним уровнем: /add Player, Level1, -f Level2
-v нельзя вместе с -f, -frc, -fom
-v  верификация
-n  новый игрок
-rc  в топ РК (repost, add -n)
-f  первый в мире
-frc  первый в РК
-fom  первый на телефоне (мобильный топ)

Игроки
/sa Player, [Страна] - добавить
/sc Player, Страна - сменить страну
/sr Player, Player2 - переименовать
/sd Player - удалить
/torc Player, /toworld Player - в РК / из РК
/sort - отсортировать топ

Уровни
/levels - все уровни
/level 228 (или название) - один уровень
/leveladd 228 Name - добавить
/leveldelete 228 - удалить
/levelmove 228 239 - переместить
/levelrename 228 Name - переименовать
/lp 110 90 60 - эндинг и лист %
/fullsort - пересортировать все топы

Приравненные
/splevels - список
/spleveladd Sp, Level - добавить
/splevelmove Sp, Level - перепривязать
/splevelrename Sp, Sp2 - переименовать
/spleveldelete Sp - удалить

Авто
/autoadd - рекорды из репозитория
/autoaddplayers - игроки из репозитория
/autodeleteplayers - удалить превысивших лимит
/autoaddlinks - ссылки на видео

Прочее
/req, /reqview, /reqreset - предложка
/backup - бэкап
/help - эта справка
'''

user_message = '''
Coreboard Bot от @lvvnv и @ksojeweu
Сайт: http://coreboard.pythonanywhere.com/
Мой канал с GD статистикой и новостями про бота: @gdstats

/help - показать доступные команды
/set - переключить топ (на мобильный или другие)
/req - предложить рекорд
/rc - вывести топ РК
/list - вывести топ мира
/p Player1 - показать профиль игрока Player1
/c Россия - вывести топ игроков из страны Россия
/try Player1, Level1, Level2 87%, Level3 - посмотреть место игрока Player1 с несколькими новыми рекордами
/trynew Level1, Level2 87%, Level3 - посмотреть место нового игрока с несколькими рекордами
'''

help_message = '/help - посмотреть команды'

# Глобальные словари для быстрого поиска
level_to_index = {}
special_to_normal = {}
level_name_lower = {}
splevel_name_lower = {}
# Memo for find_level_place (see main_formula). Rebound to the active set's own
# cache by _assign_active, because a level name means a different place on each
# board; declared here because import-time activation runs before this line.
_place_cache = {}
# Memo for percents()/progress_formula (see progress_formula). Rebound to the
# active set's own cache by _assign_active; levels are static between reloads,
# so a name -> (T, t) pair only has to be computed once per set.
_percent_cache = {}
# The country column stores the same country under several spellings
# ('Россия', 'Russia', 'hr', 'germany', ...), and country_top() filters by
# exact match. These maps group the spellings of one country so a board shows
# all of its players and the site can offer one entry per country.
country_canonical = {}
country_variants = {}

def update_lookup_dictionaries():
    global level_to_index, special_to_normal, level_name_lower, splevel_name_lower

    _place_cache.clear()
    _percent_cache.clear()
    level_to_index = {
        name: idx for name, idx in zip(levels['level'], levels.index) if pd.notna(name)
    }
    # Обновляем словарь особых уровней: {'Особое название': 'Обычное название'}
    special_to_normal = dict(zip(special_levels['splevel'], special_levels['level']))
    
    level_name_lower = {}
    for idx, name in zip(levels.index, levels['level']):
        if name is None or not pd.notna(name):
            continue
        key = str(name).strip().lower()
        if key and key not in level_name_lower:
            level_name_lower[key] = str(name).strip()
    splevel_name_lower = {}
    if 'splevel' in special_levels.columns:
        for name in special_levels['splevel']:
            if name is None or not pd.notna(name):
                continue
            key = str(name).strip().lower()
            if key and key not in splevel_name_lower:
                splevel_name_lower[key] = str(name).strip()

# Хранилище: SQLite (bot.db)
_DB_COLMAP = {'T': 'T_hi', 't': 't_lo'}
_DB_COLMAP_REV = {v: k for k, v in _DB_COLMAP.items()}

def _snapshot_db(dest_path):
    tmp_path = dest_path + '.tmp'
    conn = sqlite3.connect(tmp_path)
    try:
        # SQLite складывает имена колонок без учёта регистра, поэтому
        # T/t храним как T_hi/t_lo; в памяти остаются T/t.
        levels.rename(columns=_DB_COLMAP).to_sql('levels', conn, index=False, if_exists='replace')
        world.rename(columns=_DB_COLMAP).to_sql('world', conn, index=False, if_exists='replace')
        special_levels.rename(columns=_DB_COLMAP).to_sql('special_levels', conn, index=False, if_exists='replace')
    finally:
        conn.close()
    os.replace(tmp_path, dest_path)

def _ensure_threshold_defaults():
    for df in (levels, special_levels):
        if 'T' not in df.columns:
            df['T'] = 99
        else:
            df['T'] = pd.to_numeric(df['T'], errors='coerce').fillna(99)

        if 't' not in df.columns:
            df['t'] = 50
        else:
            df['t'] = pd.to_numeric(df['t'], errors='coerce').fillna(50)


# Загрузка данных из базы
def _ensure_db_exists(db_path: str):
    """Create an empty bot.db with required tables if it does not exist."""
    if os.path.exists(db_path):
        return
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute('CREATE TABLE "levels" ("level" TEXT, "T_hi" REAL, "t_lo" REAL)')
        cur.execute('CREATE TABLE "world" ("player" TEXT, "level1" TEXT, "level2" TEXT, "level3" TEXT, "level4" TEXT, "level5" TEXT, "level6" TEXT, "level7" TEXT, "country" TEXT, "best_place" INTEGER, "in_rc" TEXT, "id" INTEGER)')
        cur.execute('CREATE TABLE "special_levels" ("splevel" TEXT, "level" TEXT, "T_hi" REAL, "t_lo" REAL)')
        conn.commit()
    finally:
        conn.close()


def load_from_db():
    global levels, world, special_levels

    _ensure_db_exists(db_path)

    conn = sqlite3.connect(db_path)
    try:
        levels = pd.read_sql_query('SELECT * FROM "levels"', conn)
        world = pd.read_sql_query('SELECT * FROM "world"', conn)
        special_levels = pd.read_sql_query('SELECT * FROM "special_levels"', conn)
    finally:
        conn.close()

    for df in (levels, world, special_levels):
        df.rename(columns=_DB_COLMAP_REV, inplace=True)
        df.replace([None], np.nan, inplace=True)

    _ensure_threshold_defaults()

    update_lookup_dictionaries()
    _build_country_maps()


def _build_country_maps():
    """Group the country spellings of each board into single countries.

    country_canonical maps a stored spelling to its country key; strings that
    resolve to no real country keep their own spelling (lower-cased) so that
    placeholders such as 'Неизвестно' merge with each other but are never
    folded together with a real country that happens to be unresolvable.
    """
    global country_canonical, country_variants
    canonical, variants = {}, {}
    
    for raw in world.loc[world['country'].notna(), 'country'].astype(str).unique():
        info = get_country_info(raw)
        key = info['russian_name'] if info['flag'] else raw.strip().lower()
        canonical[raw] = key
        variants.setdefault(key, set()).add(raw)

    country_canonical = canonical
    country_variants = variants

# Наборы данных: sets/<name>/config.py + sets/<name>/bot.db.
# Один бот обслуживает все наборы; в каждый момент активен один набор,
# его состояние отражено в модульных globals. log.txt и requests.txt общие.
SET_KEYS = ('LEVELS_NUM', 'MOBILE_MSG', 'CHALLENGE_MSG', 'POINTS_LIMIT', 'MISSING_ACHIEVEMENTS_JSON_URL', 'MISSING_PLAYERS_JSON_URL', 'VIDEOS_JSON_URL')

class DatasetState:
    def __init__(self, name, path, cfg):
        self.name = name
        self.dir = path
        self.cfg = cfg
        self.loaded = False
        self.levels = None
        self.world = None
        self.special_levels = None
        self.level_to_index = {}
        self.special_to_normal = {}
        self.level_name_lower = {}
        self.splevel_name_lower = {}
        # Memo for find_level_place, per set: the same level name maps to a
        # different place on each board, so this must never be shared.
        self.place_cache = {}
        # Memo for percents(), per set (see _percent_cache).
        self.percent_cache = {}
        # Country spelling -> country key, per set (each board has its own).
        self.country_canonical = {}
        self.country_variants = {}
        self.levels_num = cfg['LEVELS_NUM']
        self.user_data = {}
        self.request_states = {}

SETS = {}
# Display order for the /set menu and the website index. Unknown sets
# (added later or renamed) are appended in sorted order after these.
BOARD_ORDER = ('main', 'mobile', 'platformer', 'challenge')

def _ordered_sets():
    """Return (name, DatasetState) pairs in display order."""
    ordered = [(n, SETS[n]) for n in BOARD_ORDER if n in SETS]
    rest = sorted((n, SETS[n]) for n in SETS if n not in BOARD_ORDER)
    return ordered + rest

# Default set for chats without an explicit choice (DEFAULT_SET in bot_config.py).
default_set_name = None
# Per-chat selection: {str(chat_id): set_name}, persisted in chat_sets.json.
chat_sets = {}
# Set currently swapped into module globals (tracks use_set nesting).
_current_set_name = None

def _load_set_config(name):
    path = os.path.join(sets_dir, name, 'config.py')
    mod_name = 'setcfg_' + ''.join(c if c.isalnum() or c == '_' else '_' for c in name)
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cfg = {}
    for key in SET_KEYS:
        if hasattr(mod, key):
            cfg[key] = getattr(mod, key)
        elif key == 'LEVELS_NUM':
            raise SystemExit(f"sets/{name}/config.py must define LEVELS_NUM")
        else:
            cfg[key] = globals().get(key, '')
    cfg['SET_NAME_RU'] = getattr(mod, 'SET_NAME_RU', name) or name
    cfg['SET_NAME'] = getattr(mod, 'SET_NAME', name) or name
    return cfg

def discover_sets():
    os.makedirs(sets_dir, exist_ok=True)
    found = sorted(
        d for d in os.listdir(sets_dir)
        if os.path.isdir(os.path.join(sets_dir, d))
        and os.path.exists(os.path.join(sets_dir, d, 'config.py'))
    )
    if not found:
        raise SystemExit(
            'No data sets found. Create sets/<name>/ with config.py and bot.db '
            '(or the 4 CSVs).'
        )
    for name in found:
        SETS[name] = DatasetState(name, os.path.join(sets_dir, name), _load_set_config(name))
    logger.info(f"Data sets: {', '.join(found)}")

def _set_paths(ds):
    global backup_dir, levels_path, world_path, special_levels_path, db_path
    backup_dir = os.path.join(ds.dir, 'backups')
    levels_path = os.path.join(ds.dir, 'levels.csv')
    world_path = os.path.join(ds.dir, 'world.csv')
    special_levels_path = os.path.join(ds.dir, 'special_levels.csv')
    db_path = os.path.join(ds.dir, 'bot.db')

def load_set(name):
    ds = SETS[name]
    _set_paths(ds)
    load_from_db()
    ds.levels, ds.world, ds.special_levels = levels, world, special_levels
    ds.level_to_index, ds.special_to_normal = level_to_index, special_to_normal
    ds.level_name_lower, ds.splevel_name_lower = level_name_lower, splevel_name_lower
    ds.country_canonical, ds.country_variants = country_canonical, country_variants
    ds.levels_num = ds.cfg['LEVELS_NUM']
    # Fresh lookups were just built, so the old memo is invalid.
    ds.place_cache.clear()
    ds.percent_cache.clear()
    ds.loaded = True

def _assign_active(ds):
    global levels, world, special_levels, level_to_index, special_to_normal
    global level_name_lower, splevel_name_lower, _place_cache, _percent_cache
    global country_canonical, country_variants
    global levels_num, MOBILE_MSG, CHALLENGE_MSG
    global user_data, request_states
    _set_paths(ds)
    levels, world, special_levels = ds.levels, ds.world, ds.special_levels
    level_to_index, special_to_normal = ds.level_to_index, ds.special_to_normal
    level_name_lower, splevel_name_lower = ds.level_name_lower, ds.splevel_name_lower
    _place_cache = ds.place_cache
    _percent_cache = ds.percent_cache
    country_canonical, country_variants = ds.country_canonical, ds.country_variants
    levels_num = ds.levels_num
    MOBILE_MSG = ds.cfg['MOBILE_MSG']
    CHALLENGE_MSG = ds.cfg['CHALLENGE_MSG']
    user_data, request_states = ds.user_data, ds.request_states

def activate(name):
    ds = SETS[name]
    if not ds.loaded:
        load_set(name)
    _assign_active(ds)

def deactivate(name):
    ds = SETS[name]
    ds.levels, ds.world, ds.special_levels = levels, world, special_levels
    ds.level_to_index, ds.special_to_normal = level_to_index, special_to_normal
    ds.level_name_lower, ds.splevel_name_lower = level_name_lower, splevel_name_lower
    ds.country_canonical, ds.country_variants = country_canonical, country_variants

@contextlib.contextmanager
def use_set(name):
    global _current_set_name
    prev = _current_set_name
    activate(name)
    _current_set_name = name
    try:
        yield
    finally:
        deactivate(_current_set_name)
        _current_set_name = prev

def _resolve_default_set():
    if DEFAULT_SET in SETS:
        return DEFAULT_SET
    fallback = sorted(SETS)[0]
    logger.warning(f"DEFAULT_SET={DEFAULT_SET!r} not found; using '{fallback}'")
    return fallback

def _load_chat_sets():
    global chat_sets
    try:
        with open(chat_sets_path, encoding='utf-8') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return
    chat_sets = {str(k): v for k, v in data.items() if v in SETS}

def _save_chat_sets():
    tmp = chat_sets_path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(chat_sets, f)
    os.replace(tmp, chat_sets_path)


def _save_admins():
    tmp = admins_path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(ADMINS, f)
    os.replace(tmp, admins_path)

def get_chat_set(chat_id):
    return chat_sets.get(str(chat_id), default_set_name)

def switch_chat_set(chat_id, name):
    global _current_set_name
    chat_sets[str(chat_id)] = name
    _save_chat_sets()
    activate(name)
    _current_set_name = name

def _update_chat_id(update):
    for attr in ('message', 'edited_message', 'channel_post', 'edited_channel_post'):
        msg = getattr(update, attr, None)
        if msg is not None and getattr(msg, 'chat', None) is not None:
            return msg.chat.id
    call = getattr(update, 'callback_query', None)
    if call is not None and getattr(call, 'message', None) is not None:
        if getattr(call.message, 'chat', None) is not None:
            return call.message.chat.id
    for attr in ('my_chat_member', 'chat_member', 'chat_join_request'):
        m = getattr(update, attr, None)
        if m is not None and getattr(m, 'chat', None) is not None:
            return m.chat.id
    return None

def _set_for_update(update):
    chat_id = _update_chat_id(update)
    if chat_id is None:
        return default_set_name
    return get_chat_set(chat_id)

discover_sets()
default_set_name = _resolve_default_set()
_ensure_state_files()
_load_chat_sets()
load_admins()
activate(default_set_name)

# Служебные методы бота

bot = telebot.TeleBot(TOKEN, threaded=False, skip_pending=True)
app = Flask(__name__)

_TG_MAX_LEN = 4096

def _split_text(text, limit=_TG_MAX_LEN):
    """Split text into chunks of at most `limit` chars, preferring to break
    on newlines, then spaces, so words stay intact where possible."""
    chunks = []
    while len(text) > limit:
        split = text.rfind('\n', 0, limit)
        if split <= 0:
            split = text.rfind(' ', 0, limit)
        if split <= 0:
            split = limit
        chunks.append(text[:split])
        text = text[split:].lstrip('\n')
    if text:
        chunks.append(text)
    return chunks

def _reply(message, text, **kwargs):
    """bot.reply_to with a fallback to a plain chat message.

    Telegram answers 400 "message to be replied not found" when the source
    message was deleted or is too old to reply to, and 400 "text is too long"
    for text over 4096 chars. Long text is split into chunks; a reply target
    that Telegram rejects falls back to a plain chat message.
    """
    if _cmd_log_outputs is not None and isinstance(text, str):
        _cmd_log_outputs.append(text)
    if isinstance(text, str) and len(text) > _TG_MAX_LEN:
        result = None
        for chunk in _split_text(text):
            result = _reply_one(message, chunk, **kwargs)
        return result
    return _reply_one(message, text, **kwargs)

def _reply_one(message, text, **kwargs):
    try:
        return bot.reply_to(message, text, **kwargs)
    except telebot.apihelper.ApiTelegramException as e:
        logger.warning("reply_to failed (%s); sending to chat instead", e)
    except Exception as e:
        logger.warning("reply_to error (%s); sending to chat instead", e)
    try:
        return bot.send_message(message.chat.id, text, **kwargs)
    except Exception as e:
        logger.warning("send_message fallback failed: %s", e)
        return None

_admin_snapshot_enabled_global = True


def _admin_snapshot(handler=None, *, snapshot=True):
    """Snapshot the DB after a mutating admin command returns normally.

    Every mutating admin command persists itself, so there is no save/reset
    step left. The snapshot runs on normal return —
    validation failures return early before mutating anything, so the file is
    rewritten from the same in-memory state (harmless, no-op). Read-only or
    dry-run commands pass snapshot=False. Exceptions propagate without
    snapshotting.
    """
    if handler is None:
        def decorate(fn):
            fn._snapshot_by_default = snapshot
            return fn
        return decorate

    @functools.wraps(handler)
    def wrapper(message):
        result = handler(message)
        if _admin_snapshot_enabled_global and getattr(handler, '_snapshot_by_default', True):
            _snapshot_db(db_path)
        return result
    return wrapper

def _admin_snapshot_enabled(handler):
    """Opt out of implicit snapshotting for read-only / dry-run commands."""
    handler._snapshot_by_default = False
    return handler

def admin_only(handler):
    def wrapper(message):
        if message.from_user.id not in ADMINS:
            _reply(message, "Команда для админов, доступ запрещен")
            return
        _cmd_log_begin(message)
        try:
            return handler(message)
        finally:
            _cmd_log_end()
    return wrapper

data_lock = threading.RLock()

def locked(handler):
    def wrapper(message):
        with data_lock:
            return handler(message)
    return wrapper

# Single choke point for ALL update processing (webhook + polling):
# every update runs under the data lock with ITS chat's set swapped in.
_bot_process_new_updates = bot.process_new_updates

_cmd_log_prefix = None
_cmd_log_outputs = None
_CMD_LOG_MAX = 500

def _cmd_log_begin(message):
    global _cmd_log_prefix, _cmd_log_outputs
    user = getattr(message, 'from_user', None)
    text = getattr(message, 'text', None)
    if user is None or not text:
        return
    name = getattr(user, 'username', None) or getattr(user, 'first_name', '') or ''
    _cmd_log_prefix = f"{name} ({user.id}), {_current_set_name}"
    _cmd_log_outputs = []
    raw = text if len(text) <= _CMD_LOG_MAX else text[:_CMD_LOG_MAX] + '…'
    log(f"{_cmd_log_prefix}: {raw}")

def _cmd_log_end():
    global _cmd_log_prefix, _cmd_log_outputs
    if _cmd_log_prefix is None:
        return
    log(f"{_cmd_log_prefix}: " + "\n".join(_cmd_log_outputs))
    _cmd_log_prefix = None
    _cmd_log_outputs = None

def _process_new_updates(updates):
    with data_lock:
        for update in updates:
            try:
                with use_set(_set_for_update(update)):
                    _bot_process_new_updates([update])
            except telebot.apihelper.ApiTelegramException as e:
                # A Telegram-side send failure (deleted/too-old message,
                # blocked bot, ...) must not kill the update or the rest of
                # the batch; the webhook would answer 410 and drop it.
                logger.warning("Telegram API error while handling update: %s", e)
bot.process_new_updates = _process_new_updates

@bot.message_handler(commands=['start'])
def start(message):
    _reply(message, user_message)

@bot.message_handler(commands=['help'])
def help_command(message):
    user_id = message.from_user.id
    if user_id not in ADMINS:
        _reply(message, user_message)
        return

    _reply(message, commands_message)

@bot.message_handler(commands=['backup'])
@admin_only
@locked
def backup_command(message):
    date = datetime.datetime.now().strftime("%Y-%m-%d-%H-%M")
    b_dir = os.path.join(backup_dir, date)
    os.makedirs(b_dir, exist_ok=True)

    _snapshot_db(os.path.join(b_dir, 'bot.db'))
    _reply(message, "Изменения сохранены в бэкап")

@bot.message_handler(commands=['set', 'mode', 'bot'])
def set_command(message):
    chat_id = message.chat.id
    parts = message.text.split()[1:]
    if parts:
        name = parts[0].strip()
        if name not in SETS:
            _reply(message, f"Топ {name} не найден! 🚫")
            return
        if name == get_chat_set(chat_id):
            _reply(message, f"Топ {name} уже выбран ✅")
            return
        switch_chat_set(chat_id, name)
        _reply(message, f"Топ переключён на {name} ✅")
        return

    current = get_chat_set(chat_id)
    _reply(
        message,
        _SET_MENU_TEXT,
        reply_markup=_set_menu_keyboard(current)
    )

def _set_label(ds, lang=None):
    if lang == 'ru':
        return ds.cfg.get('SET_NAME_RU', ds.cfg.get('SET_NAME', ds.name)) or ds.name
    return ds.cfg.get('SET_NAME', ds.name)

_SET_MENU_TEXT = "Изменить топ"

def _set_menu_keyboard(current):
    keyboard = []
    for name, ds in _ordered_sets():
        label = _set_label(ds)
        keyboard.append([types.InlineKeyboardButton(
            text=f"• {label}" if name == current else label,
            callback_data=f"set_{name}"
        )])
    return types.InlineKeyboardMarkup(keyboard)

def _handle_set_button(call):
    if call.message is None:
        bot.answer_callback_query(call.id, "Нет доступа к сообщению")
        return
    chat_id = call.message.chat.id
    name = call.data[4:]
    if name not in SETS:
        bot.answer_callback_query(call.id, "Топ не найден! 🚫")
        return
    if name == get_chat_set(chat_id):
        bot.answer_callback_query(call.id, f"{_set_label(SETS[name])} уже выбран")
        return
    try:
        switch_chat_set(chat_id, name)
    except Exception as e:
        bot.answer_callback_query(call.id, f"Не удалось переключить! ({e})")
        return
    ds = SETS[name]
    label = _set_label(ds)
    bot.answer_callback_query(call.id, f"✅ {label}")
    try:
        bot.edit_message_text(
            chat_id=chat_id,
            message_id=call.message.message_id,
            text=_SET_MENU_TEXT,
            reply_markup=_set_menu_keyboard(name)
        )
    except Exception:
        pass

@bot.message_handler(commands=['wtable', 'table'])
@admin_only
def wtable(message):
    country_field = 'english_name'
    filename = 'table.csv'
    chat_id = message.chat.id
    df_result = world.copy()
    df_result['points'] = score_frame(df_result)
    df_result['points'] = df_result['points'].map('{:.2f}'.format)
    df_result['country'] = df_result.apply(lambda row: f"{get_country_info(row['country'])[country_field]}", axis=1)

    cols_to_keep = ['id', 'player', 'level1', 'level2', 'level3', 'level4', 'level5', 'level6', 'points', 'country']
    df_result = df_result[cols_to_keep]
    df_result.insert(0, 'rank', range(1, len(df_result) + 1))

    csv_buffer = io.BytesIO()
    df_result.to_csv(csv_buffer, index=False, header=False, encoding='utf-8-sig')
    csv_buffer.seek(0)
    csv_buffer.name = filename
    bot.send_document(chat_id, csv_buffer)

# Команды для взаимодействия с уровнями

# Input length limits (see _check_try_input / _check_query).
_QUERY_MAX = 64
_TRY_NAME_MAX = 64
_TRY_RECORDS_MAX = 20
_TRY_TEXT_MAX = 400


def _strip_zalgo(text, max_marks=0):
    """Collapse stacked combining marks so zalgo text cannot break layout.

    NFC first, so normal accented letters (é, ñ, ö, Й, ё) survive untouched as
    single precomposed characters. Everything left over is a mark with no
    precomposed form - strikethroughs, underlines, arrows, stacked tone marks -
    which is exactly the zalgo toolkit, so max_marks of them are dropped
    (default 0). Names in scripts that require marks (Hebrew niqqud, Arabic
    harakat, Devanagari, Thai) keep their base letters and lose the marks.
    """
    if not text:
        return text
    text = unicodedata.normalize('NFC', text)
    if max_marks <= 0:
        return ''.join(ch for ch in text if not unicodedata.category(ch).startswith('M'))
    out = []
    run = 0
    for ch in text:
        if unicodedata.category(ch).startswith('M'):
            run += 1
            if run > max_marks:
                continue
        else:
            run = 0
        out.append(ch)
    return ''.join(out)


def _check_try_input(player_name, records):
    """Reject oversized try/add input before any simulation work is done.

    Without this a single request can hand us thousands of records and make the
    worker spin for seconds, which would also delay the Telegram webhook. The
    site has no inherent message limit, the bot is capped by Telegram at 4096
    characters, but both use these limits so the two stay in agreement.
    """
    if len(player_name) > _TRY_NAME_MAX:
        return f'Too long player name, {_TRY_NAME_MAX} characters max'
    if len(records) > _TRY_RECORDS_MAX:
        return f'Too many records, {_TRY_RECORDS_MAX} records max'
    if sum(len(r) for r in records) > _TRY_TEXT_MAX:
        return f'Too long record text, {_TRY_TEXT_MAX} characters max'
    return None


def _check_query(text):
    """Reject oversized search/country/level queries."""
    if len(text) > _QUERY_MAX:
        return f'Too long request, {_QUERY_MAX} characters max'
    return None


def _format_percent_value(value):
    try:
        if pd.isna(value):
            return "?"
    except (TypeError, ValueError):
        pass

    try:
        value = float(value)
    except (TypeError, ValueError):
        return "?"

    if not np.isfinite(value):
        return "?"

    return int(value) if value.is_integer() else value


def _send_chunked_lines(message, header, lines, limit=3500):
    if not lines:
        return

    current = header

    for line in lines:
        candidate = current + "\n" + line

        if len(candidate) <= limit:
            current = candidate
        else:
            if current != header:
                _reply(message, current)

            if len(header + "\n" + line) <= limit:
                current = header + "\n" + line
            else:
                _reply(message, line)
                current = header

    if current != header:
        _reply(message, current)


@bot.message_handler(commands=['levels'])
def levels_command(message):
    first_lines = []
    levels_limit = min(len(levels), levels_num)

    for pos in range(levels_limit):
        row = levels.iloc[pos]

        level_name = row['level'] if 'level' in row.index and pd.notna(row['level']) else "?"
        T = _format_percent_value(row['T'] if 'T' in row.index else None)
        t = _format_percent_value(row['t'] if 't' in row.index else None)
        if CHALLENGE_MSG:
            first_lines.append(f"{pos + 1}) {level_name}")
        else:
            first_lines.append(f"{pos + 1}) {level_name} (T={T}, t={t})")

    _send_chunked_lines(message, "Список уровней:", first_lines)


def _first_level_match(query):
    """First level whose name contains query (case-insensitive), like the
    website search. Returns the DataFrame index or None."""
    q = str(query).strip().lower()
    if not q:
        return None
    mask = levels['level'].astype(str).str.lower().str.contains(q, na=False, regex=False)
    idxs = list(levels[mask].index)
    return idxs[0] if idxs else None


def _first_player_match(query):
    """First slayer whose name contains query (case-insensitive), like the
    website search: prefix matches first, then by rank. Returns the DataFrame
    index or None."""
    q = str(query).strip().lower()
    if not q:
        return None
    mask = world['player'].astype(str).str.lower().str.contains(q, na=False, regex=False)
    sub = world[mask]
    if sub.empty:
        return None
    best_idx, best_key = None, None
    for idx in sub.index:
        name = str(world.loc[idx, 'player']).lower()
        key = (0 if name.startswith(q) else 1, idx)
        if best_key is None or key < best_key:
            best_key, best_idx = key, idx
    return best_idx


def _first_splevel_match(query):
    """First special level whose splevel name contains query (case-insensitive),
    like the website search. Returns the DataFrame index or None."""
    if 'splevel' not in special_levels.columns:
        return None
    q = str(query).strip().lower()
    if not q:
        return None
    mask = special_levels['splevel'].astype(str).str.lower().str.contains(q, na=False, regex=False)
    idxs = list(special_levels[mask].index)
    return idxs[0] if idxs else None


@bot.message_handler(commands=['level'])
def level_command(message):
    args = message.text.split()[1:]

    if not args:
        _reply(message, "Пожалуйста, укажите номер уровня или название")
        return

    query = ' '.join(args)

    try:
        user_index = int(args[0])
        df_index = user_index - 1
    except ValueError:
        df_index = _first_level_match(query)
        user_index = df_index + 1 if df_index is not None else None

    if df_index is not None and 1 <= user_index <= levels_num and df_index < len(levels):
        level = levels.level.values[df_index]
        row = levels.loc[df_index]

        T = _format_percent_value(row['T'] if 'T' in row.index else None)
        t = _format_percent_value(row['t'] if 't' in row.index else None)

        if CHALLENGE_MSG:
            _reply(message, f"Уровень {user_index}: {level} ✅")
        else:
            _reply(message, f"Уровень {user_index}: {level} (T={T}, t={t}) ✅")
        return

    sp_index = _first_splevel_match(query)
    if sp_index is not None:
        row = special_levels.loc[sp_index]
        spname = row['splevel'] if 'splevel' in row.index and pd.notna(row['splevel']) else "?"
        normal_name = row['level'] if 'level' in row.index and pd.notna(row['level']) else "?"
        T = _format_percent_value(row['T'] if 'T' in row.index else None)
        t = _format_percent_value(row['t'] if 't' in row.index else None)
        if CHALLENGE_MSG:
            _reply(message, f"Особый уровень {spname} = {normal_name} ✅")
        else:
            _reply(message, f"Особый уровень {spname} = {normal_name} (T={T}, t={t}) ✅")
        return

    _reply(message, "Номер не найден! 🚫")


@bot.message_handler(commands=['splevels', 'speciallevels'])
def sp_levels_command(message):
    lines = []

    for _, row in special_levels.iterrows():
        spname = row['splevel'] if 'splevel' in row.index and pd.notna(row['splevel']) else "?"
        normal_name = row['level'] if 'level' in row.index and pd.notna(row['level']) else "?"

        T = _format_percent_value(row['T'] if 'T' in row.index else None)
        t = _format_percent_value(row['t'] if 't' in row.index else None)

        if CHALLENGE_MSG:
            lines.append(f"{spname} = {normal_name}")
        else:
            lines.append(f"{spname} = {normal_name} (T={T}, t={t})")

    if not lines:
        _reply(message, "Список особых уровней пуст")
        return

    _send_chunked_lines(message, "Список особых уровней:", lines)

@bot.message_handler(commands=['leveladd', 'level_add', 'addlevel'])
@admin_only
@locked
@_admin_snapshot
def level_add_command(message):
    global levels

    args = message.text.split()[1:]

    if not args:
        _reply(message, "Пожалуйста, укажите номер уровня!")
        return

    if len(args) >= 2 and args[0].lstrip('-').isdigit():
        index = int(args[0])
        name = ' '.join(args[1:])
    else:
        index = None
        name = ' '.join(args)

    if index is not None:
        if index < 1 or index > levels_num or index > len(levels) + 1:
            _reply(message, f"Номер не найден! 🚫")
            return
        insert_at = index - 1
    else:
        if len(levels) >= levels_num:
            _reply(message, f"Все {levels_num} слотов заполнены! 🚫")
            return
        index = len(levels) + 1
        insert_at = len(levels)

    new_row = {col: np.nan for col in levels.columns}
    new_row['level'] = name
    if 'T' in new_row:
        new_row['T'] = 99
    if 't' in new_row:
        new_row['t'] = 50

    data = levels.values.tolist()
    data.insert(insert_at, [new_row[col] for col in levels.columns])

    levels = pd.DataFrame(data, columns=levels.columns)

    for col in ('T', 't'):
        if col in levels.columns:
            levels[col] = pd.to_numeric(levels[col], errors='coerce')

    update_lookup_dictionaries()

    msg = f"Уровень {name} внесен на позицию {index}"
    _reply(message, f"{msg}✅")

@bot.message_handler(commands=['spleveladd', 'specialleveladd'])
@admin_only
@locked
@_admin_snapshot
def sp_level_add_command(message):
    global levels, special_levels

    raw = ' '.join(message.text.split()[1:]).strip()
    if not raw:
        _reply(message, "Пожалуйста, укажите особый уровень и уровень для приравнивания!\nПример: /spleveladd The Human Limit, GRIEF")
        return

    if ',' not in raw:
        _reply(message, "Формат: /spleveladd <особый уровень>, <обычный уровень>\nПример: /spleveladd The Human Limit, GRIEF")
        return

    spname, level_name = raw.split(',', 1)
    spname = spname.strip()
    level_name = level_name.strip()

    if not spname or not level_name:
        _reply(message, "Формат: /spleveladd <особый уровень>, <обычный уровень>\nПример: /spleveladd The Human Limit, GRIEF")
        return

    matched = levels.loc[
        levels['level'].astype(str).str.strip().str.lower() == level_name.lower()
    ]
    if matched.empty:
        _reply(message, f"Уровень {level_name} не найден! 🚫")
        return

    name = matched.iloc[0]['level']

    new_row = {col: np.nan for col in special_levels.columns}
    new_row['splevel'] = spname
    new_row['level'] = name
    if 'T' in new_row:
        new_row['T'] = 99
    if 't' in new_row:
        new_row['t'] = 50

    special_levels.loc[len(special_levels)] = [new_row[col] for col in special_levels.columns]

    for col in ('T', 't'):
        if col in special_levels.columns:
            special_levels[col] = pd.to_numeric(special_levels[col], errors='coerce')

    update_lookup_dictionaries()

    msg = f"Уровень {spname} приравнен к уровню {name}"
    _reply(message, f"{msg}✅")

@bot.message_handler(commands=['splevelmove', 'sp_level_move', 'movespilevel', 'speciallevelmove'])
@admin_only
@locked
@_admin_snapshot
def sp_level_move_command(message):
    global special_levels

    raw = ' '.join(message.text.split()[1:]).strip()
    if not raw:
        _reply(message, "Пожалуйста, укажите особый уровень и уровень для приравнивания!\nПример: /splevelmove The Human Limit, GRIEF")
        return

    if ',' not in raw:
        _reply(message, "Формат: /splevelmove <особый уровень>, <обычный уровень>\nПример: /splevelmove The Human Limit, GRIEF")
        return

    spname, level_name = raw.split(',', 1)
    spname = spname.strip()
    level_name = level_name.strip()

    if not spname or not level_name:
        _reply(message, "Формат: /splevelmove <особый уровень>, <обычный уровень>\nПример: /splevelmove The Human Limit, GRIEF")
        return

    sp_matches = special_levels.loc[
        special_levels['splevel'].astype(str).str.strip().str.lower() == spname.lower()
    ]
    if sp_matches.empty:
        _reply(message, f"Особый уровень {spname} не найден! 🚫")
        return

    matched = levels.loc[
        levels['level'].astype(str).str.strip().str.lower() == level_name.lower()
    ]
    if matched.empty:
        _reply(message, f"Уровень {level_name} не найден! 🚫")
        return

    sp_index = sp_matches.index[0]
    old_level = special_levels.loc[sp_index, 'level']
    new_level = matched.iloc[0]['level']

    special_levels.loc[sp_index, 'level'] = new_level
    update_lookup_dictionaries()

    msg = f"Уровень {spname} перепривязан с {old_level} на {new_level}"
    _reply(message, f"{msg}✅")

@bot.message_handler(commands=['splevelrename', 'sp_level_rename', 'renamespilevel', 'speciallevelrename'])
@admin_only
@locked
@_admin_snapshot
def sp_level_rename_command(message):
    global special_levels

    raw = ' '.join(message.text.split()[1:]).strip()
    if not raw:
        _reply(message, "Пожалуйста, укажите старое и новое название через запятую!\nПример: /splevelrename The Human Limit, The Human Limit v2")
        return

    if ',' not in raw:
        _reply(message, "Формат: /splevelrename <старое название>, <новое название>\nПример: /splevelrename The Human Limit, The Human Limit v2")
        return

    old_name, new_name = raw.split(',', 1)
    old_name = old_name.strip()
    new_name = new_name.strip()

    if not old_name or not new_name:
        _reply(message, "Формат: /splevelrename <старое название>, <новое название>\nПример: /splevelrename The Human Limit, The Human Limit v2")
        return

    sp_matches = special_levels.loc[
        special_levels['splevel'].astype(str).str.strip().str.lower() == old_name.lower()
    ]
    if sp_matches.empty:
        _reply(message, f"Особый уровень {old_name} не найден! 🚫")
        return

    special_levels.loc[sp_matches.index[0], 'splevel'] = new_name
    update_lookup_dictionaries()

    msg = f"Особый уровень {old_name} теперь называется {new_name}"
    _reply(message, f"{msg}✅")

@bot.message_handler(commands=['level_delete', 'leveldelete', 'deletelevel'])
@admin_only
@locked
@_admin_snapshot
def level_delete_command(message):
    global levels
    args = message.text.split()[1:]

    if not args:
        _reply(message, "Пожалуйста, укажите номер уровня! Пример: /level 1")
        return

    try:
        index = int(args[0])
    except ValueError:
        _reply(message, "Номер не найден! 🚫")
        return

    if index < 1 or index > levels_num or index > len(levels):
        _reply(message, f"Номер не найден! 🚫")
        return

    name = levels.level[index - 1]
    levels = levels.drop(index - 1).reset_index(drop=True)
    update_lookup_dictionaries()

    msg = f"Уровень {name} удален с позиции {index}"
    _reply(message, f"{msg}✅")


@bot.message_handler(commands=['spleveldelete', 'specialleveldelete'])
@admin_only
@locked
@_admin_snapshot
def sp_level_delete_command(message):
    global special_levels
    args = message.text.split()[1:]

    if not args:
        _reply(message, "Пожалуйста, укажите название уровня!")
        return

    try:
        index = special_levels.loc[special_levels['splevel'].str.lower() == ' '.join(args).lower()].index[0]
    except IndexError:
        _reply(message, "Уровень не найден! 🚫")
        return

    name = special_levels.splevel[index]
    special_levels = special_levels.drop(index).reset_index(drop=True)
    update_lookup_dictionaries()

    msg = f"Уровень {name} удален из списка особых"
    _reply(message, f"{msg}✅")


@bot.message_handler(commands=['level_move', 'levelmove', 'movelevel'])
@admin_only
@locked
@_admin_snapshot
def level_move_command(message):
    global levels

    args = message.text.split()[1:]

    if not args:
        _reply(message, "Пожалуйста, укажите номера уровней! Пример: /level 1 2")
        return

    try:
        index1 = int(args[0])
        index2 = int(args[1])
    except ValueError:
        _reply(message, "Номера не найдены! 🚫")
        return

    if (
        index1 < 1 or index1 > levels_num or index1 > len(levels) or
        index2 < 1 or index2 > levels_num or index2 > len(levels)
    ):
        _reply(message, f"Номера должны быть от 1 до {levels_num}! 🚫")
        return

    name = levels.level[index1 - 1]
    row_to_move = levels.loc[index1 - 1].tolist()

    levels = levels.drop(index1 - 1).reset_index(drop=True)

    data = levels.values.tolist()
    data.insert(index2 - 1, row_to_move)

    levels = pd.DataFrame(data, columns=levels.columns)

    update_lookup_dictionaries()

    msg = f"Уровень {name} перенесен с позиции {index1} на позицию {index2}"
    _reply(message, f"{msg}✅")

@bot.message_handler(commands=['level_rename', 'renamelevel', 'levelrename'])
@admin_only
@locked
@_admin_snapshot
def level_rename_command(message):
    global levels
    args = message.text.split()[1:]

    if not args:
        _reply(message, "Пожалуйста, укажите номер уровня и название!")
        return

    try:
        index = int(args[0])
    except ValueError:
        _reply(message, "Номер не найден! 🚫")
        return

    if index < 1 or index > levels_num or index > len(levels):
        _reply(message, f"Номер не найден! 🚫")
        return

    old_name = levels.level[index - 1]
    name = ' '.join(args[1:])
    levels.loc[index - 1, "level"] = name
    update_lookup_dictionaries()

    msg = f"Уровень {old_name} теперь называется {name}"
    _reply(message, f"{msg}✅")

# Валидация T/t для /lp и /slp
def _validate_tt(T, t):
    if not np.isfinite(T) or not np.isfinite(t) or T <= 0 or t <= 0 or T <= t:
        return False
    return True


@bot.message_handler(commands=['lp', 'levelpercent', 'level_percent', 'setlevelpercent'])
@admin_only
@locked
@_admin_snapshot
def level_percent(message):
    global levels

    args = message.text.split()[1:]

    if len(args) < 3:
        _reply(
            message,
            "Формат: /levelpercent <номер или название уровня> <T> <t>\n"
            "Пример: /levelpercent 228 100 50"
        )
        return

    try:
        T = float(args[-2].strip().replace('%', '').replace(',', '.'))
        t = float(args[-1].strip().replace('%', '').replace(',', '.'))
    except ValueError:
        _reply(message, "T и t должны быть числами! 🚫")
        return

    if not _validate_tt(T, t):
        _reply(
            message,
            "Значения должны быть положительными, причем T должен быть больше t! 🚫"
        )
        return

    if 'T' not in levels.columns:
        levels['T'] = 99
    if 't' not in levels.columns:
        levels['t'] = 50

    index = None

    if len(args) == 3:
        try:
            index = int(args[0])
        except ValueError:
            index = None

    if index is not None:
        if index < 1 or index > levels_num or index > len(levels):
            _reply(message, "Номер не найден! 🚫")
            return

        df_index = index - 1
        name = levels.level[df_index]
    else:
        name = ' '.join(args[:-2]).strip()

        if not name:
            _reply(message, "Не указано название уровня! 🚫")
            return

        matched = levels.loc[
            levels['level'].astype(str).str.strip().str.lower() == name.lower()
        ]

        if matched.empty:
            _reply(message, "Уровень не найден! 🚫")
            return

        df_index = matched.index[0]
        name = levels.loc[df_index, 'level']

    T_value = int(T) if float(T).is_integer() else T
    t_value = int(t) if float(t).is_integer() else t

    levels.loc[df_index, 'T'] = T_value
    levels.loc[df_index, 't'] = t_value

    msg = f"Уровню {name} установлен эндинг процент {T_value}, лист процент {t_value}"
    _reply(message, f"{msg} ✅")


@bot.message_handler(commands=['slp', 'splp', 'splevelpercent', 'sp_level_percent', 'speciallevelpercent'])
@admin_only
@locked
@_admin_snapshot
def sp_level_percent(message):
    global special_levels

    args = message.text.split()[1:]

    if len(args) < 3:
        _reply(
            message,
            "Формат: /splevelpercent <название особого уровня> <T> <t>\n"
            "Пример: /splevelpercent Silent Aeternus 100 50"
        )
        return

    try:
        T = float(args[-2].strip().replace('%', '').replace(',', '.'))
        t = float(args[-1].strip().replace('%', '').replace(',', '.'))
    except ValueError:
        _reply(message, "T и t должны быть числами! 🚫")
        return

    if not _validate_tt(T, t):
        _reply(
            message,
            "Значения должны быть положительными, причем T должен быть больше t! 🚫"
        )
        return

    if 'T' not in special_levels.columns:
        special_levels['T'] = 99
    if 't' not in special_levels.columns:
        special_levels['t'] = 50

    spname = ' '.join(args[:-2]).strip()

    if not spname:
        _reply(message, "Не указано название особого уровня! 🚫")
        return

    if 'splevel' not in special_levels.columns:
        _reply(message, "Особый уровень не найден! 🚫")
        return

    matched = special_levels.loc[
        special_levels['splevel'].astype(str).str.strip().str.lower() == spname.lower()
    ]

    if matched.empty:
        _reply(message, "Особый уровень не найден! 🚫")
        return

    index = matched.index[0]

    T_value = int(T) if float(T).is_integer() else T
    t_value = int(t) if float(t).is_integer() else t

    special_levels.loc[index, 'T'] = T_value
    special_levels.loc[index, 't'] = t_value

    msg = f"Уровню {spname} установлен эндинг процент {T_value}, лист процент {t_value}"
    _reply(message, f"{msg} ✅")


# Вспомогательные функции

def _clean_percent(value):
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass

    try:
        value = float(str(value).strip().replace(',', '.'))
    except (ValueError, TypeError):
        return None

    if not np.isfinite(value) or value <= 0:
        return None

    return value


def _find_percent_row(df, column, lower_name):
    if df is None or df.empty or column not in df.columns:
        return None

    mask = df[column].astype(str).str.strip().str.lower() == lower_name
    if not mask.any():
        return None

    return mask.idxmax()


def _get_percent_fields(df, index):
    if index is None or index not in df.index:
        return None, None

    T = _clean_percent(df.at[index, 'T'] if 'T' in df.columns else None)
    t = _clean_percent(df.at[index, 't'] if 't' in df.columns else None)

    return T, t


def percents(name: str):
    """Cached wrapper around _percents_uncached (memoised per set).

    levels / special_levels are static between reloads, so the same name always
    resolves to the same (T, t). The lookup below is a dict hit instead of the
    pandas string scans _percents_uncached does on a cold call.
    """
    name = str(name).strip()
    if not name:
        return None, None

    lower_name = name.lower()
    cached = _percent_cache.get(lower_name)
    if cached is not None:
        return cached

    result = _percents_uncached(name)
    _percent_cache[lower_name] = result
    return result


def _percents_uncached(name: str):
    """
    Возвращает (T, t), где:
    T — ending percent,
    t — list percent.

    Сначала ищет значения в special_levels.
    Если значения не найдены или заполнены частично, использует связанный уровень из levels.
    Затем выполняет поиск по levels напрямую.
    """
    name = str(name).strip()
    if not name:
        return None, None

    lower_name = name.lower()

    T = None
    t = None

    # 1. Поиск в special_levels
    sp_index = _find_percent_row(special_levels, 'splevel', lower_name)
    if sp_index is not None:
        sp_T, sp_t = _get_percent_fields(special_levels, sp_index)

        if sp_T is not None:
            T = sp_T
        if sp_t is not None:
            t = sp_t

        # Если в special_levels есть только часть значений,
        # добиваем их из обычного уровня, к которому привязан особый уровень
        if 'level' in special_levels.columns:
            linked_level = str(special_levels.at[sp_index, 'level']).strip()
            if linked_level:
                linked_index = _find_percent_row(levels, 'level', linked_level.lower())
                if linked_index is not None:
                    linked_T, linked_t = _get_percent_fields(levels, linked_index)

                    if T is None:
                        T = linked_T
                    if t is None:
                        t = linked_t

        if T is not None and t is not None:
            return T, t

    # 2. Поиск в levels
    lv_index = _find_percent_row(levels, 'level', lower_name)
    if lv_index is not None:
        lv_T, lv_t = _get_percent_fields(levels, lv_index)

        if T is None:
            T = lv_T
        if t is None:
            t = lv_t

    if T is not None and t is not None:
        return T, t

    return None, None


def progress_formula(name: str):
    level_name, percent = _split_level_and_percent(str(name).strip())

    if percent is None:
        return levels_num

    if not level_name:
        return levels_num

    T, t = percents(level_name)
    place = level_place(level_name)

    if place >= levels_num or place <= 0 or T is None or t is None:
        return levels_num

    if percent < t or percent > 99 or T <= 0 or t <= 0 or T <= t:
        return levels_num

    a = 2
    b = 3 + 8 / np.sqrt(place)

    try:
        result = place * a * ((T / percent) ** (np.log(b / a) / np.log(T / t)))
    except (FloatingPointError, ZeroDivisionError, ValueError):
        return levels_num

    if result < 1 or result > levels_num:
        return levels_num

    return result

# Поиск места уровня
def level_place(name):
    # Проверяем, есть ли уровень в особых
    name = special_to_normal.get(name, name)
    # level_name_lower хранит lowercase -> исходное имя, поэтому поиск
    # нечувствителен к регистру; level_to_index хранит исходное имя.
    normal = level_name_lower.get(name.lower(), name)
    # Возвращает 1-базированное место уровня (как раньше, когда row 0 был dummy)
    idx = level_to_index.get(normal)
    if idx is None:
        return levels_num
    return idx + 1

# Подсчет очков за рекорд
def find_level_place(name):
    if name.find('%') != -1:
        if CHALLENGE_MSG:
            return levels_num
        return progress_formula(name)
    return level_place(name)

# Подсчет очков за рекорды

FORMULA_POWER = 3

def main_formula(places):
    places = [float(levels_num if p is None or p <= 0 else p) for p in places]
    places.sort()
    best = places[:FORMULA_NUM]
    while len(best) < FORMULA_NUM:
        best.append(float(levels_num))
    powered = [b ** (-1.0 / FORMULA_POWER) for b in best]
    return (np.sum(powered) / FORMULA_NUM) ** (-FORMULA_POWER)


def _place_cached(name):
    """find_level_place for one record string, memoised. Never returns 0."""
    place = _place_cache.get(name)
    if place is None:
        place = find_level_place(name)
        if place is None or place <= 0:
            place = levels_num
        place = float(place)
        _place_cache[name] = place
    return place


def score_places(places):
    """Vectorised main_formula for a 2-D array of places (rows x records)."""
    p = np.asarray(places, dtype=float)
    if p.ndim == 1:
        return main_formula(p)
    if p.size == 0:
        return np.zeros(len(p), dtype=float)
    # A 0 place would zero the product and float the row to the top.
    p = np.where(p <= 0, float(levels_num), p)
    p = np.sort(p, axis=1)[:, :FORMULA_NUM]
    pad = FORMULA_NUM - p.shape[1]
    if pad > 0:
        p = np.hstack([p, np.full((len(p), pad), float(levels_num))])
    powered = p ** (-1.0 / FORMULA_POWER)
    return (np.sum(powered, axis=1) / FORMULA_NUM) ** (-FORMULA_POWER)


def score_frame(df):
    """Score every row of a top at once, instead of row by row."""
    if df is None or len(df) == 0:
        return np.zeros(0, dtype=float)
    cols = [f'level{i}' for i in range(1, RECORDS_NUM + 1) if f'level{i}' in df.columns]
    if not cols:
        return np.full(len(df), float(levels_num))
    # No special case for CHALLENGE_MSG boards: find_level_place already
    # returns levels_num for percentage records there, while plain level
    # records must still count. Ignoring the flag here scored every row as
    # levels_num on the challenge and platformer boards.
    places = np.column_stack([
        df[c].astype(str).map(lambda x: _place_cached(_record_base(x))).to_numpy(dtype=float) for c in cols
    ])
    return score_places(places)


# Вывод строки с данными игрока
def format_response(i, value, num, place_override=None):
    country_info = get_country_info(value['country'])
    place_str = place_override if place_override is not None else f"{i+1})"
    s = f"{place_str} {country_info['flag']}{value['player']} ("

    places = get_places(value, num)

    levels_list = []
    for j in range(1, FORMULA_NUM+1):
        col = f"level{j}"
        if value[col] != no_level:
            levels_list.append(_record_base(str(value[col])))

    avg = main_formula(places)
    s += ', '.join(levels_list) + f') - {avg:.2f}\n'
    return s

# Взятие массива мест из строки
def get_places(value, num):
    return [_place_cached(_record_base(value[f"level{j}"])) for j in range(1, num+1)]

# Вычисление по формуле для целой строки
def compare_row(row):
    places = get_places(row, num=RECORDS_NUM)
    return main_formula(places)

# Сортировка рекордов игрока
def sort_records(player, new_record=no_level):
    records = []

    for i in range(1, RECORDS_NUM + 1):
        col = f'level{i}'
        record = player[col]

        try:
            if pd.isna(record):
                record = no_level
        except (TypeError, ValueError):
            pass

        if record != no_level:
            try:
                place = find_level_place(_record_base(record))
            except Exception:
                place = levels_num

            if place >= levels_num:
                record = no_level

        records.append(record)

    if new_record is None:
        new_record = no_level

    try:
        if pd.isna(new_record):
            new_record = no_level
    except (TypeError, ValueError):
        pass

    if new_record != no_level:
        try:
            new_place = find_level_place(_record_base(new_record))
        except Exception:
            new_place = levels_num

        if new_place >= levels_num:
            new_record = no_level

    records.append(new_record)
    records.sort(key=lambda r: find_level_place(_record_base(r)) if r != no_level else levels_num)

    player_copy = player.copy()

    for i in range(1, RECORDS_NUM + 1):
        col = f'level{i}'
        player_copy[col] = records[i - 1]

    return player_copy

# Сортировка игроков в топе
def sort_list(top):
    # Вычисляем очки для всех строк и записываем во временный столбец
    top['temp_score'] = score_frame(top)

    # Сортируем DataFrame по этому столбцу (ascending=False, если больше очков = выше место)
    # Если меньше очков = выше место, оставьте по умолчанию (ascending=True)
    top_sorted = top.sort_values(by='temp_score').reset_index(drop=True)

    # Удаляем временный столбец
    top_sorted = top_sorted.drop(columns=['temp_score'])

    # Обновляем лучшее место
    for i in range(len(top_sorted)):
        if top_sorted.loc[i, 'best_place'] > i + 1:
            top_sorted.loc[i, 'best_place'] = i + 1

    return top_sorted


# Топ игроков по стране
def country_top(country):
    top = world
    # Accept either the country key or any stored spelling of it, so a board
    # is not split across 'Россия' / 'Russia' style duplicates.
    key = country_canonical.get(country, country)
    names = country_variants.get(key) or {country}
    return top[top['country'].isin(names)].reset_index(drop=True)

# Место игрока в стране
def place_in_country(player):
    country = player['country']
    top = country_top(country)
    matches = top[top['player'] == player['player']].index
    if len(matches) == 0:
        return None
    return matches[0] + 1

# Запись логов (короткий алиас поверх стандартного логгера)
def log(msg):
    logger.info(msg)

# Команды для кнопок

user_data = {}
user_data_limit = 200
page_size = 30
# Pages (of 30) are grouped into clusters of 600 players so the inline keyboard
# shows only the ~20 page buttons of the current cluster instead of ~90 at once;
# the ◀️/▶️ buttons jump between clusters (showing each cluster's range).
cluster_size = 600
pages_per_cluster = cluster_size // page_size


def _cluster_bounds(data, cluster_idx):
    """First and last page index (end exclusive) of a cluster."""
    start = cluster_idx * pages_per_cluster
    end = min(start + pages_per_cluster, len(data["pages"]))
    return start, end


def _cluster_label(data, cluster_idx):
    """Player range covered by a cluster, e.g. '601-1200'."""
    page_ranges = data["page_ranges"]
    c_start, c_end = _cluster_bounds(data, cluster_idx)
    return f"{page_ranges[c_start].split('-')[0]}-{page_ranges[c_end-1].split('-')[1]}"


def generate_page(message, top, begin, end):
    chat_id = message.chat.id
    pages = []
    page_ranges = []

    total_items = end - begin
    num_pages = (total_items + page_size - 1) // page_size

    for page in range(num_pages):
        start_idx = page * page_size
        end_idx = min(start_idx + page_size, total_items)

        response = ""
        for i, row in top[begin:end].iloc[start_idx:end_idx].iterrows():
            response += format_response(i, row, RECORDS_NUM)

        pages.append(response)
        page_ranges.append(f"{begin + start_idx + 1}-{begin + end_idx}")

    if chat_id not in user_data and len(user_data) >= user_data_limit:
        user_data.pop(next(iter(user_data)))

    user_data[chat_id] = {
        "pages": pages,
        "page_ranges": page_ranges,
        "current_page": 0,
    }

    show_page(message)


def show_page(message):
    chat_id = message.chat.id
    data = user_data.get(chat_id)
    if not data or not data["pages"]:
        return

    current_page = data["current_page"]

    pages = data["pages"]
    page_ranges = data["page_ranges"]
    num_pages = len(pages)

    # Page view: only the pages of the current cluster get buttons.
    cluster_idx = current_page // pages_per_cluster
    c_start, c_end = _cluster_bounds(data, cluster_idx)

    buttons = []
    for idx in range(c_start, c_end):
        label = page_ranges[idx]
        if idx == current_page:
            label = f"• {label} •"
        buttons.append(types.InlineKeyboardButton(text=label, callback_data=f"page_{idx}"))

    keyboard = [buttons[i:i+4] for i in range(0, len(buttons), 4)]

    num_clusters = (num_pages + pages_per_cluster - 1) // pages_per_cluster
    # ◀️/▶️ step between clusters, not pages (pages are picked from the grid),
    # and show the range each arrow leads to.
    nav_buttons = []
    if cluster_idx > 0:
        nav_buttons.append(types.InlineKeyboardButton(
            text=f"◀️ {_cluster_label(data, cluster_idx - 1)}", callback_data="prev"))
    if cluster_idx < num_clusters - 1:
        nav_buttons.append(types.InlineKeyboardButton(
            text=f"{_cluster_label(data, cluster_idx + 1)} ▶️", callback_data="next"))
    if nav_buttons:
        keyboard.append(nav_buttons)

    _send_page(chat_id, message, pages[current_page], keyboard)


def _send_page(chat_id, message, page_content, keyboard):
    try:
        # Редактируем оригинальное сообщение
        bot.edit_message_text(
            chat_id=chat_id,
            message_id=message.message_id,
            text=page_content,
            reply_markup=types.InlineKeyboardMarkup(keyboard)
        )
    except telebot.apihelper.ApiTelegramException as e:
        if "message is not modified" in str(e):
            return
        bot.send_message(chat_id, text=page_content, reply_markup=types.InlineKeyboardMarkup(keyboard))
    except Exception:
        bot.send_message(chat_id, text=page_content, reply_markup=types.InlineKeyboardMarkup(keyboard))

@bot.callback_query_handler(func=lambda call: True)
def handle_button(call):
    if call.data.startswith("set_"):
        _handle_set_button(call)
        return

    chat_id = call.message.chat.id
    data = user_data.get(chat_id)
    if not data:
        return

    current_page = data["current_page"]

    if call.data.startswith("page_"):
        new_page = int(call.data.split("_")[1])
        if 0 <= new_page < len(data["pages"]):
            data["current_page"] = new_page
            show_page(call.message)
    elif call.data == "prev":
        cluster_idx = current_page // pages_per_cluster
        if cluster_idx > 0:
            data["current_page"] = (cluster_idx - 1) * pages_per_cluster
            show_page(call.message)
    elif call.data == "next":
        cluster_idx = current_page // pages_per_cluster
        num_clusters = (len(data["pages"]) + pages_per_cluster - 1) // pages_per_cluster
        if cluster_idx < num_clusters - 1:
            data["current_page"] = (cluster_idx + 1) * pages_per_cluster
            show_page(call.message)
    else:
        bot.answer_callback_query(call.id)
        return

    bot.answer_callback_query(call.id)


def _set_top_df(df):
    global world
    world = df


def _top_list(message, label=None):
    if label == 'rc':
        top = world[world.get('in_rc', '') == 'Yes'].reset_index(drop=True).copy()
    else:
        top = world
    args = message.text.split()[1:]

    begin = 0
    end = len(top)
    err = "Неверные номера для команды"

    if not args:
        pass
    elif len(args) < 2:
        try:
            end = int(args[0])
        except ValueError:
            _reply(message, err)
            return
        if end < 1 or end > len(top):
            _reply(message, err)
            return
    else:
        try:
            begin = int(args[0]) - 1
            end = int(args[1])
        except ValueError:
            _reply(message, err)
            return
        if end < 1 or end > len(top) or begin < 0 or begin >= len(top) or begin >= end:
            _reply(message, err)
            return

    generate_page(message, top, begin, end)

def _slayer_profile(message):
    top = world
    args = message.text.split()[1:]

    if not args:
        _reply(message, "Укажите ник после команды")
        return

    try:
        index = int(args[0]) - 1
    except ValueError:
        index = _first_player_match(' '.join(args))

    if index is None or index < 0 or index >= len(top):
        _reply(message, "Слеер не найден!")
        return

    player = top.loc[index]
    country_info = get_country_info(player['country'])

    s = f"Профиль игрока {player['player']}\n"
    s_en = f"{player['player']}'s profile\n"
    s += f"Страна: {country_info['flag']}{country_info['russian_name']}\n"
    s_en += f"Country: {country_info['flag']}{country_info['english_name']}\n"
    s += f"Позиция в топе мира: {index+1}\n"
    s_en += f"Player's place: {index+1}\n"

    rc_copy = world[world.get('in_rc', '') == 'Yes'].reset_index(drop=True).copy()
    rc_match = rc_copy.loc[rc_copy['player'].str.lower() == str(player['player']).lower()]
    if not rc_match.empty:
        rc_index = int(rc_match.index[0])
        rc_position = str(rc_index + 1)
        s += f"Позиция в топе РК: {rc_position}\n"

    country_num = place_in_country(player)
    if country_num is None:
        country_num = "-"
    s += f"Позиция в топе страны: {country_num}\n"
    s_en += f"Player's place in their country: {country_num}\n"
    s += f"Пиковая позиция: {player['best_place']}\n"
    s_en += f"Player's best ever place: {player['best_place']}\n"

    points = compare_row(player)
    s += f"Очки: {points:.2f}\n"
    s_en += f"Points: {points:.2f}\n"
    levels_list = []
    for i in range(1, FORMULA_NUM+1):
        col = f"level{i}"
        if player[col] != no_level:
            levels_list.append(_record_base(str(player[col])))
    levels_text = ', '.join(levels_list)
    s += "Рекорды: " + levels_text
    s_en += "Records: " + levels_text

    _reply(message, f"{s}")

def _slayer_add(message):
    """Add a slayer, optionally with a country.

    Format: /wslayeradd Player[, Country]
    """

    top = world
    raw = message.text.split()[1:]

    if not raw:
        _reply(message, "Пожалуйста, укажите ник слеера!")
        return

    parts = ' '.join(raw).split(',')
    name = parts[0].strip()
    country = parts[1].strip() if len(parts) > 1 else 'Unknown'

    if not name:
        _reply(message, "Пожалуйста, укажите ник слеера!")
        return

    if name.lower() in top['player'].str.lower().values:
        _reply(message, "Этот слеер уже есть в топе! 🚫")
        return

    player = [name]
    for _ in range(RECORDS_NUM):
        player.append(no_level)
    player.append(country)
    player.append(len(top) + 1)
    player.append('')
    new_id = int(top['id'].max()) + 1 if top['id'].notna().any() else 1
    player.append(new_id)
    top.loc[len(top)] = player

    if country != 'Unknown':
        msg = f"Игрок {name} ({country}) добавлен в топ. Номер {len(top)}"
    else:
        msg = f"Игрок {name} добавлен в топ. Номер {len(top)}"
    _reply(message, f"{msg}✅")

def _slayer_country(message):
    top = world
    args = message.text.split()[1:]

    if not args:
        _reply(message, "Пожалуйста, укажите ник слеера и страну через запятую!")
        return

    command = ' '.join(args)
    parts = command.split(',')
    name = parts[0].strip()
    country = parts[1].strip() if len(parts) > 1 else 'Unknown'

    if not name:
        _reply(message, "Пожалуйста, укажите ник слеера и страну через запятую!")
        return

    matches = top.loc[top['player'].str.lower() == name.lower()]
    if matches.empty:
        _reply(message, "Слеер не найден! 🚫")
        return

    index = matches.index[0]
    top.loc[index, "country"] = country

    msg = f"Игрок {name} теперь представляет страну {country}"
    _reply(message, f"{msg}✅")

def _slayer_delete(message):
    top = world
    args = message.text.split()[1:]

    if not args:
        _reply(message, "Пожалуйста, укажите ник игрока!")
        return

    name = ' '.join(args).strip()
    matches = top.loc[top['player'].str.lower() == name.lower()]
    if matches.empty:
        _reply(message, "Слеер не найден! 🚫")
        return

    index = matches.index[0]
    _set_top_df(top.drop(index).reset_index(drop=True))

    msg = f"Слеер {name} удален с позиции {index+1}"
    _reply(message, f"{msg}✅")

def _slayer_rename(message):
    top = world
    args = message.text.split()[1:]

    if not args:
        _reply(message, "Пожалуйста, укажите ник игрока и новый ник через запятую!")
        return

    command = ' '.join(args)
    parts = command.split(',')
    old_name = parts[0].strip()
    new_name = parts[1].strip() if len(parts) > 1 else ''

    if not old_name or not new_name:
        _reply(message, "Пожалуйста, укажите ник игрока и новый ник через запятую!")
        return

    matches = top.loc[top['player'].str.lower() == old_name.lower()]
    if matches.empty:
        _reply(message, "Слеер не найден! 🚫")
        return

    index = matches.index[0]
    top.loc[index, "player"] = new_name

    msg = f"У игрока {old_name} теперь ник {new_name}"
    _reply(message, f"{msg}✅")


def _slayer_sort(message):
    _set_top_df(sort_list(world))
    msg = f"Топ отсортирован"
    _reply(message, f"{msg}✅")


def _join_achievements(parts):
    """parts = [(глагол, описание уровня), ...]. Глагол пишется только при смене."""
    texts = []
    last_verb = None
    for verb, text in parts:
        texts.append(text if verb == last_verb else f"{verb} {text}")
        last_verb = verb
    if len(texts) == 1:
        return texts[0]
    return ', '.join(texts[:-1]) + AND_WORD[parts[0][0] in EN_VERBS] + texts[-1]

EN_VERBS = ('has beaten', 'has verified', 'got', 'now has')
AND_WORD = {True: ' and ', False: ' и '}

def full_rc_msg(rc_top, player, index, record, past_place='_', yt_link='', verify=False, new_player=False, records=None, lowered=(), firsts=(), world_firsts=(), mobile_firsts=()):
    country_info = get_country_info(player['country'])
    player_name = player['player']
    mobile = ""
    mobile_prog = ""
    if MOBILE_MSG:
        mobile = "мобильный "
        mobile_prog = "мобильном "
    challenge = "демон"
    if CHALLENGE_MSG == "chal":
        challenge = "челлендж"
    elif CHALLENGE_MSG == "plat":
        challenge = "пемон"

    records = records or [(record, verify)]
    parts = []
    for name, verified in records:
        level_part, percent_value = _split_level_and_percent(name)
        top_place = "на телефоне" if name in mobile_firsts else "в мире" if name in world_firsts else ""
        where = [text for text in (top_place, "в РК" if name in firsts else "") if text]
        first = f" (первым {' и '.join(where)})" if where else ""
        if percent_value is not None:
            verb = "теперь имеет" if name in lowered else "ставит"
            parts.append((verb, f"{percent_value:g}% на топ-{find_level_place(level_part)} {mobile_prog}демоне {level_part}{first}"))
        else:
            verb = "верифицирует" if verified else "проходит"
            parts.append((verb, f"топ-{find_level_place(name)} {mobile}{challenge} {name}{first}"))
    s = f"{country_info['flag']}{player_name} {_join_achievements(parts)}"
    if new_player:
        s += f" и встаёт в топ на {index+1} место"
    elif past_place != index+1:
        move = "опускается" if past_place < index+1 else "поднимается"
        s += f" и {move} c {past_place} на {index+1} место"
    else:
        s += f" и остается на {index+1} месте"
    points = compare_row(player)
    s += f" c {points:.2f} очками,"

    if index < len(rc_top) - 1:
        other = rc_top.loc[index+1]
        other_info = get_country_info(other['country'])
        s += f" выше {other_info['flag']}{other['player']}"
    if index > 0:
        other = rc_top.loc[index-1]
        other_info = get_country_info(other['country'])
        s += f" и ниже {other_info['flag']}{other['player']}"
    s += "."
    if yt_link != '':
        s += f"\n\n{yt_link}"

    s += "\n\n@rcgdrating"
    return s

def full_en_msg(player, index, record, past_place='_', yt_link='', verify=False, new_player=False, records=None, lowered=(), world_firsts=(), mobile_firsts=()):
    country_info = get_country_info(player['country'])
    player_name = player['player']
    mobile = ""
    if MOBILE_MSG:
        mobile = "mobile "
    challenge = "demon"
    if CHALLENGE_MSG == "chal":
        challenge = "challenge"
    elif CHALLENGE_MSG == "plat":
        challenge = "pemon"

    records = records or [(record, verify)]
    parts = []
    for name, verified in records:
        level_part, percent_value = _split_level_and_percent(name)
        if name in mobile_firsts:
            first = " as the first mobile victor"
        else:
            first = " as the first victor" if name in world_firsts else ""
        if percent_value is not None:
            verb = "now has" if name in lowered else "got"
            parts.append((verb, f"{percent_value:g}% on {level_part} (#{find_level_place(level_part)} {mobile}{challenge}){first}"))
        else:
            verb = "has verified" if verified else "has beaten"
            parts.append((verb, f"{name} (#{find_level_place(name)} {mobile}{challenge}){first}"))
    s = f"{country_info['flag']}{player_name} {_join_achievements(parts)}."
    many = len(parts) > 1
    if lowered:
        reason = "these changes" if many else "this change"
    else:
        reason = "those achievements" if many else "that achievement"
    s += f" Following {reason} the player "
    if new_player:
        s += f"ranks up to #{index+1}"
    elif past_place != index+1:
        move = "ranks down" if past_place < index+1 else "ranks up"
        s += f"{move} from #{past_place} to #{index+1}"
    else:
        s += f"still stays at #{index+1}"
    points = compare_row(player)
    s += f" with {points:.2f} points,"

    if index < len(world) - 1:
        other = world.loc[index+1]
        other_info = get_country_info(other['country'])
        s += f" above {other_info['flag']}{other['player']}"
    if index > 0:
        other = world.loc[index-1]
        other_info = get_country_info(other['country'])
        s += f" and below {other_info['flag']}{other['player']}"
    s += "."

    if yt_link != '':
        s += f"\n\n{yt_link}"

    s += "\n\n@gdrating"

    return s


# Команды для взаимодействия с топом

@bot.message_handler(commands=['world', 'w', 'list'])
def world_command(message):
    _top_list(message)

@bot.message_handler(commands=['rc'])
def rc_command(message):
    _top_list(message, 'rc')

@bot.message_handler(commands=['world_slayer', 'ws', 'player', 'profile', 'p', 'rc_slayer', 'rcs', 's', 'slayer'])
def world_slayer_command(message):
    _slayer_profile(message)

@bot.message_handler(commands=['worldslayeradd', 'wsa', 'rcslayeradd', 'rcsa', 'rsa', 'slayeradd', 'sa'])
@admin_only
@locked
@_admin_snapshot
def world_slayer_add_command(message):
    _slayer_add(message)

@bot.message_handler(commands=['worldslayercountry', 'wsc', 'rcslayercountry', 'rcsc', 'rsc', 'sc'])
@admin_only
@locked
def world_slayer_country_command(message):
    _slayer_country(message)

@bot.message_handler(commands=['worldslayerdelete', 'wsd', 'rcslayerdelete', 'rcsd', 'rsd', 'sd'])
@admin_only
@locked
@_admin_snapshot
def world_slayer_delete_command(message):
    _slayer_delete(message)

@bot.message_handler(commands=['worldslayerrename', 'wsr', 'rcslayerrename', 'rcsr', 'rsr', 'sr'])
@admin_only
@locked
@_admin_snapshot
def world_slayer_rename_command(message):
    _slayer_rename(message)


@bot.message_handler(commands=['wsort', 'sort'])
@admin_only
@locked
@_admin_snapshot
def world_sort_command(message):
    _slayer_sort(message)

@bot.message_handler(commands=['country', 'c'])
def country_top_command(message):
    args = message.text.split()[1:]
    if not args:
        _reply(message, "Укажите страну")
        return

    country = ' '.join(args)
    info = get_country_info(country)

    top = country_top(country)
    if len(top) == 0:
        _reply(message, "Игроков не найдено")
        return

    generate_page(message, top, 0, len(top))

def _find_canonical_level_name(name):
    name = str(name).strip()
    if not name:
        return None

    return splevel_name_lower.get(name.lower()) or level_name_lower.get(name.lower())


def _split_level_and_percent(record):
    record = str(record).strip()

    if not record.endswith('%'):
        return record, None

    without_percent = record[:-1].strip()

    if ' ' in without_percent:
        level_part, percent_text = without_percent.rsplit(' ', 1)
    else:
        level_part, percent_text = '', without_percent

    try:
        percent_value = float(percent_text.strip().replace(',', '.'))
    except ValueError:
        return record, None

    if not np.isfinite(percent_value):
        return record, None

    return level_part.strip(), percent_value


def _record_level_part(record):
    record = str(record).strip()
    level_part, percent_value = _split_level_and_percent(record)

    if percent_value is None:
        return record

    return level_part


def _record_base(record):
    """Strip the |link suffix from a record, returning the base record for level lookup."""
    record = str(record).strip()
    if '|' in record:
        return record.split('|', 1)[0]
    return record


def normalize_record(record):
    try:
        if pd.isna(record):
            return no_level
    except (TypeError, ValueError):
        pass

    record = str(record).strip()
    record = _strip_zalgo(record)

    if not record or record == no_level:
        return record

    level_part, percent_value = _split_level_and_percent(record)

    if percent_value is None:
        canonical = _find_canonical_level_name(record)
        return canonical if canonical is not None else record

    canonical_level = _find_canonical_level_name(level_part)
    if canonical_level is None:
        return record

    if percent_value.is_integer():
        percent_text = str(int(percent_value))
    else:
        percent_text = str(percent_value)

    return f"{canonical_level} {percent_text}%"


def _normalize_player_records(player, num):
    player = player.copy()

    for i in range(num):
        col = f"level{i + 1}"

        if col not in player.index:
            continue

        value = player[col]

        try:
            if pd.isna(value):
                player[col] = no_level
                continue
        except (TypeError, ValueError):
            pass

        if value != no_level:
            player[col] = normalize_record(value)

    return player


def _prepare_player_for_record(player, record, num):
    player = _normalize_player_records(player, num)
    records = [_record_base(player[f"level{i + 1}"]) for i in range(num)]

    new_base = _record_level_part(record)

    if record in records:
        return player, 'duplicate'

    if record.endswith('%') and new_base in records:
        return player, 'duplicate'

    for i in range(num):
        existing = records[i]

        if existing.endswith('%'):
            if new_base == _record_level_part(existing) or record == _record_level_part(existing):
                player[f"level{i + 1}"] = no_level
                break

    return player, None


def _fulladd_one(player_name, record):
    """Mirror /fulladd's per-board record mutation without sending/snapshotting.

    Returns (status, detail, new_world):
      added      -> ((new_index, changed_player, record, past_place), new_world)
      duplicate  -> (None, world)
      not_in_list-> (None, world)
      not_found  -> (None, world)
    """
    place = find_level_place(record)
    if place == levels_num:
        return ('not_in_list', None, world)
    matches = world.loc[world['player'].str.lower() == player_name.lower()]
    if matches.empty:
        return ('not_found', None, world)
    index = matches.index[0]
    player = world.loc[index]
    player, status = _prepare_player_for_record(player, record, RECORDS_NUM)
    if status == 'duplicate':
        return ('duplicate', None, world)
    changed_player = sort_records(player, new_record=record)
    new_world = world.copy()
    new_world.loc[index] = changed_player
    new_world = sort_list(new_world)
    new_index = int(new_world.loc[new_world['player'].str.lower() == changed_player['player'].lower()].index[0])
    return ('added', (new_index, changed_player, record, index + 1), new_world)


@bot.message_handler(commands=['fulladd', 'post', 'add'])
@admin_only
@locked
@_admin_snapshot
def full_add_command(message):
    """Add one or more records to a player.

    Format: /fulladd Player, Record1, [Link1], Record2, [Link2], ...
    A part after a record containing "/" is treated as that record's link;
    otherwise it is a separate record. Links are optional.

    Example: /fulladd Zoink, GRIEF, https://youtu.be/abc, Heliopolis 85%
    """
    global world

    args = message.text.split()[1:]

    # Флаги стоят сразу после команды: -v верификация, -n новый игрок
    flags = ''
    to_rc = False
    frc = False
    f = False
    fom = False
    while args and args[0].lower() in ('-v', '-n', '-vn', '-nv', '-rc', '-frc', '-f', '-fom'):
        flag = args.pop(0)[1:].lower()
        if flag == 'rc':
            to_rc = True
        elif flag == 'frc':
            frc = True
        elif flag == 'f':
            f = True
        elif flag == 'fom':
            fom = True
        else:
            flags += flag
    verify = 'v' in flags
    new_player = 'n' in flags

    if to_rc and not new_player:
        _reply(message, "Флаг -rc только для нового игрока, для остальных есть /torc 🚫")
        return

    if not args:
        _reply(message, "Напишите команду в правильном формате!")
        return

    command = ' '.join(args)
    # Чтобы "Level1 -v Level2" работало и без запятой перед -v / -frc
    command = re.sub(r',?\s+((?:-(?:v|frc|fom|f)\s+)+)', r', \1', command, flags=re.IGNORECASE)
    arr = command.split(',')

    if len(arr) < 2:
        _reply(message, "Напишите команду в правильном формате!")
        return

    args = [el.strip() for el in arr]

    player_name = _strip_zalgo(args[0])
    parts = args[1:]

    if not parts:
        _reply(message, "Напишите команду в правильном формате!")
        return

    # Parse parts into (record, yt_link, verified) triples.
    # A part containing "/" after a record is treated as that record's link.
    records = []
    firsts = set()  # рекорды с пометкой "первым в РК"
    world_firsts = set()  # first victor / "первым в мире"
    mobile_firsts = set()  # first mobile victor / "первым на телефоне"
    i = 0
    while i < len(parts):
        part, inline = _split_record_flags(parts[i])
        verified = verify or 'v' in inline  # -v перед ником или перед уровнем
        record = normalize_record(part)
        if frc or 'frc' in inline:
            firsts.add(record)
        if f or 'f' in inline:
            world_firsts.add(record)
        if fom or 'fom' in inline:
            mobile_firsts.add(record)
        i += 1
        yt_link = ''
        if i < len(parts) and '/' in parts[i]:
            yt_link = parts[i]
            i += 1
        records.append((record, yt_link, verified))

    # Необязательная страна нового игрока: /add -n Player, Россия, Level, [Link]
    country = None
    if new_player and len(parts) > 1:
        first = _split_record_flags(parts[0])[0]
        if find_level_place(_record_base(normalize_record(first))) >= levels_num:
            info = get_country_info(first)
            if not info['flag']:
                _reply(message, f"{first}: не найден ни такой уровень, ни такая страна 🚫")
                return
            country = info['russian_name']
            records = records[1:]

    # Верификация и так первое прохождение, пометки "первый" с ней не ставятся
    if any(v and r in firsts | world_firsts | mobile_firsts for r, _, v in records):
        _reply(message, "-v нельзя вместе с -f, -frc и -fom 🚫")
        return

    if mobile_firsts and not MOBILE_MSG:
        _reply(message, "-fom только для мобильного топа, не учитывается")
        mobile_firsts.clear()

    if new_player:
        existing = world.loc[world['player'].str.lower() == player_name.lower()]
        if not existing.empty:
            row = _normalize_player_records(existing.iloc[0], RECORDS_NUM)
            if any(row[f'level{i}'] != no_level for i in range(1, RECORDS_NUM + 1)):
                _reply(message, "У игрока уже есть рекорды, используйте /add 🚫")
                return
            if country:
                world.loc[existing.index[0], 'country'] = country
        else:
            if all(find_level_place(_record_base(r)) >= levels_num for r, _, _ in records):
                _reply(message, "Уровень не найден! 🚫")
                return
            new_id = int(world['id'].max()) + 1 if world['id'].notna().any() else 1
            world.loc[len(world)] = (
                [player_name] + [no_level] * RECORDS_NUM
                + [country or 'Unknown', len(world) + 1, '', new_id]
            )

        # Чтобы /c сразу видел игрока, даже если такого написания еще не было
        if country:
            key = country_canonical.setdefault(country, country)
            country_variants.setdefault(key, set()).add(country)

    added_world, found_world = False, False

    # До расчета мест и постов, чтобы сразу вышел и пост для РК
    if to_rc:
        world.loc[world['player'].str.lower() == player_name.lower(), 'in_rc'] = 'Yes'

    world_matches = world.loc[world['player'].str.lower() == player_name.lower()]
    if not world_matches.empty:
        found_world = True
        world_index = world_matches.index[0]
        player = world.loc[world_index]

        is_rc = str(player.get('in_rc', '')).lower() == 'yes'

        # Места ДО всех новых рекордов
        past_place = world_index + 1
        rc_past_place = None
        if is_rc:
            rc_subset = world[world.get('in_rc', '') == 'Yes']
            rc_past_place = int(rc_subset.index.get_loc(world_index)) + 1

        if firsts and not is_rc:
            _reply(message, "Игрок не в РК, -frc не учитывается")

        new_player = new_player or compare_row(player) > UNRANKED_POINTS
        done = []   # (рекорд, верификация) для общего поста
        links = []

        for record, yt_link, verified in records:
            points_before = compare_row(player)

            player, status = _prepare_player_for_record(player, record, RECORDS_NUM)

            if status == 'duplicate':
                _reply(message, f"Рекорд {record} уже есть, пропускаю 🚫")
                continue

            # Save old records to detect whether the new one actually
            # displaced something or was dropped (worse than all 6).
            old_records = tuple(player[f'level{i}'] for i in range(1, RECORDS_NUM + 1))

            record_to_store = f"{record}|{yt_link}" if yt_link else record
            player = sort_records(player, new_record=record_to_store)

            changed_player = player
            world.loc[world_index] = changed_player
            world = sort_list(world)
            world_index = int(world.loc[world['player'].str.lower() == changed_player['player'].lower()].index[0])
            added_world = True

            # В пост попадают только рекорды, изменившие очки
            if compare_row(changed_player) < points_before:
                done.append((record, verified))
                if yt_link:
                    links.append(yt_link)

        # Самые сложные уровни (меньший номер) идут в посте первыми
        done.sort(key=lambda item: find_level_place(_record_base(item[0])))

        if done:
            s = format_response(world_index, player, RECORDS_NUM)
            _reply(message, s)

            if is_rc:
                rc_top = world[world.get('in_rc', '') == 'Yes'].reset_index(drop=True).copy()
                rc_index = int(rc_top.loc[rc_top['player'].str.lower() == player['player'].lower()].index[0])
                s = full_rc_msg(
                    rc_top=rc_top,
                    player=player,
                    index=rc_index,
                    record=None,
                    past_place=rc_past_place,
                    yt_link='\n'.join(links),
                    new_player=new_player,
                    records=done,
                    firsts=firsts,
                    world_firsts=world_firsts,
                    mobile_firsts=mobile_firsts,
                )
                _reply(message, s)

            s = full_en_msg(
                player=player,
                index=world_index,
                record=None,
                past_place=past_place,
                yt_link='\n'.join(links),
                new_player=new_player,
                records=done,
                world_firsts=world_firsts,
                mobile_firsts=mobile_firsts,
            )
            _reply(message, s)

    if not found_world:
        _reply(message, "Ничего не добавлено")
        return


def _split_record_flags(part):
    """"-v -frc Level" -> ("Level", {"v", "frc"})"""
    flags = set()
    while True:
        match = re.match(r'-(v|frc|fom|f)\s+', part, flags=re.IGNORECASE)
        if not match:
            return part.strip(), flags
        flags.add(match[1].lower())
        part = part[match.end():]


def _parse_record_parts(parts, verify, frc=False, firsts=None, f=False, world_firsts=None, fom=False, mobile_firsts=None):
    """[части сообщения] -> [(рекорд, ссылка, верификация)]"""
    result = []
    for part in parts:
        if '/' in part and result:  # это ссылка к предыдущему уровню
            record, _, verified = result[-1]
            result[-1] = (record, part, verified)
            continue
        part, inline = _split_record_flags(part)
        verified = verify or 'v' in inline
        if firsts is not None and (frc or 'frc' in inline):
            firsts.add(part)
        if world_firsts is not None and (f or 'f' in inline):
            world_firsts.add(part)
        if mobile_firsts is not None and (fom or 'fom' in inline):
            mobile_firsts.add(part)
        if part:
            result.append((part, '', verified))
    return result


def _drop_full_percent(record):
    """"Level 100%" -> "Level": иначе полное прохождение не засчитывается."""
    level_part, percent = _split_level_and_percent(record)
    return level_part if percent == 100 and level_part else record


def _board_with(index, records):
    """Копия топа, где у игрока index именно эти рекорды. База не меняется."""
    records = sorted(records, key=lambda r: find_level_place(_record_base(r)))[:RECORDS_NUM]
    records += [no_level] * (RECORDS_NUM - len(records))
    board = world.copy()
    name = board.loc[index, 'player']
    for i, record in enumerate(records):
        board.loc[index, f'level{i + 1}'] = record
    board = sort_list(board)
    new_index = int(board.loc[board['player'] == name].index[0])
    return board, new_index


def _rc_position(board, index):
    return int(board[board['in_rc'] == 'Yes'].index.get_loc(index)) + 1


@bot.message_handler(commands=['repost', 'rp'])
@admin_only
@locked
def repost_command(message):
    """/repost Player, что было > что стало
    /repost Player, Level 60% > 80%
    /repost Player, Level 80% > 60%  (понижение; "Level > 60%" тоже можно)
    /repost Player, Level1 60%, Level2 > Level1 80%, Level3
    Пост пишется так, будто было то, что слева, а стало то, что справа.
    Со стрелкой топ и база меняются, если у игрока записано не то, что справа.
    Без стрелки только пишет пост."""
    global world

    usage = "Формат: /repost Player, Level 60% > 80%"
    args = message.text.split()[1:]
    flags = ''
    frc = False
    to_rc = False
    f = False
    fom = False
    while args and args[0].lower() in ('-v', '-n', '-vn', '-nv', '-frc', '-rc', '-f', '-fom'):
        flag = args.pop(0)[1:].lower()
        if flag == 'frc':
            frc = True
        elif flag == 'rc':
            to_rc = True
        elif flag == 'f':
            f = True
        elif flag == 'fom':
            fom = True
        else:
            flags += flag

    command = re.sub(r',?\s+((?:-(?:v|frc|fom|f)\s+)+)', r', \1', ' '.join(args), flags=re.IGNORECASE)
    left, arrow, right = command.partition('>')
    left = [x.strip() for x in left.split(',') if x.strip()]
    right = [x.strip() for x in right.split(',') if x.strip()]

    if not arrow:  # без стрелки: просто перепост уровней
        left, right = left[:1], left[1:]
    if not left or not right:
        _reply(message, usage)
        return

    player_name = _strip_zalgo(left[0])
    matches = world.loc[world['player'].str.lower() == player_name.lower()]
    if matches.empty:
        _reply(message, "Игрок не найден! 🚫")
        return
    index = matches.index[0]

    old = [_drop_full_percent(normalize_record(x)) for x in left[1:]]
    new = []
    raw_firsts, firsts = set(), set()
    raw_world_firsts, world_firsts = set(), set()
    raw_mobile_firsts, mobile_firsts = set(), set()
    parsed = _parse_record_parts(right, 'v' in flags, frc, raw_firsts, f, raw_world_firsts,
                                 fom, raw_mobile_firsts)
    for i, (record, link, verified) in enumerate(parsed):
        is_first = record in raw_firsts
        is_world_first = record in raw_world_firsts
        is_mobile_first = record in raw_mobile_firsts
        # "80%" без названия: берём уровень из левой части
        if re.fullmatch(r'\d+([.]\d+)?%', record):
            if not old:
                _reply(message, usage)
                return
            record = f"{_record_level_part(old[min(i, len(old) - 1)])} {record}"
        record = _drop_full_percent(normalize_record(record))
        if find_level_place(record) >= levels_num:
            _reply(message, f"Уровень {record} не найден или процент слишком мал! 🚫")
            return
        new.append((record, link, verified))
        if is_first:
            firsts.add(record)
        if is_world_first:
            world_firsts.add(record)
        if is_mobile_first:
            mobile_firsts.add(record)
    if not new:
        _reply(message, usage)
        return
    if any(v and r in firsts | world_firsts | mobile_firsts for r, _, v in new):
        _reply(message, "-v нельзя вместе с -f, -frc и -fom 🚫")
        return
    if mobile_firsts and not MOBILE_MSG:
        _reply(message, "-fom только для мобильного топа, не учитывается")
        mobile_firsts.clear()

    # -rc: добавляем в РК до расчета топов, после всех проверок команды
    added_to_rc = to_rc and str(world.loc[index, 'in_rc']).lower() != 'yes'
    if added_to_rc:
        world.loc[index, 'in_rc'] = 'Yes'

    row = _normalize_player_records(world.loc[index], RECORDS_NUM)
    current = [row[f'level{i}'] for i in range(1, RECORDS_NUM + 1) if row[f'level{i}'] != no_level]
    level_of = lambda r: _record_level_part(_record_base(r)).lower()
    new_levels = {level_of(r) for r, _, _ in new}
    old_levels = {level_of(r) for r in old}

    # Если ссылку не написали в команде, берём её из базы ("уровень|ссылка")
    saved = {_record_base(r).lower(): r.split('|', 1)[1] for r in current if '|' in str(r)}
    new = [(r, link or saved.get(r.lower(), ''), v) for r, link, v in new]

    before, before_index = _board_with(
        index, [r for r in current if level_of(r) not in new_levels | old_levels] + old)
    after, after_index = _board_with(
        index, [r for r in current if level_of(r) not in new_levels | old_levels]
        + [f"{r}|{link}" if link else r for r, link, _ in new])

    current_bases = {_record_base(r).lower() for r in current}
    after_bases = {_record_base(str(after.loc[after_index, f'level{i}'])).lower()
                   for i in range(1, RECORDS_NUM + 1)} - {no_level.lower()}
    changed = bool(arrow) and after_bases != current_bases
    if not arrow:
        missing = [r for r, _, _ in new if r.lower() not in current_bases]
        if missing:
            _reply(message, f"Внимание: в базе нет {', '.join(missing)}. Пост посчитан так, будто есть, база не изменена")

    # Понижение: процент того же уровня стал меньше, чем был слева от ">"
    percent_of = lambda r: _split_level_and_percent(_record_base(r))[1] or 100
    old_percents = {level_of(r): percent_of(r) for r in old}
    lowered = {r for r, _, _ in new
               if percent_of(r) < old_percents.get(level_of(r), 0)}

    new.sort(key=lambda item: find_level_place(item[0]))
    done = [(record, verified) for record, _, verified in new]
    links = '\n'.join(link for _, link, _ in new if link)
    player = after.loc[after_index]
    new_player = 'n' in flags or (
        not lowered and compare_row(before.loc[before_index]) > UNRANKED_POINTS)

    real_world = world
    world = after  # функции постов берут соседей по топу из world
    if changed:
        _snapshot_db(db_path)
        real_world = after  # изменение остаётся в топе
    elif added_to_rc:
        _snapshot_db(db_path)
    try:
        _reply(message, format_response(after_index, player, RECORDS_NUM))
        if str(player['in_rc']).lower() == 'yes':
            rc_top = after[after['in_rc'] == 'Yes']
            _reply(message, full_rc_msg(
                rc_top=rc_top.reset_index(drop=True),
                player=player,
                index=_rc_position(after, after_index) - 1,
                record=None,
                past_place=_rc_position(before, before_index),
                yt_link=links,
                new_player=new_player or added_to_rc,  # в РК он впервые
                records=done,
                lowered=lowered,
                firsts=firsts,
                world_firsts=world_firsts,
                mobile_firsts=mobile_firsts,
            ))
        _reply(message, full_en_msg(
            player=player,
            index=after_index,
            record=None,
            past_place=before_index + 1,
            yt_link=links,
            new_player=new_player,
            records=done,
            lowered=lowered,
            world_firsts=world_firsts,
            mobile_firsts=mobile_firsts,
        ))
    finally:
        world = real_world


@bot.message_handler(commands=['addlink', 'setlink'])
@admin_only
@locked
@_admin_snapshot
def add_link_command(message):
    """Add a link to an existing record.

    Format: /addlink Player, Record, Link
    Example: /addlink Zoink, GRIEF, https://youtu.be/abc123
    """
    global world

    args = message.text.split()[1:]

    if not args:
        _reply(message, "Напишите команду в правильном формате!")
        return

    command = ' '.join(args)
    arr = command.split(',')

    if len(arr) != 3:
        _reply(message, "Напишите команду в правильном формате!")
        return

    args = [el.strip() for el in arr]

    player_name = _strip_zalgo(args[0])
    record = normalize_record(args[1])
    link = args[2]

    if not link:
        _reply(message, "Напишите команду в правильном формате!")
        return

    matches = world.loc[world['player'].str.lower() == player_name.lower()]
    if matches.empty:
        _reply(message, "Игрок не найден! 🚫")
        return

    index = matches.index[0]
    player = world.loc[index]

    record_col = None
    for i in range(1, RECORDS_NUM + 1):
        col = f'level{i}'
        val = player[col]
        if val is None or not pd.notna(val) or val == no_level:
            continue
        if _record_base(str(val).strip()) == _record_base(record):
            record_col = col
            break

    if record_col is None:
        _reply(message, f"Рекорд не найден у игрока! 🚫")
        return

    current = str(player[record_col]).strip()
    if '|' in current:
        _reply(message, f"У этого рекорда уже есть ссылка! 🚫")
        return

    player[record_col] = f"{record}|{link}"
    player = sort_records(player)

    world.loc[index] = player
    world = sort_list(world)
    _set_top_df(world)

    _reply(message, f"Ссылка добавлена к рекорду {record}! ✅")


@bot.message_handler(commands=['deletelink', 'removelink'])
@admin_only
@locked
@_admin_snapshot
def delete_link_command(message):
    """Remove a link from an existing record.

    Format: /deletelink Player, Record
    Example: /deletelink Zoink, GRIEF
    """
    global world

    args = message.text.split()[1:]

    if not args:
        _reply(message, "Напишите команду в правильном формате!")
        return

    command = ' '.join(args)
    arr = command.split(',')

    if len(arr) != 2:
        _reply(message, "Напишите команду в правильном формате!")
        return

    args = [el.strip() for el in arr]

    player_name = _strip_zalgo(args[0])
    record = normalize_record(args[1])

    matches = world.loc[world['player'].str.lower() == player_name.lower()]
    if matches.empty:
        _reply(message, "Игрок не найден! 🚫")
        return

    index = matches.index[0]
    player = world.loc[index]

    record_col = None
    for i in range(1, RECORDS_NUM + 1):
        col = f'level{i}'
        val = player[col]
        if val is None or not pd.notna(val) or val == no_level:
            continue
        current = str(val).strip()
        if '|' not in current:
            continue
        if _record_base(current) == _record_base(record):
            record_col = col
            break

    if record_col is None:
        _reply(message, f"Ссылка не найдена у этого рекорда! 🚫")
        return

    player[record_col] = _record_base(str(player[record_col]).strip())
    player = sort_records(player)

    world.loc[index] = player
    world = sort_list(world)
    _set_top_df(world)
    _snapshot_db(db_path)

    _reply(message, f"Ссылка удалена с рекорда {record}! ✅")


def _looks_like_level_id(value):
    """True if value looks like a level id (int, or numeric string)."""
    if isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return True
    if isinstance(value, str):
        return value.strip().lstrip('-').isdigit()
    return False


@bot.message_handler(commands=['autofulladd', 'autoadd'])
@admin_only
@locked
@_admin_snapshot
def autofulladd_command(message):
    """Add records from gl-ext missing-achievements JSON(s), one by one,
    matching players by id and attaching video links to records.

    MISSING_ACHIEVEMENTS_JSON_URL may be a single URL string or a list of URLs;
    records from every source are merged and added.

    JSON format per user:
        {"users": {"<player_id>": ["Nickname", ["Level", percent, "link"]], ...}}

    Player id is matched against the world 'id' column. Each record is stored
    as "record|link" when a link is present."""
    global world

    raw_urls = SETS[_current_set_name].cfg.get('MISSING_ACHIEVEMENTS_JSON_URL')
    if isinstance(raw_urls, str):
        json_urls = [raw_urls] if raw_urls else []
    elif raw_urls:
        json_urls = list(raw_urls)
    else:
        json_urls = []

    if not json_urls:
        _reply(message, "MISSING_ACHIEVEMENTS_JSON_URL не задан для этого сета")
        return

    users = {}
    load_errors = []
    for json_url in json_urls:
        try:
            with urllib.request.urlopen(json_url, timeout=15) as resp:
                data = json.load(resp)
        except Exception as e:
            load_errors.append(f"{json_url}: {e}")
            continue
        for key, val in (data.get('users') or {}).items():
            if not isinstance(val, list) or len(val) < 2:
                continue
            users[str(key)] = val

    if not users:
        if load_errors:
            _reply(message, "Не удалось загрузить:\n" + "\n".join(load_errors))
        else:
            _reply(message, "В JSON нет записей для добавления")
        return

    added_any = False
    world_before = world.copy()  # топ до всех изменений
    new_records = {}             # id игрока -> список новых рекордов
    outbox = []                  # подробные сообщения, отправим после сводки

    for key, entries in users.items():
        try:
            player_id = int(key)
        except (TypeError, ValueError):
            continue

        matches = world.loc[world['id'] == player_id]
        if matches.empty:
            continue

        nickname = str(entries[0]).strip()

        for entry in entries[1:]:
            if not isinstance(entry, list) or len(entry) < 3:
                continue
            level_name = str(entry[0]).strip()
            if not level_name:
                continue
            try:
                percent = float(entry[1])
            except (TypeError, ValueError):
                percent = None
            link = str(entry[2]).strip() if entry[2] else ''

            if percent is not None and percent < 100:
                if float(percent).is_integer():
                    record = f"{level_name} {int(percent)}%"
                else:
                    record = f"{level_name} {percent}%"
            else:
                record = level_name

            record_to_store = f"{record}|{link}" if link else record

            # Re-fetch the player's current position before adding this record,
            # since the world is re-sorted after each added record.
            cur_matches = world.loc[world['id'] == player_id]
            if cur_matches.empty:
                continue
            index = int(cur_matches.index[0])
            player = world.loc[index]
            past_place = index + 1

            is_rc = str(player.get('in_rc', '')).lower() == 'yes'
            rc_past_place = None
            if is_rc:
                rc_subset = world[world.get('in_rc', '') == 'Yes']
                rc_past_place = int(rc_subset.index.get_loc(index)) + 1

            new_player = compare_row(player) > UNRANKED_POINTS

            player, status = _prepare_player_for_record(player, record, RECORDS_NUM)

            if status == 'duplicate':
                continue

            changed_player = sort_records(player, new_record=record_to_store)
            new_world = world.copy()
            new_world.loc[index] = changed_player
            new_world = sort_list(new_world)
            new_index = int(new_world.loc[new_world['player'].str.lower() == changed_player['player'].lower()].index[0])

            world = new_world
            added_any = True
            new_records.setdefault(player_id, []).append(record)

            yt_link = link if link else ''

            s = format_response(new_index, changed_player, RECORDS_NUM)
            outbox.append(s)

            if is_rc:
                rc_top = world[world.get('in_rc', '') == 'Yes'].reset_index(drop=True).copy()
                rc_index = int(rc_top.loc[rc_top['player'].str.lower() == changed_player['player'].lower()].index[0])
                s = full_rc_msg(
                    rc_top=rc_top,
                    player=changed_player,
                    index=rc_index,
                    record=record,
                    past_place=rc_past_place,
                    yt_link=yt_link,
                    new_player=new_player,
                )
                outbox.append(s)

            s = full_en_msg(
                player=changed_player,
                index=new_index,
                record=record,
                past_place=past_place,
                yt_link=yt_link,
                new_player=new_player,
            )
            outbox.append(s)

    if added_any:
        _snapshot_db(db_path)

    # Сводка: сравниваем топ до и после
    summary = []
    for player_id, records in new_records.items():
        old = world_before.loc[world_before['id'] == player_id]
        new = world.loc[world['id'] == player_id]
        old_points = compare_row(_normalize_player_records(old.iloc[0], RECORDS_NUM))
        new_points = compare_row(new.iloc[0])
        old_place = int(old.index[0]) + 1
        new_place = int(new.index[0]) + 1
        summary.append(
            f"{new.iloc[0]['player']}: {', '.join(records)} | "
            f"#{old_place} → #{new_place} | "
            f"{old_points:.2f} → {new_points:.2f}"
        )

    if summary:
        _reply(message, "\n".join(summary))
        for text in outbox:
            _reply(message, text)
    else:
        _reply(message, "Новых рекордов нет")

    if load_errors:
        _reply(message, "Не удалось загрузить:\n" + "\n".join(load_errors))



@bot.message_handler(commands=['addnewplayers', 'autoaddplayers'])
@admin_only
@locked
@_admin_snapshot
def autoaddplayers_command(message):
    """Add new players from the missing-players JSON(s) into the world table.

    MISSING_PLAYERS_JSON_URL may be a single URL string or a list of URLs;
    players from every source are merged (first occurrence of a key wins).

    JSON format per user:
        {"users": {"<id>": ["Nickname", "CC", ["Level", percent, "link"], ...]}, ...}

    Player ids are generated sequentially (max_id + 1); the JSON key is ignored.
    Each record is stored as "record|link" when a link is present.

    Options: nomsg - do not send a reply to telegram.
    """
    global world

    raw_args = message.text.split()[1:]
    nomsg = 'nomsg' in [a.lower() for a in raw_args]

    raw_urls = SETS[_current_set_name].cfg.get('MISSING_PLAYERS_JSON_URL')
    if isinstance(raw_urls, str):
        json_urls = [raw_urls] if raw_urls else []
    elif raw_urls:
        json_urls = list(raw_urls)
    else:
        json_urls = []

    if not json_urls:
        if not nomsg:
            _reply(message, "MISSING_PLAYERS_JSON_URL не задан для этого сета")
        return

    users = {}
    load_errors = []
    for json_url in json_urls:
        try:
            with urllib.request.urlopen(json_url, timeout=15) as resp:
                data = json.load(resp)
        except Exception as e:
            load_errors.append(f"{json_url}: {e}")
            continue
        for key, val in (data.get('users') or {}).items():
            users.setdefault(key, val)

    if not users:
        if not nomsg:
            if load_errors:
                _reply(message, "Не удалось загрузить:\n" + "\n".join(load_errors))
            else:
                _reply(message, "В JSON нет записей для добавления")
        return

    added, skipped = [], []
    first_records = []  # (id, первый уровень из JSON, ссылка) для постов

    for uid, entries in users.items():
        if not isinstance(entries, list) or len(entries) < 2:
            skipped.append(f"{uid}: неверный формат")
            continue

        nick = str(entries[0]).strip()

        if not nick:
            skipped.append(f"{uid}: нет ника")
            continue

        # resolve country code to english name
        country_code = str(entries[1]).strip() if len(entries) > 1 else ''
        country = 'Unknown'
        if country_code and country_code.lower() not in ('null', 'none', 'nan', 'nonexistent'):
            try:
                info = get_country_info(country_code)
                if info.get('english_name') not in ('Unknown', None, ''):
                    country = info['english_name']
            except Exception:
                pass

        # skip if player already exists by name
        if not world[world['player'].str.lower() == nick.lower()].empty:
            skipped.append(f"{nick}: уже в топе")
            continue

        # generate id normally (max_id + 1), do not use JSON key as id
        pid = int(world['id'].max()) + 1 if world['id'].notna().any() else 1

        # build record strings from [level_name, percent, yt_link] entries (start at index 2)
        record_strings = []
        first = None  # первый уровень из JSON, который есть в листе
        for entry in entries[2:]:
            if not isinstance(entry, list) or len(entry) < 3:
                continue
            level_name = str(entry[0]).strip()
            if not level_name:
                continue
            try:
                percent = float(entry[1])
            except (TypeError, ValueError):
                percent = None
            link = str(entry[2]).strip() if entry[2] else ''

            if percent is not None and percent < 100:
                if float(percent).is_integer():
                    record = f"{level_name} {int(percent)}%"
                else:
                    record = f"{level_name} {percent}%"
            else:
                record = level_name

            record_to_store = f"{record}|{link}" if link else record
            record_strings.append(record_to_store)
            if first is None and find_level_place(_record_base(record)) < levels_num:
                first = (record, link)

        # build new player row
        player = [nick]
        for _ in range(RECORDS_NUM):
            player.append(no_level)
        player.append(country)
        player.append(len(world) + 1)  # best_place
        player.append('')              # in_rc
        player.append(pid)             # id

        world.loc[len(world)] = player

        # fill records into level slots
        for i, rec_str in enumerate(record_strings):
            if i >= RECORDS_NUM:
                break
            world.loc[len(world) - 1, f'level{i + 1}'] = rec_str

        added.append((pid, first[0] if first else '—', min(len(record_strings), RECORDS_NUM)))
        log(f"added {nick} ({country}) id={pid}")
        if first:
            first_records.append((pid, *first))

    world = sort_list(world)

    if not nomsg:
        lines = []
        if added:
            # Сводка по каждому игроку: места и очки уже окончательные
            for pid, level, count in added:
                index = int(world.loc[world['id'] == pid].index[0])
                player = world.loc[index]
                flag = get_country_info(player['country'])['flag']
                lines.append(
                    f"{flag}{player['player']}: {level} | #{index + 1} | "
                    f"{compare_row(player):.2f} | {player['country']} | "
                    f"рекордов: {count} | id {pid}"
                )
        if skipped:
            lines.append(f"Пропущено: {len(skipped)}")
            lines.extend(skipped)
        if not lines:
            lines.append("Ничего не добавлено")
        _reply(message, '\n'.join(lines))

        # По одному посту на нового игрока (места уже окончательные)
        for pid, record, link in first_records:
            index = int(world.loc[world['id'] == pid].index[0])
            _reply(message, full_en_msg(
                player=world.loc[index],
                index=index,
                record=record,
                yt_link=link,
                new_player=True,
            ))

    log(f'added={len(added)} skipped={len(skipped)}')


@bot.message_handler(commands=['autodeleteplayers'])
@admin_only
@locked
@_admin_snapshot
def autodeleteplayers_command(message):
    """Delete players whose score (geometric mean of best places) is above
    POINTS_LIMIT from config. Higher score = weaker player.

    Options: nomsg - do not send a reply to telegram.
    """
    global world

    raw_args = message.text.split()[1:]
    nomsg = 'nomsg' in [a.lower() for a in raw_args]

    limit = SETS[_current_set_name].cfg.get('POINTS_LIMIT')
    try:
        limit = float(limit)
    except (TypeError, ValueError):
        limit = None

    if limit is None:
        if not nomsg:
            _reply(message, "POINTS_LIMIT не задан для этого сета")
        return

    top = world
    if len(top) == 0:
        if not nomsg:
            _reply(message, "Топ пуст, нечего удалять")
        log('autodeleteplayers: top empty')
        return

    pts = score_frame(top)
    # score_frame returns lower = better (places are ranks). Delete those above
    # the limit: weak players whose geometric-mean rank is worse than POINTS_LIMIT.
    mask = pts > limit
    deleted_idx = top.index[mask]

    if len(deleted_idx) == 0:
        if not nomsg:
            _reply(message, f"Нет игроков с очками выше {limit}")
        log(f'autodeleteplayers: nothing to delete (limit={limit})')
        return

    deleted = []
    for idx in deleted_idx:
        row = top.loc[idx]
        deleted.append(f"{row['player']} ({float(pts[top.index.get_loc(idx)]):.2f})")

    top = top.drop(deleted_idx).reset_index(drop=True)
    top = sort_list(top)
    _set_top_df(top)

    if not nomsg:
        lines = [f"Удалено: {len(deleted)} (лимит очков {limit})"]
        lines.extend(deleted)
        _reply(message, '\n'.join(lines))

    log(f'autodeleteplayers: deleted={len(deleted)} limit={limit}')


@bot.message_handler(commands=['adminadd', 'addadmin'])
@locked
@_admin_snapshot
def admin_add_command(message):
    """Add a user ID to the admins list. Owner only."""
    if OWNER_ID is None or message.from_user.id != OWNER_ID:
        _reply(message, "Команда только для владельца")
        return

    args = message.text.split()[1:]
    if not args:
        _reply(message, "Использование: /adminadd <user_id>")
        return

    try:
        uid = int(args[0])
    except ValueError:
        _reply(message, "Некорректный user_id")
        return

    if uid in ADMINS:
        _reply(message, f"Пользователь {uid} уже в админах")
        return

    ADMINS.append(uid)
    _save_admins()
    _reply(message, f"Пользователь {uid} добавлен в админы")


@bot.message_handler(commands=['admindelete', 'removeadmin', 'deladmin'])
@locked
@_admin_snapshot
def admin_delete_command(message):
    """Remove a user ID from the admins list. Owner only."""
    if OWNER_ID is None or message.from_user.id != OWNER_ID:
        _reply(message, "Команда только для владельца")
        return

    args = message.text.split()[1:]
    if not args:
        _reply(message, "Использование: /admindelete <user_id>")
        return

    try:
        uid = int(args[0])
    except ValueError:
        _reply(message, "Некорректный user_id")
        return

    if uid == OWNER_ID:
        _reply(message, "Нельзя удалить владельца из админов")
        return

    if uid not in ADMINS:
        _reply(message, f"Пользователь {uid} не в админах")
        return

    ADMINS.remove(uid)
    _save_admins()
    _reply(message, f"Пользователь {uid} удалён из админов")


@bot.message_handler(commands=['autoaddlinks', 'addvideos', 'autoaddvideos'])
@admin_only
@locked
@_admin_snapshot
def addvideos_command(message):
    """Add video links to records.

    JSON format per user:
        ["Nick", ["Level", percent, "link"], ...]

    Matches records by player id (JSON key) and (level, percent), and appends
    "|link" to record cells that don't already have a link. If a record already
    has a link, the new link replaces the old one. A full clear (no % in the
    record) matches a JSON entry with percent 100.

    Options: nomsg - do not send a reply to telegram.
    """
    global world

    raw_args = message.text.split()[1:]
    nomsg = 'nomsg' in [a.lower() for a in raw_args]

    json_url = SETS[_current_set_name].cfg.get('VIDEOS_JSON_URL')
    if not json_url:
        if not nomsg:
            _reply(message, "VIDEOS_JSON_URL не задан для этого сета")
        return

    try:
        with urllib.request.urlopen(json_url, timeout=30) as resp:
            data = json.load(resp)
    except Exception as e:
        if not nomsg:
            _reply(message, f"Не удалось загрузить JSON: {e}")
        return

    users = data.get('users') or {}
    if not users:
        if not nomsg:
            _reply(message, "В JSON нет записей")
        return

    # Build mapping: (player_id, level_lower) -> (link, json_percent)
    # JSON keys are numeric ids that match the 'id' column in world.
    link_map = {}
    for key, entry in users.items():
        if not isinstance(entry, list) or len(entry) < 2:
            continue
        try:
            player_id = int(key)
        except (TypeError, ValueError):
            continue
        for rec in entry[1:]:
            if not isinstance(rec, list) or len(rec) < 3:
                continue
            level_name = str(rec[0]).strip()
            json_percent = rec[1]
            link = str(rec[2]).strip() if rec[2] else ''
            if not level_name or not link:
                continue
            canonical = _find_canonical_level_name(level_name)
            if canonical is None:
                canonical = level_name
            level_lower = canonical.lower()
            link_map[(player_id, level_lower)] = (link, json_percent)

    if not link_map:
        if not nomsg:
            _reply(message, "В JSON нет записей со ссылками")
        return

    top = world
    if len(top) == 0:
        if not nomsg:
            _reply(message, "Топ пуст, нечего обновлять")
        return

    updated = 0
    changed = False

    for idx in top.index:
        row = top.loc[idx]
        try:
            player_id = int(row['id'])
        except (TypeError, ValueError):
            continue

        for i in range(1, RECORDS_NUM + 1):
            col = f'level{i}'
            val = row[col]
            if val is None or not pd.notna(val) or val == no_level:
                continue
            val = str(val).strip()
            if not val:
                continue

            base_record = _record_base(val)
            level_part, record_percent = _split_level_and_percent(base_record)
            if not level_part:
                continue

            canonical = _find_canonical_level_name(level_part)
            if canonical is None:
                canonical = level_part
            canonical_lower = canonical.lower()

            key = (player_id, canonical_lower)
            if key not in link_map:
                continue

            link, json_percent = link_map[key]
            try:
                json_percent = float(json_percent)
            except (TypeError, ValueError):
                continue

            # Match percent: full clear (no %) needs json 100; progress needs exact match
            if record_percent is None:
                if json_percent != 100:
                    continue
            else:
                if json_percent != record_percent:
                    continue

            top.at[idx, col] = f"{base_record}|{link}"
            updated += 1
            changed = True

    if not changed:
        if not nomsg:
            _reply(message, "Не найдено записей для добавления ссылок")
        log('autoaddlinks: nothing updated')
        return

    world = top
    _snapshot_db(db_path)

    if not nomsg:
        _reply(message, f"Обновлено записей: {updated}")

    log(f'autoaddlinks: updated={updated}')


@bot.message_handler(commands=['delete', 'deletemany', 'del'])
@admin_only
@locked
@_admin_snapshot
def delete_many_command(message):
    """Delete records from a player, mirroring /add.

    Format: /delete Player, Record1, Record2 — records are matched by their
    normalized string (case-insensitive level name, canonical spelling), and
    a "Level 87%" record also replaces the bare "Level" record of the same
    level, exactly as /add would.
    """
    global world

    args = message.text.split()[1:]

    if not args:
        _reply(message, "Напишите команду в правильном формате!\n"
                          "Пример: /delete Player, Tidal Wave, Silent Aeternus")
        return

    command = ' '.join(args)
    arr = command.split(',')
    args = [el.strip() for el in arr]

    player_name = _strip_zalgo(args[0])
    record_list = [normalize_record(record) for record in args[1:] if record.strip()]

    if not record_list:
        _reply(message, "Напишите команду в правильном формате!\n"
                          "Пример: /delete Player, Tidal Wave, Silent Aeternus")
        return

    any_deleted = False

    for record in record_list:
        try:
            world_index = world.loc[world['player'].str.lower() == player_name.lower()].index[0]
            player = world.loc[world_index]

            deleted = _remove_record(player, record, RECORDS_NUM)
            if deleted is None:
                _reply(message, f"Рекорд {record} не найден у игрока! 🚫")
                raise IndexError()

            player = deleted
            world.loc[world_index] = player
            world = sort_list(world)

            new_index = world.loc[world['player'].str.lower() == player['player'].lower()].index[0]
            s = format_response(new_index, player, RECORDS_NUM)
            _reply(message, s)
            any_deleted = True

        except IndexError:
            pass

    if any_deleted:
        _reply(message, "Изменения сохранены")
    else:
        _reply(message, "Ничего не удалено")


def _remove_record(player, record, num):
    """Return a copy of `player` with `record` cleared, or None if the player
    had no such record. Mirrors the matching rules of
    _prepare_player_for_record so /delete undoes /add exactly: a bare "Level"
    and a "Level 87%" are the same level, and the player holds at most one
    (add rejects the second), so clearing either clears that level's slot.
    """
    player = _normalize_player_records(player, num)
    records = [_record_base(player[f"level{i + 1}"]) for i in range(num)]
    new_base = _record_level_part(record)

    # Exact string match first.
    for i in range(num):
        if records[i] == record:
            player[f"level{i + 1}"] = no_level
            return sort_records(player)

    # Same-level variants.
    for i in range(num):
        existing = records[i]
        if existing == no_level:
            continue
        if existing.endswith('%'):
            if new_base == _record_level_part(existing):
                player[f"level{i + 1}"] = no_level
                return sort_records(player)
        elif record.endswith('%') and new_base == existing:
            player[f"level{i + 1}"] = no_level
            return sort_records(player)

    return None


@bot.message_handler(commands=['try'])
@locked
def try_command(message):
    global world

    args = message.text.split()[1:]
    errmsg = "Неверный формат команды"

    if not args:
        _reply(message, errmsg)
        return

    command = ' '.join(args)
    arr = command.split(',')
    args = [el.strip() for el in arr]

    player_name = _strip_zalgo(args[0])
    record_all = [normalize_record(record) for record in args[1:] if record.strip()]
    err = _check_try_input(player_name, record_all)
    if err:
        _reply(message, err)
        return

    rc_copy = world[world.get('in_rc', '') == 'Yes'].reset_index(drop=True).copy()
    world_copy = world.copy()

    rcs = ""
    ws = ""
    changed_rc = None
    changed_world = None

    for record in record_all:
        place = find_level_place(record)

        if place == levels_num:
            continue

        try:
            rc_index = rc_copy.loc[rc_copy['player'].str.lower() == player_name.lower()].index[0]
            player = rc_copy.loc[rc_index]

            player, status = _prepare_player_for_record(player, record, RECORDS_NUM)
            if status == 'duplicate':
                raise IndexError()

            changed_rc = sort_records(player, new_record=record)
            rc_copy.loc[rc_index] = changed_rc

        except IndexError:
            pass

        try:
            world_index = world_copy.loc[world_copy['player'].str.lower() == player_name.lower()].index[0]
            player = world_copy.loc[world_index]

            player, status = _prepare_player_for_record(player, record, RECORDS_NUM)
            if status == 'duplicate':
                raise IndexError()

            changed_world = sort_records(player, new_record=record)
            world_copy.loc[world_index] = changed_world

        except IndexError:
            pass

    # Only the rank after the last counted record is reported, so the top is
    # sorted once here instead of once per record (sort_list rescans every row).
    if changed_rc is not None:
        rc_copy = sort_list(rc_copy)
        new_index = rc_copy.loc[rc_copy['player'].str.lower() == changed_rc['player'].lower()].index[0]
        rcs = format_response(new_index, changed_rc, RECORDS_NUM)

    if changed_world is not None:
        world_copy = sort_list(world_copy)
        new_index = world_copy.loc[world_copy['player'].str.lower() == changed_world['player'].lower()].index[0]
        ws = format_response(new_index, changed_world, RECORDS_NUM)

    if ws != "":
        _reply(message, f"{ws}")
    if rcs != "":
        _reply(message, f"{rcs}(в топе РК)")
    if rcs == "" and ws == "":
        _reply(message, "Игрок не найден / ни один рекорд не засчитан")


@bot.message_handler(commands=['trynew'])
@locked
def try_new_command(message):
    global world

    args = message.text.split()[1:]
    errmsg = "Неверный формат команды"

    if not args:
        _reply(message, errmsg)
        return

    command = ' '.join(args)
    arr = command.split(',')
    args = [el.strip() for el in arr]

    player_name = 'Player'
    record_all = [normalize_record(record) for record in args if record.strip()]
    err = _check_try_input(player_name, record_all)
    if err:
        _reply(message, err)
        return

    s = ""
    ws = ""
    rc_copy = world[world.get('in_rc', '') == 'Yes'].reset_index(drop=True).copy()
    world_copy = world.copy()
    changed_rc = None
    changed_world = None

    player = [player_name]
    for i in range(RECORDS_NUM):
        player.append(no_level)
    player.append('Unknown')
    player.append(len(rc_copy) + 1)
    player.append('Yes')
    new_id = int(rc_copy['id'].max()) + 1 if rc_copy['id'].notna().any() else 1
    player.append(new_id)

    rc_copy.loc[len(rc_copy)] = player

    player = [player_name]
    for i in range(RECORDS_NUM):
        player.append(no_level)
    player.append('Unknown')
    player.append(len(world) + 1)
    player.append('')
    new_id = int(world_copy['id'].max()) + 1 if world_copy['id'].notna().any() else 1
    player.append(new_id)

    world_copy.loc[len(world_copy)] = player

    for record in record_all:
        place = find_level_place(record)

        if place == levels_num:
            continue

        try:
            rc_index = rc_copy.loc[rc_copy['player'].str.lower() == player_name.lower()].index[0]
            player = rc_copy.loc[rc_index]

            player, status = _prepare_player_for_record(player, record, RECORDS_NUM)
            if status == 'duplicate':
                raise IndexError()

            changed_rc = sort_records(player, new_record=record)
            rc_copy.loc[rc_index] = changed_rc

        except IndexError:
            pass

        try:
            world_index = world_copy.loc[world_copy['player'].str.lower() == player_name.lower()].index[0]
            player = world_copy.loc[world_index]

            player, status = _prepare_player_for_record(player, record, RECORDS_NUM)
            if status == 'duplicate':
                raise IndexError()

            changed_world = sort_records(player, new_record=record)
            world_copy.loc[world_index] = changed_world

        except IndexError:
            pass

    # Only the rank after the last counted record is reported, so the top is
    # sorted once here instead of once per record (sort_list rescans every row).
    points_limit = SETS[_current_set_name].cfg.get('POINTS_LIMIT')

    if changed_rc is not None:
        rc_copy = sort_list(rc_copy)
        new_index = rc_copy.loc[rc_copy['player'].str.lower() == changed_rc['player'].lower()].index[0]
        rc_points = main_formula(get_places(changed_rc, RECORDS_NUM))
        place_override = "Превышен лимит очков:" if (points_limit is not None and rc_points > points_limit) else None
        s = format_response(new_index, changed_rc, RECORDS_NUM, place_override=place_override)

    if changed_world is not None:
        world_copy = sort_list(world_copy)
        new_index = world_copy.loc[world_copy['player'].str.lower() == changed_world['player'].lower()].index[0]
        ws_points = main_formula(get_places(changed_world, RECORDS_NUM))
        place_override = "Превышен лимит очков:" if (points_limit is not None and ws_points > points_limit) else None
        ws = format_response(new_index, changed_world, RECORDS_NUM, place_override=place_override)

    if ws != "":
        _reply(message, f"{ws}")
    if s != "":
        _reply(message, f"{s}(в топе РК)")
    if s == "" and ws == "":
        _reply(message, "Игрок не найден / ни один рекорд не засчитан")

@bot.message_handler(commands=['fullsort'])
@admin_only
@locked
@_admin_snapshot
def full_sort_command(message):
    global world

    for index, row in world.iterrows():
        world.loc[index] = sort_records(row)
    world = sort_list(world)
    msg = "Топ отсортирован"
    _reply(message, f"{msg}")

@bot.message_handler(commands=['to_world', 'toworld'])
@admin_only
@locked
@_admin_snapshot
def to_world_command(message):
    global world
    args = message.text.split()[1:]
    if not args:
        _reply(message, "Укажите ник слеера")
        return

    try:
        index = int(args[0]) - 1
    except ValueError:
        try:
            index = world.loc[world['player'].str.lower() == ' '.join(args).lower()].index[0]
        except IndexError:
            _reply(message, "Слеер не найден! 🚫")
            return

    if index < 0 or index >= len(world):
        _reply(message, f"Слеер не найден! 🚫")
        return

    player = world.loc[index].copy()
    world.loc[index, 'in_rc'] = ''

    msg = f"Игрок {player['player']} теперь не относится к РК"
    _reply(message, f"{msg}✅")


@bot.message_handler(commands=['to_rc', 'torc'])
@admin_only
@locked
@_admin_snapshot
def to_rc_command(message):
    global world
    args = message.text.split()[1:]
    if not args:
        _reply(message, "Укажите ник слеера")
        return

    try:
        index = int(args[0]) - 1
    except ValueError:
        try:
            index = world.loc[world['player'].str.lower() == ' '.join(args).lower()].index[0]
        except IndexError:
            _reply(message, "Слеер не найден! 🚫")
            return

    if index < 0 or index >= len(world):
        _reply(message, f"Слеер не найден! 🚫")
        return

    player = world.loc[index].copy()
    world.loc[index, 'in_rc'] = 'Yes'

    msg = f"Игрок {player['player']} теперь относится к РК"
    _reply(message, f"{msg}✅")


# Команды для реквестов

request_states = {}

@bot.message_handler(commands=['req'])
def req_command(message):
    chat_id = message.chat.id

    request_states[chat_id] = 'waiting_for_request'
    bot.send_message(chat_id, "Пожалуйста, введите ваш реквест:")

@bot.message_handler(func=lambda message: request_states.get(message.chat.id) == 'waiting_for_request')
def handle_request_input(message):
    chat_id = message.chat.id
    user_id = message.from_user.id
    name = message.from_user.first_name
    if message.from_user.username is not None:
        name = "@" + message.from_user.username
    request_text = message.text
    with open(req_path, 'a', encoding='utf-8') as file:
        file.write(f"{name} ({user_id}): {request_text}\n")

    del request_states[chat_id]
    _reply(message, "Рекорд предложен")

@bot.message_handler(content_types=['photo', 'video', 'document', 'sticker', 'audio'],
                    func=lambda message: request_states.get(message.chat.id) == 'waiting_for_request')
def handle_invalid_input(message):
    chat_id = message.chat.id
    del request_states[chat_id]
    _reply(message, "Реквест должен быть текстовым сообщением. Если нужно прикрепить скрин прохождения, укажите ссылку на него.")

@bot.message_handler(commands=['req_reset', 'reqreset'])
@admin_only
def req_reset_command(message):
    _send_requests(message)

    with open(req_path, 'w', encoding='utf-8') as file:
        file.write('\n')
        _reply(message, "Предложка очищена")

@bot.message_handler(commands=['req_view', 'reqview'])
@admin_only
def req_view_command(message):
    _send_requests(message)

TG_MSG_LIMIT = 4096

def _send_requests(message):
    with open(req_path, 'r', encoding='utf-8') as file:
        s = file.read()
    text = f"Предложка:\n{s}"
    if len(text) <= TG_MSG_LIMIT:
        _reply(message, text)
        return
    _reply(message, "Предложка слишком длинная — отправляю файлом")
    with open(req_path, 'rb') as file:
        bot.send_document(message.chat.id, file)

@bot.message_handler(func=lambda message: True)
def echo(message):
    _reply(message, help_message)


@app.route('/webhook', methods=['POST'])
def webhook():
    # Per-request logging is intentionally omitted: Telegram delivers one POST
    # per update, so logging each one floods the log. Only failures and real
    # actions (via log()) are recorded.
    if request.headers.get('content-type') != 'application/json':
        logger.warning("Invalid content type")
        return 'Invalid content type', 410  # Удаляем из очереди

    try:
        json_data = request.get_json()
        if not json_data:
            logger.warning("Empty JSON data")
            return 'Empty data', 410  # Удаляем из очереди

        update = types.Update.de_json(json_data)

        # Обрабатываем обновление (лок и выбор топа чата — внутри process_new_updates)
        bot.process_new_updates([update])

        return 'ok', 200

    except Exception as e:
        logger.error(f"Ошибка в вебхуке: {str(e)}")

        # ВСЕГДА возвращаем 410 при ошибках, чтобы очистить очередь
        return 'Error', 410

application = app

import website
website.register(app)


def main():
    mode = os.environ.get('BOT_MODE', 'webhook').strip().lower()
    if mode == 'polling':
        # Local testing: poll Telegram instead of serving the webhook.
        # Use a SEPARATE test-bot token in bot_config.py: polling with the
        # production token steals updates from pythonanywhere
        # and fails with 409 while the production webhook is active.
        try:
            bot.remove_webhook()
        except Exception as e:
            logger.warning(f"remove_webhook failed ({e}); continuing to poll anyway")
        logger.info("Polling Telegram for updates... (Ctrl+C to stop)")
        bot.infinity_polling(skip_pending=True, timeout=30)
    elif mode == 'webhook':
        port = int(os.environ.get('PORT', '5000'))
        logger.info(f"Serving webhook app on 127.0.0.1:{port} ...")
        app.run(host='127.0.0.1', port=port)
    else:
        raise SystemExit(f"Unknown BOT_MODE={mode!r}; use 'polling' or 'webhook'")


if __name__ == '__main__':
    main()