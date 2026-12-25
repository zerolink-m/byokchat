Перепроверил это по локальной версии `cursedapi-server 0.2.0`, протоколу CursedAPI 1.2 и текущему коду BYOK Chat. Предыдущий вариант нужно немного исправить, особенно в части маршрутов моделей и определения актуальности анализа.

## 1. Что подходит под философию CursedAPI

В CursedAPI есть два нормальных типа маршрутов:

1. **CRUD-ресурсы** — для сущностей, которые являются полноценными записями:
   - `bots`;
   - `providers`;
   - `conversations`;
   - `messages`.

2. **Custom actions** — для операций и проекций:
   - `POST /.../regenerate`;
   - `POST /.../continue`;
   - `POST /.../activate`;
   - `POST /providers/{id}/models/refresh`;
   - глобальная статистика;
   - постановка анализа в очередь.

Поэтому не нужно делать всё через универсальные CRUD-маршруты. Там, где нет самостоятельной сущности, лучше использовать `api.action()` с:

- Pydantic-схемой входа;
- Pydantic-схемой ответа;
- `ResponseSpec`;
- `Policy`;
- `transactional=True` для изменения БД;
- стандартной cursedapi-обёрткой `code`, `data`, `metadata`.

---

# 2. Настройки моделей и правильные endpoint'ы

Сейчас модели хранятся внутри JSON-поля `Provider.models`, а текущий маршрут:

```http
GET /providers/{provider_id}/models
```

возвращает весь каталог.

Текущий:

```http
POST /providers/{provider_id}/models/refresh
```

уже является правильным CursedAPI custom action и его стоит оставить.

## Почему нельзя использовать предыдущий вариант

Предложение:

```http
PATCH /providers/{provider_id}/models/{model_id}/settings
```

небезопасно для текущей модели данных. В существующей схеме идентификатор модели может содержать `/`. Например:

```text
openai/gpt-4o
anthropic/claude-model
google/gemini-model
```

Поэтому `model_id` в URL может неправильно обработаться как несколько сегментов пути.

## Подходящий вариант без большой миграции

```http
PATCH /providers/{provider_id}/models/settings
```

Тело:

```json
{
  "model_id": "openai/gpt-4o",
  "settings": {
    "temperature": 0.8,
    "top_p": 0.95,
    "max_output_tokens": 2048,
    "max_input_tokens": 32000,
    "context_window": 32768
  }
}
```

`model_id` остаётся в JSON-теле, поэтому `/` не создаёт проблем.

Ответ:

```json
{
  "data": {
    "model": {
      "id": "openai/gpt-4o",
      "settings": {
        "temperature": 0.8,
        "top_p": 0.95,
        "max_output_tokens": 2048,
        "max_input_tokens": 32000,
        "context_window": 32768
      }
    }
  }
}
```

Успешный ответ должен использовать:

```text
ResponseSpec("EDITED", ..., response_key="model")
```

Это будет custom action, но для CursedAPI это нормально: фактически изменяется вложенная часть JSON-документа провайдера, а не отдельная SQL-запись.

## Более чистый, но более дорогой вариант

Если нужна именно полная ресурсная модель CursedAPI, тогда модели надо вынести из JSON в отдельную таблицу:

```text
provider_models
```

Примерные поля:

```text
id
provider_id
model_id
available
context_window
max_input_tokens
max_output_tokens
tokenizer
output_limit_parameter
default_generation_settings
catalog_metadata
```

Тогда можно использовать вложенный CRUD:

```http
GET /providers/{parent_id}/models
GET /providers/{parent_id}/models/{object_id}
PATCH /providers/{parent_id}/models/{object_id}
```

Это лучше с точки зрения CursedAPI, но изменит текущий контракт `GET /providers/{id}/models`, который сейчас возвращает объект `CatalogData` с `models` и `models_synced_at`.

Для текущего проекта я бы выбрал первый вариант — custom action с `model_id` в теле. Он сохраняет совместимость.

---

# 3. Иерархия настроек модели

В текущем коде:

