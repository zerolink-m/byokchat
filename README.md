# BYOK Chat

Асинхронный self-hosted API для текстовых диалогов с ботами. Пользователь подключает свой OpenAI-совместимый провайдер и выбирает его модель при каждой генерации. API использует cursedapi 1.2 под префиксом `/v1`.

## Запуск

Нужны Python 3.11+ и MySQL 8.4. Создайте пустую базу MySQL с кодировкой `utf8mb4` и пользователя с доступом к ней. Из корня проекта выполните:

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
cp .env.example .env
python -c 'import secrets; print(secrets.token_urlsafe(48))'
```

Укажите фактический `DATABASE_URL` и вставьте сгенерированное значение в `JWT_SECRET` в `.env`. Если пароль MySQL содержит специальные символы URL, закодируйте их. Затем запустите миграции и приложение:

```sh
alembic upgrade head
uvicorn byokchat.main:create_app --factory --host 127.0.0.1 --port 8000
```

Swagger доступен на `/docs`, спецификация OpenAPI — на `/v1/openapi.json`, описание в Markdown — на `/v1/cursedapi.md`. Форматы запросов и возможности отдельных маршрутов также доступны через `OPTIONS` и заголовок `cursed-schema-url`, когда он объявлен. `GET /v1/health` и `GET /v1/version` открыты и не требуют подключения к БД.

Для создания первого администратора зарегистрируйте обычный аккаунт и вручную поменяйте его роль в своей базе:

```sql
UPDATE users SET role = 'admin', updated_at = UNIX_TIMESTAMP()
WHERE email = 'admin@example.com';
```

Перед публичным запуском отдавайте API через HTTPS. Ключи провайдеров хранятся открытым текстом и доступны владельцу и администраторам через API. Ограничьте доступ к БД и её резервным копиям. Провайдер с URL `http://` получает ключ и содержимое диалога по незашифрованному соединению.

## Первый диалог

JSON-тела имеют форму `{"data": ...}`. Защищённые запросы передают access в `Authorization: Bearer <access_token>`.

| Шаг | Запрос | Что передать в `data` |
| --- | --- | --- |
| Регистрация | `POST /v1/auth/register` | `{"email":"reader@example.com","password":"длинный пароль"}` |
| Получение access | `POST /v1/auth/refresh` | Без тела, в заголовке Bearer передаётся refresh |
| Подключение провайдера | `POST /v1/providers` | `{"provider":{...}}` |
| Создание бота | `POST /v1/bots` | `{"bot":{"name":"Лина","description":"Следопыт","greeting":"Привет!","system_prompt":"Ты Лина, следопыт."}}` |
| Создание диалога | `POST /v1/conversations` | `{"conversation":{"bot_id":1}}` |
| Отправка реплики | `POST /v1/conversations/1/messages` | `{"message":{"provider_id":1,"model":"my-model","content":"Что ты нашла?"}}` |
| Повтор ответа | `POST /v1/conversations/1/messages/3/regenerate` | `{"provider_id":1,"model":"my-model"}` |

Регистрация возвращает refresh. Вход через `POST /v1/auth/login` с email и паролем возвращает пару токенов. Access действует 3600 секунд. Refresh живёт, пока сессия существует и с последнего входа или обновления прошло меньше 60 дней. `User-Agent`, `Accept-Language` и `Time-Zone` передаются при входе и refresh. Сессии можно просматривать и отзывать через `/v1/sessions`. Для смены пароля отправьте `PATCH /v1/auth/password` с `old_password` и `new_password` в `data`.

Пример провайдера с ручной моделью, если сервер не предоставляет каталог:

```json
{
  "data": {
    "provider": {
      "base_url": "https://provider.example.com/any/path/v1",
      "response_type": "chat_completions",
      "auth_key": "your-provider-key",
      "models": {
        "my-model": {
          "type": "manual",
          "context_window": 8192,
          "max_input_tokens": 7168,
          "max_output_tokens": 1024
        }
      }
    }
  }
}
```

Доступны `chat_completions`, `responses` и `completions`. Просмотр каталога — `GET /v1/providers/{id}/models`, ручное обновление — `POST /v1/providers/{id}/models/refresh`. Для генерации у модели должны быть заданы три лимита токенов из примера. Можно указать `tokenizer` для поддерживаемой кодировки tiktoken. Для неизвестных моделей используется консервативная оценка по размеру текста в UTF-8. Параметр `output_limit_parameter` позволяет выбрать поддерживаемое провайдером имя лимита или значение `none`, когда сервер не принимает такой параметр.

Копия `system_prompt` закрепляется за диалогом при создании. Память поддерживается автоматически: когда старые реплики начинают выпадать из контекста, сервер пробует получить краткое резюме отдельным запросом к выбранной модели. Этот запрос расходует токены провайдера. Сбой обновления памяти не мешает попытке получить ответ бота. Приветствие доступно только для чтения.

У вариантов ответа общие `variant_group_id` и `position`. Активный вариант имеет `is_current: true`. `GET /v1/conversations/{id}/messages/{message_id}/variants` возвращает основной ответ и его альтернативы. `POST /v1/conversations/{id}/messages/{message_id}/activate` без тела выбирает сохранённый вариант и сохраняет его место в ленте. В контекст попадает только выбранный ответ. Перегенерировать можно основной вариант последнего ответа. Остальные сохранённые варианты также доступны в `GET /v1/conversations/{id}/message-versions`.

Ответ генерации приходит целиком и содержит сохранённые `user_message` и `assistant_message`. При ошибке провайдера API возвращает HTTP 502 и сохраняет реплику с префиксом `GENERATION ERROR:`. Для безопасного повтора одного запроса с теми же параметрами передайте один и тот же `Idempotency-Key`. Для новой попытки после сбоя используйте действие `regenerate` и новый ключ. Одновременно в диалоге выполняется одна генерация.

## Тесты

```sh
python -m pip install -e '.[test]'
python -m pytest -q
```

Для сквозных тестов на MySQL сначала примените миграции к отдельной тестовой базе и задайте `BYOKCHAT_TEST_MYSQL_URL`. Эти тесты создают в ней пользователей и диалоги. Провайдер в тестах подменяется, поэтому ключ и платные запросы не нужны.
