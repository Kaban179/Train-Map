# API прототипа (не целевой контракт v1)

Этот справочник описывает только существующее приложение `rail_tracker.api:app` от 25 ноября.
Целевые public/owner endpoints, модели и правила совместимости этапа 1 — [CONTRACTS.md](CONTRACTS.md).
Машинная схема этапа 1 генерируется отдельно; `/openapi.json` работающего прототипа пока содержит старое API.
Общий Bearer-токен и старые `/api/v1/*` ниже не реализуют изоляцию public/owner и не подходят для публичного выпуска.
Старый `confidence`, фиксированный stale и имя `observed_anchor` не переопределяют семантику целевых моделей.

Для локальной проверки этапа 4 отдельная точка — `rail_tracker.public_api:create_app`
(factory), публичная часть контракта описана в [CONTRACTS.md](CONTRACTS.md).
Это не разрешение внешнего размещения. Старое приложение остаётся прототипом.
`GET /api/v1/public/schedule-observations` возвращает страницы строк станционного расписания,
общее число несвязанных строк и число отклонённых ниток; строки не равны уникальным рейсам.

Точный машинный контракт и валидация параметров: `/openapi.json`; интерактивный справочник: `/docs`. Только GET/HEAD. `RAIL_API_TOKEN`, если задан, требует `Authorization: Bearer …` на всех адресах, включая health и HTML. Страница без токена доступна только при отключённой защите; при включённой защите сначала открыть её клиентом с заголовком авторизации (например через локальный reverse proxy), поле токена используется для последующих fetch. Нельзя передавать секрет в URL.

| GET | Ответ |
|---|---|
| `/health/live` | Жив ли процесс |
| `/health/ready` | Доступна ли схема SQLite; 503 при ошибке |
| `/api/v1/sources` | Источники, время последнего события и локального получения; отсутствие событий явно null |
| `/api/v1/routes?limit=20&offset=0` | Ограниченная страница версий маршрутов (координаты lon, lat) |
| `/api/v1/routes/{id}` | GeoJSON Feature LineString с происхождением геометрии |
| `/api/v1/trips?limit=100&offset=0` | Страница рейсов с остановками; порядок по id |
| `/api/v1/trips/{id}` | Рейс, расписание, источник, route_id |
| `/api/v1/trips/{id}/position?at=2026-11-25T12:00:00Z` | Расчёт одной позиции; без at — сейчас |
| `/api/v1/positions?at=…&limit=100&offset=0` | GeoJSON FeatureCollection оценок, calculated_at; рейсы в окне: отправление не позднее at+6h и конечное прибытие не ранее at−6h |

`limit` 1–100, `offset` 0–100000. `at` обязательно с timezone; `+` в query кодировать `%2B`, либо использовать Z. Ошибки: 401 токен, 404 неизвестный id, 405 операция записи, 413 слишком длинный query, 422 невалидный параметр, 429 rate limit (120 запросов/мин/IP/процесс). Rate limiter не доверяет X-Forwarded-For; Uvicorn нужно запускать с `--no-proxy-headers` при прямом доступе и доверять только проверенному локальному reverse proxy при проксировании. API не является публичным upstream-прокси.

Поля позиции: `coordinates` (lon, lat), `chainage` (доля общей длины 0…1), `kind` (synthetic/schedule_estimate), `method`, `evidence`, `anchor_time`, `delay_seconds`, `stale`, `uncertain`, `capped_at_unconfirmed_station`, `calculated_at`. `evidence=observed_anchor` не означает наблюдение координаты между станциями. Порог stale события сейчас 3600 секунд; без событий stale=true. Это консервативный признак отсутствия свежих фактов, не расписания. Реальный GPS-класс в MVP отсутствует. `confidence=low` — фиксированное предупреждение прототипа, не статистическая вероятность.

Исторический at сейчас пересчитывает оценку по имеющейся истории событий (occurred_at), не воспроизводит точное состояние знаний на ту дату по received_at. Опоздавшие сообщения поэтому могут изменить историческую оценку. События будущего относительно at игнорируются.

Входные данные: локальная команда `rail-collector import-json file.json`, не HTTP POST. Формат генерируется Pydantic: `python -c "import json; from rail_tracker.models import ImportBatch; print(json.dumps(ImportBatch.model_json_schema(), indent=2))"`. Набор проверяется целиком до транзакции; размер файла ≤10MB. Неизвестные поля отклоняются. Повтор того же id с другими данными отклоняется: обновлённому маршруту/рейсу требуется новая версия id. Отмена/коррекции событий пока не поддерживаются — их нельзя молча импортировать как обычный рейс.

Передача геометрии из `tools/build_rail_route.py`: после ручного QA взять `geometry.coordinates` как `routes[].coordinates`, `properties.checkpoint_fractions` как stop chainage; заполнить immutable route.id и geometry_source с OSM timestamp/checksum. Инструмент не создаёт расписание и не подтверждает фактический путь поезда.

Локальный public API получает список участков из `RAIL_PUBLIC_CONFIG` (по умолчанию `configs/corridors.json`). Список доступен через `/api/v1/public/corridors`; journeys, positions и schedule-observations фильтруются по `corridor_id`. Позиция не содержит ревизию расписания, поэтому атомарность отдельных ответов journeys и positions не гарантируется.
