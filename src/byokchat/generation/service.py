import asyncio
import hashlib
import json
import re
import uuid
from dataclasses import dataclass

from sqlalchemy import select, update

from byokchat.analysis.state import invalidate_analysis
from byokchat.api.codes import APP_CODES, APP_CODE_NAMES
from byokchat.conversations.models import Conversation
from byokchat.db.base import unix_now
from byokchat.generation.content_mode import chat_system_prompt
from byokchat.generation.context import ContextError, TokenBudget, build_context, tokenizer_for
from byokchat.generation.memory import fit_memory, prepare_update
from byokchat.generation.models import GenerationRequest
from byokchat.messages.models import Message
from byokchat.providers import client
from byokchat.providers.catalog import effective_settings
from byokchat.generation.settings import BUILTIN_GENERATION_DEFAULTS
from byokchat.providers.models import Provider
from byokchat.service_settings import ServiceSettings
from byokchat.users.preferences import account_generation_preferences
from byokchat.statistics.service import chat_event, generation_result, interrupted as record_interrupted


class GenerationError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class GenerationBusy(GenerationError):
    def __init__(self):
        super().__init__("GENERATION_IN_PROGRESS", "A generation is already in progress in this conversation.")


MAX_TEXT_BYTES = 65535
MAX_MESSAGE_BYTES = 16_777_215
DEFAULT_IMPORTED_OUTPUT_TOKENS = 4096
GENERATE = "generation"
CONTINUE = "continue"
CONTINUATION_TURN = "Continue that reply in the same language and voice."


def fit_text(content: str) -> str:
    return content.encode("utf-8")[:MAX_TEXT_BYTES].decode("utf-8", errors="ignore")


def message_data(message: Message) -> dict:
    return {name: getattr(message, name) for name in (
        "id", "conversation_id", "reply_to_id", "role", "kind", "content",
        "error_code", "is_current", "variant_group_id", "position", "added_at", "updated_at",
    )}


def append_continuation(original: str, addition: str) -> str:
    stripped = addition.strip()
    leading = addition[:len(addition) - len(addition.lstrip())]
    newlines = len(re.findall(r"\r\n|\r|\n", leading))
    if newlines:
        trailing = original[len(original.rstrip()):]
        existing_newlines = len(re.findall(r"\r\n|\r|\n", trailing))
        separator = "\n" * max(0, newlines - existing_newlines)
    elif original and not original[-1].isspace() and stripped[:1] not in ".,!?;:…)]}":
        separator = " "
    else:
        separator = ""
    return original + separator + stripped


@dataclass
class Plan:
    request_id: int
    conversation_id: int
    provider: Provider
    model: str
    options: dict
    budget: TokenBudget
    history: list[dict]
    required_messages: list[dict[str, str]]
    prompt: str
    nsfw_mode: bool
    memory: str
    memory_through_id: int | None
    user_message_id: int | None
    target_id: int | None
    operation: str
    save_replay: bool
    allow_private: bool


@dataclass
class Result:
    data: dict | None
    failure_code: str | None = None
    replay: bool = False
    removed_error_id: int | None = None


async def current_generation(session, conversation_id):
    return await session.scalar(select(GenerationRequest).where(
        GenerationRequest.conversation_id == conversation_id,
        GenerationRequest.active_slot == 1,
    ).with_for_update())


async def ensure_idle(session, conversation_id):
    if await current_generation(session, conversation_id) is not None:
        raise GenerationBusy()


