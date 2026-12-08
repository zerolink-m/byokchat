from cursedapi import CursedError
from cursedapi.auth import Policy
from cursedapi.fastapi import ResponseSpec
from pydantic import BaseModel, Field

from byokchat.api.responses import application_errors, bearer_errors
from byokchat.generation.schemas import GenerationOptions, SendMessage
from byokchat.generation.service import CONTINUE, GenerationError, run
from byokchat.messages.schemas import MessageRead
from byokchat.providers.client import PROVIDER_CONNECTION_CODES


class Authenticated(Policy):
    def authorize(self, ctx):
        return ctx.principal is not None


class SendBody(BaseModel):
    message: SendMessage


class GenerationData(BaseModel):
    user_message: MessageRead
    assistant_message: MessageRead


class IdempotencyHeader(BaseModel):
    key: str | None = Field(default=None, alias="Idempotency-Key", description="A retry key of up to 128 bytes.")


def path_id(ctx, name):
    try:
        value = int(ctx.path_params[name])
        if 0 < value < 2**64:
            return value
    except ValueError:
        pass
    raise CursedError(ctx.codes.OBJECT_NOT_FOUND)


def register(api):
    @api.map_exception(GenerationError)
    async def map_generation_error(ctx, exc):
        return CursedError(getattr(ctx.codes, exc.code), str(exc))

    async def generate(ctx, payload, target=None):
        state = ctx.request.app.state
        result = await run(
            state.session_factory, state.settings, ctx.principal, path_id(ctx, "parent_id"),
            payload, ctx.request.headers.get("idempotency-key"), target,
        )
        metadata = {"idempotency_replay": True} if result.replay else {}
        if result.removed_error_id is not None:
            metadata["removed_generation_error_id"] = result.removed_error_id
        if result.failure_code:
            return ctx.respond(
                result.failure_code, data=result.data,
                message=result.data["assistant_message"]["content"], metadata=metadata,
            )
        return ctx.respond("generated", data=result.data, metadata=metadata)

    common_errors = {
        **bearer_errors(),
        "invalid_id": ResponseSpec("OBJECT_NOT_FOUND", "Invalid conversation or message identifier."),
        "idempotency_conflict": ResponseSpec("IDEMPOTENCY_CONFLICT", "The key conflicts with a previous request."),
        "invalid_generation": ResponseSpec("VALIDATION_ERROR", "Invalid message, model, token budget or options."),
        **application_errors(
            "GENERATION_IN_PROGRESS", "GENERATION_INACTIVE", "GENERATION_RESULT_REMOVED",
            "MODEL_UNAVAILABLE", "MODEL_LIMITS_MISSING", "OUTPUT_LIMIT_EXCEEDED",
            "INPUT_CONTEXT_TOO_LARGE", "TOKENIZER_UNSUPPORTED", "IDEMPOTENCY_KEY_INVALID",
            "CHAT_CONVERSATION_NOT_FOUND", "CHAT_PROVIDER_NOT_FOUND",
        ),
    }
    provider_errors = (*PROVIDER_CONNECTION_CODES, "PROVIDER_EMPTY_RESPONSE", "PROVIDER_OUTPUT_LIMIT_UNSUPPORTED",
                       "GENERATION_INTERRUPTED")
    generation_errors = {**common_errors, **application_errors(*provider_errors, schema=GenerationData)}
    retry_description = (
        "Reuse the same Idempotency-Key header and body to retrieve an existing result. "
        "On a replay the response includes metadata.idempotency_replay. "
        "Provider failures return the saved user message and the conversation's current generation error. "
        "Further failures update the same error message. A successful response removes it and returns its "
        "ID in metadata.removed_generation_error_id."
    )

    @api.action(
        "POST", "/conversations/{parent_id}/messages",
        policy=Authenticated(), input_schema=SendBody, summary="Send a message",
        description=retry_description,
        responses={
            "generated": ResponseSpec("CREATED", "User message and assistant reply saved.", GenerationData),
            **generation_errors,
        },
    )
    async def send(ctx, payload):
        return await generate(ctx, payload.message)

    @api.action(
        "POST", "/conversations/{parent_id}/messages/{object_id}/regenerate",
        policy=Authenticated(), input_schema=GenerationOptions, summary="Regenerate the main variant of the latest reply",
        description=retry_description,
        responses={
            "generated": ResponseSpec("CREATED", "The original user message and newly saved reply.", GenerationData),
            **generation_errors,
            **application_errors(
                "REGENERATION_REQUIRES_MAIN", "REPLY_NOT_LATEST", "SOURCE_MESSAGE_DELETED",
                "REGENERATION_NOT_SUPPORTED", "CHAT_MESSAGE_NOT_FOUND",
            ),
        },
    )
    async def regenerate(ctx, payload):
        return await generate(ctx, payload, path_id(ctx, "object_id"))

    @api.action(
        "POST", "/conversations/{parent_id}/messages/{object_id}/continue",
        policy=Authenticated(), input_schema=GenerationOptions, header_schema=IdempotencyHeader,
        summary="Continue the main variant of the latest reply",
        description=(
            "Append new text to the latest active assistant text message in place. "
            "Provider errors leave the reply unchanged. Reuse an Idempotency-Key with the same body "
            "to replay the result for that specific continuation."
        ),
        responses={
            "continued": ResponseSpec("EDITED", "The full continued reply.", MessageRead, response_key="message"),
            **common_errors,
            **application_errors(
                *provider_errors, "GREETING_IMMUTABLE", "CHAT_MESSAGE_NOT_FOUND",
                "CONTINUATION_NOT_SUPPORTED", "CONTINUATION_REQUIRES_MAIN",
                "CONTINUATION_NOT_LATEST", "CONTINUATION_TOO_LARGE",
            ),
        },
    )
    async def continue_reply(ctx, payload):
        state = ctx.request.app.state
        result = await run(
            state.session_factory, state.settings, ctx.principal, path_id(ctx, "parent_id"),
            payload, ctx.headers.key, path_id(ctx, "object_id"), operation=CONTINUE,
        )
        metadata = {"idempotency_replay": True} if result.replay else {}
        if result.failure_code:
            return ctx.respond(result.failure_code, metadata=metadata)
        return ctx.respond("continued", data=result.data["message"], metadata=metadata)