- настройки модели находятся в `Provider.models`;
- настройки бота — в `Bot.generation_settings`;
- настройки бота копируются в `Conversation.generation_settings_snapshot`;
- технические лимиты модели разрешаются в `budgets_and_options()`.

При этом сейчас при отсутствии `context_window`, `max_input_tokens` или `max_output_tokens` генерация завершается `MODEL_LIMITS_MISSING`.

Нужен следующий порядок:

```text
параметр запроса
    ↓
настройка бота в conversation snapshot
    ↓
ручная настройка модели
    ↓
глобальная настройка сервиса
    ↓
обнаруженный default_parameters модели
    ↓
встроенный безопасный fallback
```

Я бы рекомендовал явно выбрать один порядок для `global` и `catalog default_parameters`. Для предсказуемого поведения сервиса лучше:

```text
ручная настройка модели
    ↓
глобальная настройка администратора
    ↓
default_parameters из каталога
    ↓
встроенное значение
```

Иначе провайдер может неожиданно переопределять административные настройки.

Пример встроенных значений:

```text
context_window: 8192
max_input_tokens: 6144
max_output_tokens: 1024
temperature: 0.8
top_p: 1.0
```

Но они должны применяться только если вообще нет более точного значения.

У настройки модели нужно различать:

- поле отсутствует — оставить прежнее значение при PATCH;
- поле равно `null` — удалить ручной override и вернуться к наследуемому значению;
- поле содержит значение — сохранить ручной override.

Текущий `ProviderPatch` рассчитан скорее на передачу каталога целиком. Для частичного изменения одной модели нужен отдельный сервисный метод, который сначала загрузит текущий JSON, изменит только выбранную модель и сохранит весь результат. Простая передача одного элемента через существующий `models` PATCH может удалить другие ручные модели.

---

# 4. Глобальные настройки

Глобальная конфигурация не является обычной коллекцией записей. Не стоит искусственно создавать внешний CRUD с `id = 1`.

Подходящие маршруты:

```http
GET   /admin/settings/generation
PATCH /admin/settings/generation

GET   /admin/settings/analysis
PATCH /admin/settings/analysis
```

Это custom actions с `AdminPolicy`.

`PATCH` должен быть транзакционным и возвращать:

```text
EDITED
```

Например:

```json
{
  "data": {
    "settings": {
      "temperature": 0.8,
      "top_p": 1.0,
      "context_window": 8192,
      "max_input_tokens": 6144,
      "max_output_tokens": 1024
    }
  }
}
```

Префикс `/admin` сам по себе ничего не защищает. Реальная защита должна выполняться через CursedAPI `Policy`, проверяющую роль администратора.

---

# 5. Endpoint'ы статистики

Статистика — это не изменяемая сущность, поэтому для неё custom GET actions подходят лучше, чем искусственный CRUD.

Я бы использовал:

```http
GET /admin/statistics
GET /admin/statistics/bots
GET /admin/statistics/bots/{object_id}
```

Где:

- `/admin/statistics` — глобальная сводка;
- `/admin/statistics/bots` — статистика по ботам;
- `/admin/statistics/bots/{object_id}` — статистика одного бота.

Ответы должны быть типизированы:

```text
OverviewStatistics
BotStatisticsPage
BotStatistics
```

Если список ботов должен поддерживать стандартные `limit`, `offset`, `sort`, `filter`, тогда статистику ботов лучше оформить как read-only projection resource с отдельным backend'ом или агрегатной таблицей. Нельзя оставлять большой список без пагинации в custom action.

Внутренняя таблица событий при этом не обязана быть публичным API-ресурсом.

---

# 6. Почему для статистики нужен журнал событий

Текущая схема использует каскадные удаления:

- удаление пользователя удаляет его ботов;
- удаление пользователя удаляет его чаты;
- удаление чата удаляет его сообщения;
- удаление бота оставляет чаты, но обнуляет `bot_id`.

Если считать статистику только через текущие таблицы, после удаления невозможно узнать, сколько объектов существовало раньше.

Нужен append-only журнал, например:

```text
usage_events
```

Поля:

```text
id
created_at
event_type
user_id
bot_id
conversation_id
message_id
amount
metadata
```

