# Коды ошибок BYOK Chat

Для отображения ошибки используйте строку `code`. `code_detail` и `error.error` содержат описание для человека. Например, HTTP 409 с кодом `384` означает, что нужно дождаться окончания генерации, а `385` означает, что для перегенерации сначала нужно выбрать основной вариант.

Для ошибок формы CursedAPI использует стандартный код `269`, а ошибки отдельных полей помещает в `error.fields`. Для неизвестного кода клиент может показать общее сообщение.

Если массовая операция выполнена частично, код отдельного отклонённого элемента находится в `failed[].error.code`.

Сохранённое сообщение с `kind: generation_error` содержит `error_code`. При повторе того же запроса с `Idempotency-Key` API возвращает прежний код. Старые записи об ошибках получили общий код `418`.

| Код | HTTP | Имя | Значение |
| --- | --- | --- | --- |
| `384` | 409 | `GENERATION_IN_PROGRESS` | A generation is already in progress in this conversation. |
| `385` | 409 | `REGENERATION_REQUIRES_MAIN` | Only the main reply variant can be regenerated. |
| `386` | 409 | `REPLY_NOT_LATEST` | Only the latest reply can be regenerated. |
| `387` | 409 | `SOURCE_MESSAGE_DELETED` | The original user message was deleted. |
| `388` | 409 | `NO_REPLY_VARIANTS` | This message has no reply variants. |
| `389` | 409 | `VARIANT_NOT_SELECTABLE` | Only saved assistant replies can be selected. |
| `390` | 403 | `GREETING_IMMUTABLE` | The greeting is read-only. |
| `391` | 403 | `MESSAGE_NOT_EDITABLE` | Only assistant replies can be edited. |
| `392` | 422 | `MODEL_UNAVAILABLE` | The selected model is not available. |
| `393` | 422 | `MODEL_LIMITS_MISSING` | Configure the model token limits before generating. |
| `394` | 422 | `OUTPUT_LIMIT_EXCEEDED` | The output limit exceeds the configured model budget. |
| `395` | 422 | `INPUT_CONTEXT_TOO_LARGE` | The prompt and latest message exceed the input token budget. |
| `396` | 422 | `TOKENIZER_UNSUPPORTED` | The model tokenizer is not supported. |
| `397` | 409 | `GENERATION_INACTIVE` | The generation is no longer active. |
| `398` | 409 | `GENERATION_RESULT_REMOVED` | The result of this request is no longer available. |
| `399` | 422 | `IDEMPOTENCY_KEY_INVALID` | Idempotency-Key must be at most 128 bytes. |
| `400` | 502 | `PROVIDER_UNREACHABLE` | The provider could not be reached. |
| `401` | 502 | `PROVIDER_AUTH_FAILED` | The provider refused authentication or access. |
| `402` | 502 | `PROVIDER_RATE_LIMITED` | The provider rate limit was reached. |
| `403` | 502 | `PROVIDER_TIMEOUT` | The provider request timed out. |
| `404` | 502 | `PROVIDER_INVALID_RESPONSE` | The provider returned an invalid response. |
| `405` | 502 | `PROVIDER_EMPTY_RESPONSE` | The provider returned no text. |
| `406` | 502 | `PROVIDER_REQUEST_REJECTED` | The provider rejected the request. |
| `407` | 502 | `PROVIDER_OUTPUT_LIMIT_UNSUPPORTED` | The model's output limit is incompatible with this provider API. |
| `408` | 422 | `PROVIDER_URL_REJECTED` | The provider URL is invalid or outside the allowed network. |
| `409` | 422 | `PROVIDER_MODEL_SETTINGS_INVALID` | The requested model settings are invalid. |
| `410` | 422 | `AVATAR_URL_INVALID` | Invalid avatar URL. |
| `411` | 502 | `AVATAR_UNAVAILABLE` | The upstream image is unavailable or invalid. |
| `412` | 401 | `LOGIN_CREDENTIALS_INVALID` | Incorrect email or password. |
| `413` | 401 | `CURRENT_PASSWORD_INCORRECT` | Incorrect current password. |
| `414` | 409 | `ACCOUNT_EMAIL_TAKEN` | The email is already registered. |
| `415` | 401 | `SESSION_INVALIDATED` | The session was revoked or no longer exists. |
| `416` | 401 | `SESSION_IDLE_EXPIRED` | The session has expired due to inactivity. |
| `417` | 502 | `PROVIDER_CATALOG_INVALID` | The provider returned an invalid model catalog. |
| `418` | 502 | `PROVIDER_REQUEST_FAILED` | The provider request failed. |
| `419` | 502 | `GENERATION_INTERRUPTED` | The generation was interrupted. |
| `420` | 409 | `REGENERATION_NOT_SUPPORTED` | This message type cannot be regenerated. |
| `421` | 502 | `PROVIDER_QUOTA_EXHAUSTED` | The provider reported insufficient credits or quota. |
| `422` | 502 | `PROVIDER_DESTINATION_BLOCKED` | The provider destination is outside the allowed network. |
| `423` | 404 | `CHAT_PROVIDER_NOT_FOUND` | The selected provider is not accessible. |
| `424` | 404 | `CHAT_CONVERSATION_NOT_FOUND` | The conversation is not accessible. |
| `425` | 404 | `CHAT_MESSAGE_NOT_FOUND` | The message is not accessible. |
| `426` | 403 | `ACCOUNT_NSFW_MODE_DISABLED` | Enable NSFW mode on the account before changing it for a conversation. |
| `427` | 413 | `UPLOAD_TOO_LARGE` | The image must be at most 2 MiB. |
| `428` | 422 | `UPLOAD_INVALID_IMAGE` | The upload must contain one valid, supported image. |
| `429` | 409 | `UPLOAD_NAME_COLLISION` | No file name is available. Retry the upload in a moment. |
| `430` | 500 | `UPLOAD_STORAGE_FAILED` | The uploaded image could not be saved. |
| `431` | 409 | `CONTINUATION_NOT_SUPPORTED` | Only assistant text messages can be continued. |
| `432` | 409 | `CONTINUATION_REQUIRES_MAIN` | Only the main reply variant can be continued. |
| `433` | 409 | `CONTINUATION_NOT_LATEST` | Only the latest reply can be continued. |
| `434` | 422 | `CONTINUATION_TOO_LARGE` | The continued reply exceeds the message storage limit. |
