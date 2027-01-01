# UI translations for CoreBoard website.
# Keys are technical identifiers. 'en' dict maps them to English text.
# 'ru' dict maps them to Russian text.
# t(key, 'en') returns the English value; t(key, 'ru') returns the Russian value;
# missing translations fall back to the key itself.

TRANSLATIONS = {
    'en': {
        # Navigation (base.html)
        'nav_make_request': 'Make your request',
        'nav_rules': 'Rules',
        'nav_admin': 'Admin panel',
        'admin_login_prompt': 'Log in via Telegram to open the admin panel.',
        'admin_back_home': 'To the main page',
        'admin_execute_command': 'Execute command',
        'admin_refresh_log': 'Refresh log',
        'admin_button_execute': 'Execute',
        'admin_commands_archive': 'Commands archive',
        'nav_board': 'Board',
        'nav_country': 'Boards by country',
        'nav_levels': 'Levels',
        'nav_try': 'Calculate new records',
        'nav_trynew': 'Calculate new player',
        'search_placeholder': 'Search',
        'search_button': 'Find',
        'footer_bot': 'Original Telegram bot',
        'footer_affiliation': 'CoreBoard is in no way affiliated with RobTopGamesAB \u00ae',

        # top.html
        'top_back_to_world': 'Back to world',
        'top_show_rc': 'Show RC only board',
        'top_title_full': 'Full board',
        'top_title_rc': 'RC only board',
        'table_rank': '#',
        'table_player': 'Player',
        'table_country': 'Country',
        'table_points': 'Points',
        'table_records': 'Records',

        # country.html
        'country_select': 'Select a country to see its board',
        'country_placeholder': 'Choose a country',
        'country_show': 'Show',
        'country_not_found': 'No such page, board or player.',
        'country_players_not_found': 'Players not found.',

        # levels.html
        'levels_title': 'Level list',
        'levels_name': 'Level name',
        'levels_list_percent': 'List percent',
        'levels_ending_percent': 'Ending percent',
        'levels_special': 'Equated levels',
        'levels_special_level': 'Equated level',

        # player.html
        'player_profile': "{name}'s profile",
        'player_country': 'Country',
        'player_place': "Player's place",
        'player_place_rc': "Player's place in RC board",
        'player_place_country': "Player's place in their country",
        'player_best_place': "Player's best ever place",

        # search.html
        'search_title': 'Search',
        'search_desc': 'Search among players and levels on {label}',
        'search_players': 'Players',
        'search_levels': 'Levels',
        'search_showing': 'Showing first {count}.',
        'search_no_players': 'No players found.',
        'search_no_levels': 'No levels found.',

        # try.html / trynew.html
        'try_desc_records': 'Calculate new records for the player to see their new place with these records.',
        'try_desc_player': 'Calculate new player on the list to see their place with these records.',
        'try_player_placeholder': 'Player1',
        'try_records_placeholder': 'Level1, Level2 87%',
        'try_calculate': 'Calculate',
        'try_notfound': 'Player not found / no record counted',

        # req.html
        'req_prompt': 'Please type your request:',
        'req_desc': 'Enter name, record, and video link',
        'req_done': 'Request is made',
        'req_name_label': 'Name',
        'req_request_label': 'Request',
        'req_send': 'Send',

        # 404.html
        'err404_desc': 'No such page, board or player.',
        'err404_link': 'To the main page',

        # 400.html
        'err400_link': 'To the main page',

        # 429.html
        'err429_link': 'To the main page',

        # sets.html
        'sets_desc_board': 'Board with points and records for every player.',
        'sets_desc_country': 'Per-country boards.',
        'sets_desc_levels': 'Every level that is counted in the board',
        'sets_desc_try': "Check a player's future place with hypothetical new records.",
        'sets_desc_trynew': "Check where a new player would land.",
        'sets_desc_search': 'Search among players and levels in the selected board.',
        'sets_req': 'Propose a record for any board or improvement for the website or rules.',
        'sets_rules': 'How points are calculated, and which records count on each board.',
        'sets_pick': 'Pick a board below to start.',

        # Error messages from views
        'err_wrong_numbers': 'Wrong numbers for command',
        'err_wrong_form': 'Wrong form',

        # rules.html - three sections
        'rules_scoring_header': 'Scoring system for levels',
        'rules_scoring_body': """Points are ascending: better player has less points.

Overall points formula: generalized mean (power -1/3) of all 6 records.

Points for progress counts as follows:
f = h * a * (T/c) ^ (ln(b/a) / ln(T/t))
h - level placement
c - percentage of the progress
^ - exponentiation
ln - logarithmic function
a = 2
b = 3 + 8 / \u221ah
t - list percent of the level
T - ending percent of the level

Progress runs are counted only from 0%, no startpos runs.

The placement from progress run can be fractional. The final points in the overall formula are rounded to hundredths.

The level placement cannot exceed the levels limit. For classic and mobile boards it's 300, for platformer board it's 100. Missing levels are counted as the last place level.

Levels outside of the list are treated as equivalent list levels (see Levels page for every board). Classic board counts levels according to Global Demonlist, mobile board - according to World Mobile List, platformer board - according to The Platformer List.""",
        'rules_counting_header': 'Record counting rules',
        'rules_counting_body': """For a record to be counted on Classic or Mobile board, it must be entered into at least one of the following lists: Global Demonlist, Pointercrate, World Mobile List, or be under review in Global Demonlist.

For a record to be counted on the mobile board, it must be set on a mobile device, without connecting keyboards or other external devices.

Recent records (up to 1 month old) and progress from list % may be added immediately, before they appear in the lists, under the following conditions: the player has already had records of sufficiently close difficulty entered into the lists, has not stopped submitting their records to the lists, and has not been deemed suspicious by the admin team.

If a player gets banned on Global Demonlist not for hacking, their records may still be entered into the board.

If a player gets banned on Global Demonlist without their records being preserved due to a reliably established hack of one of their submitted records, then for the duration of the ban they are removed from the board, even if they are not banned on other lists.

Records on levels not included in the lists may also be added when it becomes possible to determine their approximate difficulty. For this, the level must be worthy of evaluation (according to Global Demonlist criteria). The exception is levels of historical value (Endless Travel, Old Abyss of Darkness, True Innards).

Progress on a not-yet-verified level is removed from the player if their version of the level becomes outdated.

Levels that do not meet Global Demonlist criteria for 2p levels are not counted in the ranking.

2.1 records on the levels that became significantly harder in 2.2 (Silent clubstep, SARY NEVER CLEAR (Optic Sunflow)) are counted separately.

For a record to be counted on Platformer board, it must be submitted to at least one of the following lists: The Platformer List, Platformer Rank, Platformer Demonlist (Pemonlist).

Records on levels that are not on The Platformer List but are on Platformer Rank are counted as in Platformer Rank.""",
        'rules_limits_header': 'Boards limits for players',
        'rules_limits_body': 'Classic board: 250 points\nMobile board: 250 points\nPlatformer board: 75 points',
    },
    'ru': {
        # Navigation (base.html)
        'nav_make_request': 'Сделать реквест',
        'nav_rules': 'Правила',
        'nav_admin': 'Панель админа',
        'admin_login_prompt': 'Войдите через Telegram, чтобы открыть панель админа.',
        'admin_back_home': 'На главную',
        'admin_execute_command': 'Написать команду',
        'admin_refresh_log': 'Обновить лог',
        'admin_button_execute': 'Отправить',
        'admin_commands_archive': 'Архив команд',
        'nav_board': 'Топ',
        'nav_country': 'Топы по странам',
        'nav_levels': 'Уровни',
        'nav_try': 'Рассчитать новые рекорды',
        'nav_trynew': 'Рассчитать нового игрока',
        'search_placeholder': 'Поиск',
        'search_button': 'Найти',
        'footer_bot': 'Оригинальный Telegram-бот',
        'footer_affiliation': 'CoreBoard не имеет отношения к RobTopGamesAB \u00ae',

        # top.html
        'top_back_to_world': 'Назад в топ',
        'top_show_rc': 'Показать только РК',
        'top_title_full': 'Топ мира',
        'top_title_rc': 'Только РК',
        'table_rank': '#',
        'table_player': 'Игрок',
        'table_country': 'Страна',
        'table_points': 'Очки',
        'table_records': 'Рекорды',

        # country.html
        'country_select': 'Выберите страну',
        'country_placeholder': 'Выберите страну',
        'country_show': 'Показать',
        'country_not_found': 'Страна не найдена',
        'country_players_not_found': 'Игроков не найдено',

        # levels.html
        'levels_title': 'Список уровней',
        'levels_name': 'Название уровня',
        'levels_list_percent': 'Лист процент',
        'levels_ending_percent': 'Эндинг процент',
        'levels_special': 'Приравненные уровни',
        'levels_special_level': 'Приравненный уровень',

        # player.html
        'player_profile': 'Профиль игрока {name}',
        'player_country': 'Страна',
        'player_place': 'Место игрока в топе мира',
        'player_place_rc': 'Место игрока в топе РК',
        'player_place_country': 'Место игрока в его стране',
        'player_best_place': 'Лучшее место игрока за все время',

        # search.html
        'search_title': 'Поиск',
        'search_desc': 'Поиск среди игроков и уровней: {label}',
        'search_players': 'Игроки',
        'search_levels': 'Уровни',
        'search_showing': 'Показаны первые {count}',
        'search_no_players': 'Игроки не найдены',
        'search_no_levels': 'Уровни не найдены',

        # try.html / trynew.html
        'try_desc_records': 'Посмотреть место игрока с новыми рекордами',
        'try_desc_player': 'Посмотреть место нового игрока с его рекордами',
        'try_player_placeholder': 'Player1',
        'try_records_placeholder': 'Level1, Level2 87%',
        'try_calculate': 'Посчитать',
        'try_notfound': 'Игрок не найден / ни один рекорд не засчитан',

        # req.html
        'req_prompt': 'Пожалуйста, введите реквест:',
        'req_desc': 'Введите ник, рекорд и ссылку на видео',
        'req_done': 'Реквест отправлен',
        'req_name_label': 'Имя',
        'req_request_label': 'Реквест',
        'req_send': 'Отправить',

        # 404.html
        'err404_desc': 'Такая страница, топ или игрок не найдены.',
        'err404_link': 'На главную',

        # 400.html
        'err400_link': 'На главную',

        # 429.html
        'err429_link': 'На главную',

        # sets.html
        'sets_desc_board': 'Топ с очками и рекордами для каждого игрока',
        'sets_desc_country': 'Топы игроков для отдельных стран',
        'sets_desc_levels': 'Уровни, учитывающиеся в топе',
        'sets_desc_try': 'Посмотреть будущее место игрока с новыми рекордами',
        'sets_desc_trynew': 'Посмотреть будущее место нового игрока с его рекордами',
        'sets_desc_search': 'Поиск среди игроков и уровней в данном топе',
        'sets_req': 'Реквесты на рекорды, улучшение сайта или правил',
        'sets_rules': 'Правила учета рекордов и подсчета очков',
        'sets_pick': 'Выберите нужный топ ниже',

        # Error messages from views
        'err_wrong_numbers': 'Неверные номера для команды',
        'err_wrong_form': 'Неверная форма',

        # rules.html - three sections (same text as en, no translation yet)
        'rules_scoring_header': 'Система начисления очков за уровни',
        'rules_scoring_body': """Очки идут по возрастанию: чем лучше игрок, тем меньше очков.

Общая формула очков: степенное среднее (степени -1/3) всех 6 рекордов.

Место в топе для прогресса вычисляется таким образом:
f = h * a * (T/c) ^ (ln(b/a) / ln(T/t))
h - место уровня
c - процент прогресса
^ - возведение в степень
ln - натуральный логарифм
a = 2
b = 3 + 8 / \u221ah
t - лист процент на уровне
T - эндинг процент на уровне

Прогресс считается по используемой в уровне в ванильной версии игры системе подсчета процентов, только с нуля.

Место за прогресс может быть дробным. Итоговые очки в общей формуле округляются до сотых.

Место не может быть больше 300. Отсутствие уровней считается как 300 место.

В общем топе уровни считаются по Global Demonlist, в мобильном топе по World Mobile List.

Не входящие в топ уровни считаются как приравненные к ним уровни из топа. Все уровни можно посмотреть на странице Уровни каждого топа. Общий топ считает уровни по Global Demonlist, мобильный топ - по World Mobile List, топ платформеров - по The Platformer List.""",
        'rules_counting_header': 'Правила учета рекордов',
        'rules_counting_body': """Для учета рекорд должен быть внесен хотя бы в один из следующих листов: Global Demonlist, Pointercrate, World Mobile List, либо находиться на проверке в Global Demonlist.

Для учета рекорда в мобильном топе он должен быть поставлен на мобильном устройстве, без подключения клавиатур и других устройств извне.

Недавние рекорды (до 1 месяца) и прогрессы от лист процента могут добавляться сразу, до их появления в листах, при следующих условиях: игрок уже имел внесенные в листы рекорды достаточно близкой сложности, не перестал кидать свои рекорды в листы и не признан подозрительным командой админов.

Если игрок получает бан в Global Demonlist не за читы, то его рекорды все еще могут вноситься в топ.

Если игрок получает бан в Global Demonlist без сохранения рекордов за достоверно выясненный хак одного из внесенных рекордов, то на время бана его убирают из топа, даже если в других листах он не забанен.

Также могут добавляться рекорды на уровнях, не входящих в листы, когда их примерную сложность становится возможно определить. Для этого уровень должен быть достойным оценки (по критериям Global Demonlist). Исключение - уровни, имеющие историческую ценность (Endless Travel, Old Abyss of Darkness, True Innards).

Прогресс на еще не верифицированном уровне удаляется у игрока, если его версия уровня становится неактуальной.

Уровни, не соответствующие критериям Global Demonlist о 2p уровнях не учитываются в рейтинге.

На уровнях, значительно усложнившихся в 2.2 (Silent clubstep, SARY NEVER CLEAR (Optic Sunflow)) 2.1 рекорды считаются отдельно.

Для учета рекорда в топе платформеров, он должен быть внесен в один из следующих листов: The Platformer List, Platformer Rank, Platformer Demonlist (Pemonlist).

Рекорды на уровнях, которых нет в The Platformer List, но есть в Platformer Rank, считаются как в Platformer Rank.""",
        'rules_limits_header': 'Лимиты топов по очкам',
        'rules_limits_body': 'Общий топ: 250 очков\nМобильный топ: 250 очков\nТоп платформеров: 75 очков',
    },
}


def t(key: str, lang: str, **kwargs) -> str:
    """Translate a UI string key to the given language.

    Looks up the key in TRANSLATIONS[lang]; if missing, falls back to
    the English value; if that is also missing, returns the key itself.

    Additional keyword arguments are formatted into the result string
    (e.g. t('search_desc', 'ru', label='Main board')).
    """
    translations = TRANSLATIONS.get(lang, {})
    result = translations.get(key)
    if result is None:
        result = TRANSLATIONS.get('en', {}).get(key, key)
    if kwargs:
        try:
            result = result.format(**kwargs)
        except (KeyError, ValueError):
            pass
    return result