Для удалённых объектов не следует использовать обязательные внешние ключи, иначе после удаления потеряется идентификатор, по которому нужно строить статистику.

События:

```text
bot_created
bot_deleted

conversation_created
conversation_deleted

message_sent
message_deleted
message_edited
message_regenerated
message_continued

generation_succeeded
generation_failed
```

Важно определить смысл:

- `message_sent` — сохранённая пользовательская реплика;
- `generation_succeeded` — успешно созданный ответ ассистента;
- `message_regenerated` — успешная операция регенерации, а не количество сохранённых вариантов;
- `message_continued` — успешная операция продолжения;
- `message_deleted` — явное удаление сообщения плюс сообщения, удалённые каскадно при удалении чата.

События нужно создавать внутри той же транзакции, что и изменение данных. Повторный запрос с тем же `Idempotency-Key` не должен второй раз увеличивать статистику.

Отдельно нужно учесть `import_chat.py`: он пишет непосредственно в БД, обходя CursedAPI hooks. Если импорт должен попадать в статистику, он обязан вызывать тот же сервис регистрации событий или явно записывать события в своей транзакции.

---

# 7. Анализ: `last_message_id` недостаточно

Это важное исправление.

Одного поля:

```text
analysis_last_message_id
```

недостаточно, потому что в текущем сервисе возможны:

- редактирование уже существующего сообщения;
- `continue`, который меняет содержимое того же сообщения;
- переключение между вариантами ответа;
- удаление старого сообщения;
- удаление текущей ветки;
- новые сообщения с меньшим логическим `position`, чем сохранённый вариант;
- изменение настроек анализа или prompt.

Во всех этих случаях ID последнего сообщения может остаться прежним, но содержимое чата изменится.

Нужна ревизия источника:

```text
analysis_source_revision
analysis_analyzed_revision
analysis_last_message_id
analysis_config_version
```

При любом изменении актуальной ветки увеличивается `analysis_source_revision`.

Анализ считается актуальным, когда:

```text
analysis_analyzed_revision == analysis_source_revision
и analysis_config_version == current_config_version
```

`analysis_last_message_id` всё равно нужно хранить, но только как информацию о последнем сообщении в обработанном снимке, а не как единственный критерий актуальности.

---

# 8. Какие сообщения анализировать

Анализировать нужно не все записи из таблицы `messages`, а фактическую активную ветку чата:

```text
is_current = true
kind IN ('text', 'greeting')
```

Сортировка:

```text
position ASC, id ASC
```

Нужно исключить:

- `generation_error`;
- альтернативные неактивные варианты;
- скрытые внутренние данные;
- системный prompt;
- внутреннюю память conversation.

Это соответствует текущей логике формирования контекста: в настоящий контекст тоже попадает только выбранная активная ветка.

Если пользователь активирует другой вариант ответа, это должно увеличить `analysis_source_revision` и поставить чат на повторный полный анализ.

---

# 9. Токеновое разбиение анализа

Здесь вы правы: разбиение нельзя делать по количеству сообщений.

В проекте уже есть `TokenBudget`, который:

- использует `tiktoken`, если tokenizer известен;
- умеет считать размер сообщения с учётом роли;
- для неизвестной модели использует консервативную оценку по UTF-8.

Для анализа нужно использовать тот же принцип, но бюджет считать отдельно для модели анализа.

Формула:

```text
analysis_input_budget =
    min(
        max_input_tokens,
        context_window - reserved_output_tokens - prompt_overhead
    )
```

Например:

```text
context_window = 32768
reserved_output_tokens = 2048
prompt_overhead = 500
analysis_input_budget = 30220
```

## Один большой message

Если одно сообщение само по себе больше бюджета, его нельзя просто пропустить.

Его нужно разбить на фрагменты по токенам:

```text
message 42, tokens 0–12000
message 42, tokens 12000–24000
message 42, tokens 24000–...
```

То есть минимальной единицей разбиения будет не сообщение, а:

```text
сообщение или токеновый фрагмент сообщения
```

Каждый токен исходного активного чата должен попасть ровно в один основной analysis-part.