def budgets_and_options(provider, model, incoming, defaults, *, global_defaults=None, fallback_limits=None):
    stored = provider.models.get(model)
    if stored is None or stored.get("available", True) is False:
        raise GenerationError("MODEL_UNAVAILABLE", "The selected model is not available.")
    configuration = effective_settings(stored, provider.response_type, fallback_limits)
    context = configuration.get("context_window")
    max_input = configuration.get("max_input_tokens")
    max_output = configuration.get("max_output_tokens")
    if not all(isinstance(value, int) and value > 0 for value in (context, max_input, max_output)):
        raise GenerationError("MODEL_LIMITS_MISSING", "Configure the model token limits before generating.")
    catalog = (stored.get("catalog") or {}).get("default_parameters", {})
    options = dict(BUILTIN_GENERATION_DEFAULTS)
    for name in ("temperature", "top_p", "max_output_tokens"):
        value = catalog.get(name)
        if type(value) not in (int, float):
            continue
        if (name == "temperature" and 0 <= value <= 2 or name == "top_p" and 0 < value <= 1
                or name == "max_output_tokens" and type(value) is int and 0 < value <= 10_000_000):
            options[name] = value
    for layer in (global_defaults, stored.get("generation_defaults")):
        options.update({k: v for k, v in (layer or {}).items() if v is not None})
    automatic = max_output
    if stored.get("catalog") and stored.get("max_output_tokens") is None:
        automatic = min(max_output, DEFAULT_IMPORTED_OUTPUT_TOKENS)
    options["max_output_tokens"] = min(max_output, options.get("max_output_tokens", automatic))
    for layer in (defaults, incoming):
        options.update({k: v for k, v in (layer or {}).items() if v is not None})
    output = options["max_output_tokens"]
    if output > max_output or output >= context:
        raise GenerationError("OUTPUT_LIMIT_EXCEEDED", "The output limit exceeds the configured model budget.")
    options["max_output_tokens"] = output
    if configuration.get("output_limit_parameter") is not None:
        options["output_limit_parameter"] = configuration["output_limit_parameter"]
    tokenizer = tokenizer_for(model, configuration.get("tokenizer"))
    return TokenBudget(min(max_input, context - output), tokenizer), options


async def locked_conversation(session, conversation_id):
    return await session.get(Conversation, conversation_id, with_for_update=True)


async def latest_message(session, conversation_id):
    return await session.scalar(select(Message).where(
        Message.conversation_id == conversation_id,
        Message.is_current.is_(True),
        Message.kind != "generation_error",
    ).order_by(Message.position.desc(), Message.id.desc()).limit(1))


async def pending_generation_error(session, conversation_id):
    return await session.scalar(select(Message).where(
        Message.conversation_id == conversation_id,
        Message.kind == "generation_error",
    ).order_by(Message.id.desc()).limit(1))


async def previous_result(session, row, fingerprint, operation):
    if row.operation != operation or row.request_hash != fingerprint:
        raise GenerationError("IDEMPOTENCY_CONFLICT", "This key was already used with different parameters.")
    if row.state == "running":
        raise GenerationBusy()
    if operation == CONTINUE:
        if row.state == "failed":
            code = APP_CODE_NAMES.get(row.failure_code, "PROVIDER_REQUEST_FAILED")
            return Result(None, code, replay=True)
        if row.response_message_id is None or row.response_snapshot is None:
            raise GenerationError("GENERATION_RESULT_REMOVED", "The result of this request is no longer available.")
        return Result({"message": row.response_snapshot}, replay=True)
    user_message = await session.get(Message, row.user_message_id) if row.user_message_id else None
    response = await session.get(Message, row.response_message_id) if row.response_message_id else None
    if user_message is None or response is None:
        raise GenerationError("GENERATION_RESULT_REMOVED", "The result of this request is no longer available.")
    failure_code = APP_CODE_NAMES.get(response.error_code, "PROVIDER_REQUEST_FAILED") if row.state == "failed" else None
    return Result({
        "user_message": message_data(user_message), "assistant_message": row.response_snapshot or message_data(response)
    }, failure_code, replay=True, removed_error_id=row.removed_error_id)