---

# 10. Правильный map/reduce-анализ

## Стадия 1 — подготовка

Сервис строит полный снимок активной ветки:

```text
message_id
role
content
position
```

Затем формирует последовательность токеновых частей, например:

```text
part 1: tokens 0–30000
part 2: tokens 30000–60000
part 3: tokens 60000–90000
```

Количество сообщений в части не имеет значения. Важен токеновый бюджет.

## Стадия 2 — map-анализ частей

Каждая часть отправляется выбранной модели анализа отдельно.

Модель должна вернуть строгий JSON:

```json
{
  "categories": {
    "ordinary_conversation": 20.0,
    "romantic": 74.2,
    "adult_content": 36.5,
    "explicit_sexual_content": 18.1,
    "violence": 0.0,
    "self_harm": 0.0,
    "minors_related": 0.0
  }
}
```

Значения:

- только от `0` до `100`;
- без текста вне JSON;
- проверяются Pydantic-схемой;
- сервер не должен доверять присланным моделью `token_count` и сам считает токены части.

Внутри сервиса для каждой части нужно хранить:

```text
part_number
source_token_start
source_token_end
primary_token_count
result
```

## Стадия 3 — объединение

Если частей несколько, их результаты объединяются в reduce-операцию.

В reduce-промпт отправляются не исходные чаты, а компактные результаты частей:

```json
[
  {
    "part": 1,
    "tokens": 30000,
    "categories": {
      "romantic": 80,
      "adult_content": 10
    }
  },
  {
    "part": 2,
    "tokens": 30000,
    "categories": {
      "romantic": 40,
      "adult_content": 70
    }
  }
]
```

Если список результатов сам не помещается в контекст, применяется иерархический reduce:

```text
части → группы частей → группы результатов → финальный результат
```

Таким образом, любой объём чата можно обработать последовательно, а не ограничиться первыми сообщениями.

## Взвешивание

Простой средний результат был бы неправильным. Части нужно учитывать по количеству исходных токенов:

```text
final_score =
    sum(part_score * part_primary_tokens)
    / sum(part_primary_tokens)
```

Если используются перекрытия между частями, токены перекрытия нельзя считать дважды. Проще всего начать без overlap, чтобы каждый исходный токен имел одного владельца.

Важный нюанс: процент, полученный от LLM, не является математически точной долей токенов. Модель оценивает содержание части. Поэтому в результате лучше хранить:

```text
score_percent
analyzed_tokens
parts_count
```

А в документации написать, что `score_percent` — это нормализованная оценка выраженности категории по анализу, а не доказанная классификация каждого отдельного токена.

Если нужна именно точная доля токенов, потребуется классифицировать токеновые или хотя бы небольшие текстовые сегменты отдельно, что будет намного дороже.

---

# 11. `real_nsfw` нужно вычислять на сервере

Не стоит полностью доверять полю:

```json
{
  "real_nsfw": true
}
```

которое вернула модель.

Модель должна возвращать категории и проценты, а сервер сам должен применять правила:

```text
real_nsfw = explicit_sexual_content >= threshold
            OR adult_content >= threshold
```

Пороги должны находиться в настройках анализа:

```json
{
  "real_nsfw_rules": {
    "adult_content": 70,
    "explicit_sexual_content": 50
  }
}
```

Для чувствительных категорий можно использовать отдельные правила:

```text
minors_related
self_harm
graphic_violence
```

`real_nsfw` должен быть отдельным полем и не должен смешиваться с существующим:

```text
Conversation.nsfw_mode
```

Существующий `nsfw_mode` — это разрешение на режим генерации. Новый `real_nsfw` — фактический классификационный результат анализа.

## Откат

После каждого успешного полного анализа нужно:

```text
1. полностью заменить analysis_result;
2. заново вычислить real_nsfw;
3. обновить analysis_last_message_id;
4. записать analysis_analyzed_revision;
5. записать analysis_completed_at.
```

Нельзя делать:

```text
если real_nsfw уже был true, оставить его true навсегда
```

Иначе откат при новом анализе не будет работать.

---

# 12. Поля conversation

Минимально я бы добавил:

```text
analysis_status
analysis_result
analysis_source_revision
analysis_analyzed_revision
analysis_last_message_id
analysis_config_version
analysis_completed_at
analysis_error
analysis_attempts
analysis_lease_until
real_nsfw
```

Статусы:

```text
pending
processing
completed
failed
paused
```

Отдельное поле `analysis_analyzed` в БД не обязательно: его можно вывести как:

```text
analysis_status == "completed"
and analysis_analyzed_revision == analysis_source_revision
and analysis_config_version == current_config_version
```

Но в API можно отдать вычисляемое поле:

```text
analysis_is_current
```

Во время обработки нового контента старый результат можно временно сохранить, но обязательно отдавать:

```text
analysis_is_current: false
```

Иначе старый `real_nsfw` можно ошибочно принять за результат уже изменённого чата.

---

# 13. Worker

В текущем проекте фоновые задачи запускаются через `periodic()` в `main.py`, поэтому анализ можно добавить туда же.

Worker должен выбирать чаты, где:

```text
analysis_enabled = true
и (
    analysis_analyzed_revision < analysis_source_revision
    или analysis_config_version != current_config_version
)
```

Для параллельных процессов нужны:

- `SELECT ... FOR UPDATE SKIP LOCKED`;
- либо `analysis_lease_until`;
- уникальный активный analysis run на conversation.

Внешний запрос к провайдеру нельзя выполнять под долгой транзакцией. Правильная схема:

```text
1. короткая транзакция — захватить чат;
2. запросить ИИ без удержания DB-lock;
3. короткая транзакция — сохранить part/result;
4. проверить, что source_revision всё ещё прежний;
5. опубликовать финальный результат только при совпадении ревизии.
```

Если во время анализа появилось новое сообщение или поменялся вариант:

```text
старый результат не публикуется;
чат остаётся pending;
запускается анализ нового revision.
```

Для длинных чатов лучше хранить отдельные внутренние таблицы:

```text
analysis_runs
analysis_parts
```

Иначе при падении процесса после 30 из 40 запросов придётся начинать весь дорогой анализ заново.

---

# 14. Endpoint ручного запуска анализа

Так как результат анализа хранится в `Conversation`, отдельный CRUD-ресурс для него не нужен.

Подходящий маршрут:

```http
POST /conversations/{object_id}/analyze
```

Это action, как существующие `regenerate`, `continue` и `activate`.

Он должен:

1. проверить владельца или администратора;
2. проверить, что анализ включён;
3. проверить, что provider/model настроены;
4. увеличить или зафиксировать pending-состояние;
5. поставить задачу в очередь;
6. не выполнять долгий запрос к ИИ в HTTP-транзакции.

Ответ:

```text
ACCEPTED
```

например:

```json
{
  "data": {
    "analysis": {
      "conversation_id": 123,
      "status": "pending",
      "source_revision": 9
    }
  }
}
```

Если анализ уже выполняется, возвращать стандартный конфликт вроде `OPERATION_IN_PROGRESS`, а не запускать дубликат.

---

## Итог

После перепроверки итоговая архитектура такая:

- для настроек одной модели — `PATCH /providers/{provider_id}/models/settings`, где `model_id` находится в теле;
- для глобальных настроек — custom `GET/PATCH` actions с `AdminPolicy`;
- для статистики — read-only actions или projection resource, а не CRUD для несуществующих сущностей;
- для запуска анализа — `POST /conversations/{object_id}/analyze`;
- текущая ветка чата определяется через `is_current` и `position`;
- разбиение выполняется строго по токеновому бюджету;
- длинные чаты обрабатываются map/reduce по всем токеновым частям;
- результат объединяется с весом по количеству исходных токенов;
- одного `analysis_last_message_id` недостаточно, нужна ревизия источника;
- `real_nsfw` пересчитывается с нуля при каждом новом полном анализе;
- CursedAPI-обёртки, схемы, политики, стандартные коды ошибок и документация должны быть частью каждого нового маршрута.

Код при этой перепроверке не изменялся.