async def generation_target(session, conversation_id, target_id, operation):
    target = await session.get(Message, target_id)
    if target is None or target.conversation_id != conversation_id:
        raise GenerationError("CHAT_MESSAGE_NOT_FOUND", "Message not found.")
    if operation == CONTINUE:
        if target.kind == "greeting":
            raise GenerationError("GREETING_IMMUTABLE", APP_CODES["GREETING_IMMUTABLE"][2])
        supported, main, latest = (
            "CONTINUATION_NOT_SUPPORTED", "CONTINUATION_REQUIRES_MAIN", "CONTINUATION_NOT_LATEST"
        )
        valid = target.role == "assistant" and target.kind == "text"
    else:
        supported, main, latest = "REGENERATION_NOT_SUPPORTED", "REGENERATION_REQUIRES_MAIN", "REPLY_NOT_LATEST"
        valid = target.role == "assistant" and target.kind != "greeting"
    if not valid:
        raise GenerationError(supported, APP_CODES[supported][2])
    if target.kind == "generation_error":
        if target.reply_to_id is None:
            raise GenerationError("SOURCE_MESSAGE_DELETED", APP_CODES["SOURCE_MESSAGE_DELETED"][2])
        last = await latest_message(session, conversation_id)
        if last is not None:
            if last.id == target.reply_to_id:
                return target
            if last.role == "assistant" and last.kind == "text" and last.reply_to_id == target.reply_to_id:
                return last
        raise GenerationError(latest, APP_CODES[latest][2])
    if not target.is_current:
        raise GenerationError(main, APP_CODES[main][2])
    last = await latest_message(session, conversation_id)
    if last is None or last.id != target.id:
        raise GenerationError(latest, APP_CODES[latest][2])
    return target


async def start(
    session_factory, settings, identity, conversation_id, payload, key, target_id=None, *,
    operation=GENERATE, save_replay=False,
):
    request_payload = payload.model_dump(mode="json")
    if payload.prompt is None:
        # Preserve retries of requests recorded before the optional prompt was introduced.
        request_payload.pop("prompt", None)
    request_data = {"target": target_id, "payload": request_payload}
    if operation == CONTINUE:
        request_data["operation"] = operation
    # Keep the original fingerprint for existing send and regenerate requests.
    fingerprint = hashlib.sha256(json.dumps(request_data, sort_keys=True).encode()).digest()
    async with session_factory.begin() as session:
        conversation = await locked_conversation(session, conversation_id)
        is_admin = identity.role == "admin"
        if conversation is None or (conversation.user_id != identity.id and not is_admin):
            raise GenerationError("CHAT_CONVERSATION_NOT_FOUND", "Conversation not found.")
        previous = await session.scalar(select(GenerationRequest).where(
            GenerationRequest.conversation_id == conversation_id,
            GenerationRequest.idempotency_key == key,
        ))
        if previous:
            return await previous_result(session, previous, fingerprint, operation)
        await ensure_idle(session, conversation_id)

        provider = await session.get(Provider, payload.provider_id)
        if provider is None or provider.user_id != identity.id:
            raise GenerationError("CHAT_PROVIDER_NOT_FOUND", "Provider not found.")
        incoming = payload.model_dump(
            include={"temperature", "top_p", "max_output_tokens"}, exclude_none=True
        )
        service_settings = await session.get(ServiceSettings, 1)
        global_defaults = service_settings.generation_defaults if service_settings else {}
        fallback_limits = service_settings.fallback_limits if service_settings else {}
        try:
            budget, options = await asyncio.to_thread(
                budgets_and_options, provider, payload.model, incoming,
                conversation.generation_settings_snapshot,
                global_defaults=global_defaults, fallback_limits=fallback_limits,
            )
        except ContextError as error:
            raise GenerationError("TOKENIZER_UNSUPPORTED", str(error)) from None

        memory = conversation.memory
        memory_through_id = conversation.memory_through_id
        user_message = None
        if target_id is None:
            user_message = Message(
                conversation_id=conversation_id, role="user", kind="text", content=payload.content
            )
            session.add(user_message)
            await invalidate_analysis(session, conversation)
            await session.flush()
            last = user_message
        else:
            target = await generation_target(session, conversation_id, target_id, operation)
            target_id = target.id
            if operation == CONTINUE:
                last = target
            else:
                user_message = await session.get(Message, target.reply_to_id) if target.reply_to_id else None
                if user_message is None or user_message.conversation_id != conversation_id:
                    raise GenerationError("SOURCE_MESSAGE_DELETED", "The original user message was deleted.")
                last = user_message
        if memory_through_id is not None and last.position <= memory_through_id:
            memory, memory_through_id = "", None

        required_messages = [{"role": last.role, "content": last.content}]
        if operation == CONTINUE:
            required_messages.append({"role": "user", "content": CONTINUATION_TURN})
        history = await load_history(session, conversation_id, last.position, memory_through_id, budget)
        account_mode, account_prompt, rules = await account_generation_preferences(session, conversation.user_id)
        nsfw_mode = conversation.nsfw_mode and account_mode
        prompt = chat_system_prompt(
            conversation.system_prompt, nsfw_mode, account_prompt, rules,
            continuing=operation == CONTINUE, request_prompt=payload.prompt,
        )
        try:
            await asyncio.to_thread(
                build_context, prompt, "", [], required_messages, budget
            )
        except ContextError as error:
            raise GenerationError("INPUT_CONTEXT_TOO_LARGE", str(error)) from None
        now = unix_now()
        request = GenerationRequest(
            conversation_id=conversation_id, idempotency_key=key, request_hash=fingerprint,
            state="running", operation=operation, user_message_id=user_message.id if user_message else None,
            lease_until=now + settings.generation_lease_seconds,
        )
        session.add(request)
        await session.flush()
        if target_id is None:
            chat_event(session, conversation, "message_sent", message_id=user_message.id,
                       key=request.id, role="user", operation="send")
        return Plan(
            request_id=request.id, conversation_id=conversation_id, provider=provider, model=payload.model,
            options=options, budget=budget, history=history, required_messages=required_messages, prompt=prompt,
            nsfw_mode=nsfw_mode, memory=memory, memory_through_id=memory_through_id,
            user_message_id=request.user_message_id, target_id=target_id, operation=operation,
            save_replay=save_replay, allow_private=is_admin,
        )


async def load_history(session, conversation_id, before, memory_through_id, budget):
    # The history cursor follows the reply's original slot, independently of which
    # saved variant is currently selected.
    base = select(Message.position.label("id"), Message.role, Message.content).where(
        Message.conversation_id == conversation_id, Message.position < before,
        Message.is_current.is_(True), Message.kind != "generation_error",
    )
    if memory_through_id is not None:
        base = base.where(Message.position > memory_through_id)
    recent = []
    cursor = before
    size = 0
    while size <= budget.maximum:
        batch = (await session.execute(base.where(Message.position < cursor).order_by(
            Message.position.desc()
        ).limit(64))).mappings().all()
        if not batch:
            break
        for item in batch:
            recent.append(dict(item))
            size += await asyncio.to_thread(budget.message, item)
            if size > budget.maximum:
                break
        cursor = batch[-1]["id"]
    if size > budget.maximum and recent:
        older = (await session.execute(base.where(Message.position < recent[-1]["id"]).order_by(
            Message.position
        ).limit(64))).mappings().all()
        return [*(dict(item) for item in older), *reversed(recent)]
    return list(reversed(recent))


def prepare_prompt(plan):
    history = [{k: v for k, v in item.items() if k != "id"} for item in plan.history]
    memory = plan.memory
    while True:
        try:
            messages, split = build_context(plan.prompt, memory, history, plan.required_messages, plan.budget)
            return messages, split, history
        except ContextError:
            if not memory:
                raise
            memory = memory[:len(memory) // 2]


async def generate(plan, settings):
    messages, split, history = await asyncio.to_thread(prepare_prompt, plan)
    new_memory = None
    memory_cap = min(settings.memory_max_tokens, plan.options["max_output_tokens"])
    if split > 0:
        entries = [(item["id"], history[index]) for index, item in enumerate(plan.history[:split])]
        prepared = await asyncio.to_thread(prepare_update, plan.memory, entries, plan.budget,
                                           nsfw_mode=plan.nsfw_mode)
        if prepared:
            memory_messages, through_id = prepared
            try:
                summary = await client.generate(
                    plan.provider, plan.model, memory_messages,
                    {**plan.options, "max_output_tokens": memory_cap},
                    allow_private=plan.allow_private, timeout=settings.provider_timeout_seconds,
                )
            except client.ProviderError:
                pass
            else:
                summary = await asyncio.to_thread(fit_memory, summary, memory_cap, plan.budget)
                if summary:
                    try:
                        new_messages, _ = await asyncio.to_thread(
                            build_context, plan.prompt, summary,
                            [msg for item, msg in zip(plan.history, history)
                             if item["id"] > through_id],
                            plan.required_messages, plan.budget,
                        )
                    except ContextError:
                        pass
                    else:
                        new_memory = summary, through_id
                        messages = new_messages
    answer = await client.generate(
        plan.provider, plan.model, messages, plan.options,
        allow_private=plan.allow_private, timeout=settings.provider_timeout_seconds,
    )
    if not answer.strip():
        raise client.ProviderError(code="PROVIDER_EMPTY_RESPONSE")
    return answer, new_memory


async def store_generation_settings(session, conversation, plan, memory):
    conversation.model = plan.model
    current_provider = await session.get(Provider, plan.provider.id, with_for_update=True)
    conversation.provider_id = current_provider.id if current_provider else None
    if memory:
        conversation.memory, conversation.memory_through_id = memory
    elif plan.memory_through_id is None and conversation.memory_through_id is not None:
        conversation.memory, conversation.memory_through_id = "", None


async def finish_continuation(session, row, conversation, plan, content, memory, failure_code):
    target = await session.get(Message, plan.target_id)
    if target is None:
        raise GenerationError("GENERATION_INACTIVE", "The generation is no longer active.")
    if failure_code is None:
        combined = append_continuation(target.content, content)
        if len(combined.encode("utf-8")) > MAX_MESSAGE_BYTES:
            failure_code = "CONTINUATION_TOO_LARGE"
    row.lease_until = None
    if failure_code:
        row.state = "failed"
        row.failure_code = APP_CODES[failure_code][0]
        generation_result(session, conversation, row, "continue", error_code=failure_code, message_id=target.id)
        return Result(None, failure_code)

    # Older send/regenerate requests may still read their result directly from this reply.
    await session.execute(update(GenerationRequest).where(
        GenerationRequest.response_message_id == target.id,
        GenerationRequest.response_snapshot.is_(None),
        GenerationRequest.state == "succeeded",
    ).values(response_snapshot=message_data(target)))
    target.content = combined
    await invalidate_analysis(session, conversation)
    target.updated_at = conversation.updated_at = unix_now()
    await store_generation_settings(session, conversation, plan, memory)
    await session.flush()
    row.state = "succeeded"
    row.response_message_id = target.id
    row.response_snapshot = message_data(target)
    generation_result(session, conversation, row, "continue")
    return Result({"message": row.response_snapshot})


async def save_generation_error(session, row, content, failure_code, *, is_current):
    error = await pending_generation_error(session, row.conversation_id)
    if error is None:
        error = Message(conversation_id=row.conversation_id, role="assistant", kind="generation_error")
        session.add(error)
    else:
        # An earlier retry key may refer to this row, but its result has been superseded.
        await session.execute(update(GenerationRequest).where(
            GenerationRequest.response_message_id == error.id,
            GenerationRequest.state == "failed",
        ).values(response_message_id=None, response_snapshot=None))
    error.reply_to_id = row.user_message_id
    error.content = fit_text(content)
    error.error_code = APP_CODES[failure_code][0]
    error.is_current = is_current
    error.updated_at = unix_now()
    await session.flush()
    row.state = "failed"
    row.response_message_id = error.id
    return error


async def finish(session_factory, plan, content, memory=None, *, failure_code=None):
    async with session_factory.begin() as session:
        conversation = await locked_conversation(session, plan.conversation_id)
        row = await session.get(GenerationRequest, plan.request_id, with_for_update=True)
        if conversation is None or row is None or row.state != "running":
            raise GenerationError("GENERATION_INACTIVE", "The generation is no longer active.")
        if plan.operation == CONTINUE:
            return await finish_continuation(session, row, conversation, plan, content, memory, failure_code)
        operation = "regenerate" if plan.target_id is not None else "send"
        user_message = await session.get(Message, plan.user_message_id)
        replaced = await session.get(Message, plan.target_id) if plan.target_id else None
        if replaced is not None and replaced.kind == "generation_error":
            replaced = None
        row.lease_until = None
        conversation.updated_at = unix_now()
        if failure_code is not None:
            error = await save_generation_error(session, row, content, failure_code, is_current=replaced is None)
            generation_result(session, conversation, row, operation, error_code=failure_code,
                              message_id=error.id)
            return Result({
                "user_message": message_data(user_message), "assistant_message": message_data(error),
            }, failure_code)

        error = await pending_generation_error(session, plan.conversation_id)
        if error is not None:
            row.removed_error_id = error.id
            await session.delete(error)
        if replaced:
            replaced.is_current = False
        response = Message(
            conversation_id=plan.conversation_id, reply_to_id=plan.user_message_id,
            variant_group_id=replaced.position if replaced else None,
            role="assistant", kind="text", content=content,
        )
        session.add(response)
        await invalidate_analysis(session, conversation)
        await session.flush()
        if response.variant_group_id is None:
            response.variant_group_id = response.id
        row.state = "succeeded"
        row.response_message_id = response.id
        await store_generation_settings(session, conversation, plan, memory)
        await session.flush()
        snapshot = message_data(response)
        generation_result(session, conversation, row, operation, message_id=response.id)
        if plan.save_replay:
            row.response_snapshot = snapshot
        return Result(
            {"user_message": message_data(user_message), "assistant_message": snapshot},
            removed_error_id=row.removed_error_id,
        )


async def run(
    session_factory, settings, identity, conversation_id, payload, idempotency_key, target_id=None, *, operation=GENERATE,
):
    key = idempotency_key.encode("utf-8") if idempotency_key else uuid.uuid4().hex.encode()
    if not 1 <= len(key) <= 128:
        raise GenerationError("IDEMPOTENCY_KEY_INVALID", "Idempotency-Key must be at most 128 bytes.")
    plan = await start(
        session_factory, settings, identity, conversation_id, payload, key, target_id,
        operation=operation, save_replay=bool(idempotency_key),
    )
    if isinstance(plan, Result):
        return plan
    try:
        # Finish before the recovery job can release this request's slot.
        async with asyncio.timeout(min(settings.generation_lease_seconds - 5,
                                       2 * settings.provider_timeout_seconds + 5)):
            content, memory = await generate(plan, settings)
    except (client.ProviderError, TimeoutError) as error:
        provider_error = error if isinstance(error, client.ProviderError) else client.ProviderError(code="PROVIDER_TIMEOUT")
        return await finish(
            session_factory, plan, "GENERATION ERROR: " + str(provider_error), failure_code=provider_error.code,
        )
    except asyncio.CancelledError:
        await asyncio.shield(finish(
            session_factory, plan, "GENERATION ERROR: The request was interrupted.",
            failure_code="GENERATION_INTERRUPTED",
        ))
        raise
    return await finish(session_factory, plan, content, memory)


async def recover_abandoned(session_factory):
    async with session_factory() as session:
        candidates = (await session.execute(select(
            GenerationRequest.id, GenerationRequest.conversation_id
        ).where(
            GenerationRequest.state == "running", GenerationRequest.lease_until < unix_now()
        ).order_by(GenerationRequest.lease_until).limit(100))).all()
    for request_id, conversation_id in candidates:
        async with session_factory.begin() as session:
            conversation = await locked_conversation(session, conversation_id)
            row = await session.get(GenerationRequest, request_id, with_for_update=True)
            if conversation is None or row is None or row.state != "running" or row.lease_until >= unix_now():
                continue
            if row.operation == CONTINUE:
                row.failure_code = APP_CODES["GENERATION_INTERRUPTED"][0]
            elif row.user_message_id is not None:
                latest = await latest_message(session, conversation_id)
                await save_generation_error(
                    session, row, "GENERATION ERROR: The request was interrupted.", "GENERATION_INTERRUPTED",
                    is_current=latest is not None and latest.id == row.user_message_id,
                )
            row.state = "failed"
            row.lease_until = None
            await record_interrupted(session, conversation, row, "GENERATION_INTERRUPTED")
            if row.operation != CONTINUE:
                conversation.updated_at = unix_now()
