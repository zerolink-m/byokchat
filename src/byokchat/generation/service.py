import asyncio
import hashlib
import json
import uuid
from dataclasses import dataclass

from sqlalchemy import select

from byokchat.conversations.models import Conversation
from byokchat.db.base import unix_now
from byokchat.generation.context import ContextError, TokenBudget, build_context, tokenizer_for
from byokchat.generation.memory import fit_memory, prepare_update
from byokchat.generation.models import GenerationRequest
from byokchat.messages.models import Message
from byokchat.providers import client
from byokchat.providers.catalog import effective_settings
from byokchat.providers.models import Provider


class GenerationError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class GenerationBusy(GenerationError):
    def __init__(self):
        super().__init__("CONFLICT", "A generation is already in progress in this conversation.")


MAX_TEXT_BYTES = 65535
DEFAULT_IMPORTED_OUTPUT_TOKENS = 4096


def fit_text(content: str) -> str:
    return content.encode("utf-8")[:MAX_TEXT_BYTES].decode("utf-8", errors="ignore")


def message_data(message: Message) -> dict:
    return {name: getattr(message, name) for name in (
        "id", "conversation_id", "reply_to_id", "role", "kind", "content",
        "is_current", "variant_group_id", "position", "added_at", "updated_at",
    )}


@dataclass
class Plan:
    request_id: int
    conversation_id: int
    provider: Provider
    model: str
    options: dict
    budget: TokenBudget
    history: list[dict]
    prompt: str | None
    memory: str
    memory_through_id: int | None
    user_message_id: int
    replace_id: int | None
    allow_private: bool


@dataclass
class Result:
    data: dict
    failed: bool
    replay: bool = False


async def current_generation(session, conversation_id):
    return await session.scalar(select(GenerationRequest).where(
        GenerationRequest.conversation_id == conversation_id,
        GenerationRequest.active_slot == 1,
    ).with_for_update())


async def ensure_idle(session, conversation_id):
    if await current_generation(session, conversation_id) is not None:
        raise GenerationBusy()


def budgets_and_options(provider, model, incoming, defaults):
    stored = provider.models.get(model)
    if stored is None or stored.get("available", True) is False:
        raise GenerationError("VALIDATION_ERROR", "The selected model is not available.")
    configuration = effective_settings(stored, provider.response_type)
    context = configuration.get("context_window")
    max_input = configuration.get("max_input_tokens")
    max_output = configuration.get("max_output_tokens")
    if not all(isinstance(value, int) and value > 0 for value in (context, max_input, max_output)):
        raise GenerationError("VALIDATION_ERROR", "Configure the model token limits before generating.")
    options = {name: value for name, value in (defaults or {}).items() if value is not None}
    options.update(incoming)
    default_output = max_output
    if stored.get("catalog") and stored.get("max_output_tokens") is None:
        default_output = min(max_output, DEFAULT_IMPORTED_OUTPUT_TOKENS)
    output = options.get("max_output_tokens", default_output)
    if output > max_output or output >= context:
        raise GenerationError("VALIDATION_ERROR", "The output limit exceeds the configured model budget.")
    options["max_output_tokens"] = output
    if configuration.get("output_limit_parameter") is not None:
        options["output_limit_parameter"] = configuration["output_limit_parameter"]
    tokenizer = tokenizer_for(model, configuration.get("tokenizer"))
    return TokenBudget(min(max_input, context - output), tokenizer), options


async def locked_conversation(session, conversation_id):
    return await session.get(Conversation, conversation_id, with_for_update=True)


async def latest_message(session, conversation_id):
    return await session.scalar(select(Message).where(
        Message.conversation_id == conversation_id, Message.is_current.is_(True)
    ).order_by(Message.position.desc(), Message.id.desc()).limit(1))


async def previous_result(session, row, fingerprint):
    if row.request_hash != fingerprint:
        raise GenerationError("IDEMPOTENCY_CONFLICT", "This key was already used with different parameters.")
    if row.state == "running":
        raise GenerationBusy()
    user_message = await session.get(Message, row.user_message_id) if row.user_message_id else None
    response = await session.get(Message, row.response_message_id) if row.response_message_id else None
    if user_message is None or response is None:
        raise GenerationError("IDEMPOTENCY_CONFLICT", "The result of this request is no longer available.")
    return Result({
        "user_message": message_data(user_message), "assistant_message": message_data(response)
    }, row.state == "failed", replay=True)


async def start(session_factory, settings, identity, conversation_id, payload, key, target_id=None):
    fingerprint = hashlib.sha256(json.dumps(
        {"target": target_id, "payload": payload.model_dump(mode="json")},
        sort_keys=True,
    ).encode()).digest()
    async with session_factory.begin() as session:
        conversation = await locked_conversation(session, conversation_id)
        is_admin = identity.role == "admin"
        if conversation is None or (conversation.user_id != identity.id and not is_admin):
            raise GenerationError("OBJECT_NOT_FOUND", "Conversation not found.")
        previous = await session.scalar(select(GenerationRequest).where(
            GenerationRequest.conversation_id == conversation_id,
            GenerationRequest.idempotency_key == key,
        ))
        if previous:
            return await previous_result(session, previous, fingerprint)
        await ensure_idle(session, conversation_id)

        provider = await session.get(Provider, payload.provider_id)
        if provider is None or provider.user_id != identity.id:
            raise GenerationError("OBJECT_NOT_FOUND", "Provider not found.")
        incoming = payload.model_dump(
            include={"temperature", "top_p", "max_output_tokens"}, exclude_none=True
        )
        try:
            budget, options = await asyncio.to_thread(
                budgets_and_options, provider, payload.model, incoming,
                conversation.generation_settings_snapshot,
            )
        except ContextError as error:
            raise GenerationError("VALIDATION_ERROR", str(error)) from None

        replace_id = None
        memory = conversation.memory
        memory_through_id = conversation.memory_through_id
        if target_id is None:
            user_message = Message(
                conversation_id=conversation_id, role="user", kind="text", content=payload.content
            )
            session.add(user_message)
            await session.flush()
        else:
            latest = await latest_message(session, conversation_id)
            if latest is None or latest.id != target_id or latest.role != "assistant" or latest.kind == "greeting":
                raise GenerationError("CONFLICT", "Only the main variant of the latest reply can be regenerated.")
            user_message = await session.get(Message, latest.reply_to_id) if latest.reply_to_id else None
            if user_message is None or user_message.conversation_id != conversation_id:
                raise GenerationError("CONFLICT", "The original user message was deleted.")
            replace_id = latest.id
            if memory_through_id is not None and user_message.position <= memory_through_id:
                memory, memory_through_id = "", None

        last_message = {"role": "user", "content": user_message.content}
        history = await load_history(session, conversation_id, user_message.position, memory_through_id, budget)
        try:
            await asyncio.to_thread(
                build_context, conversation.system_prompt, "", [], last_message, budget
            )
        except ContextError as error:
            raise GenerationError("VALIDATION_ERROR", str(error)) from None
        now = unix_now()
        request = GenerationRequest(
            conversation_id=conversation_id, idempotency_key=key, request_hash=fingerprint,
            state="running", user_message_id=user_message.id, lease_until=now + settings.generation_lease_seconds,
        )
        session.add(request)
        await session.flush()
        return Plan(
            request.id, conversation_id, provider, payload.model, options, budget,
            [*history, {"id": user_message.id, **last_message}], conversation.system_prompt,
            memory, memory_through_id, user_message.id,
            replace_id, is_admin,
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
            messages, split = build_context(plan.prompt, memory, history[:-1], history[-1], plan.budget)
            return memory, messages, split, history
        except ContextError:
            if not memory:
                raise
            memory = memory[:len(memory) // 2]


async def generate(plan, settings):
    memory, messages, split, history = await asyncio.to_thread(prepare_prompt, plan)
    new_memory = None
    memory_cap = min(settings.memory_max_tokens, plan.options["max_output_tokens"])
    if split > 0:
        entries = [(item["id"], history[index]) for index, item in enumerate(plan.history[:split])]
        prepared = await asyncio.to_thread(prepare_update, plan.memory, entries, plan.budget)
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
                            [msg for item, msg in zip(plan.history[:-1], history[:-1])
                             if item["id"] > through_id],
                            history[-1], plan.budget,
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
        raise client.ProviderError("The provider returned an empty response.")
    return answer, new_memory


async def finish(session_factory, plan, content, memory=None, *, failed=False):
    async with session_factory.begin() as session:
        conversation = await locked_conversation(session, plan.conversation_id)
        row = await session.get(GenerationRequest, plan.request_id, with_for_update=True)
        if conversation is None or row is None or row.state != "running":
            raise GenerationError("CONFLICT", "The generation is no longer active.")
        user_message = await session.get(Message, plan.user_message_id)
        replaced = await session.get(Message, plan.replace_id) if plan.replace_id else None
        if replaced:
            if not failed or replaced.kind == "generation_error":
                replaced.is_current = False
        response = Message(
            conversation_id=plan.conversation_id, reply_to_id=plan.user_message_id,
            variant_group_id=replaced.position if replaced else None,
            role="assistant", kind="generation_error" if failed else "text",
            content=fit_text(content) if failed else content,
            is_current=not failed or not replaced or replaced.kind == "generation_error",
        )
        session.add(response)
        await session.flush()
        if response.variant_group_id is None:
            response.variant_group_id = response.id
        row.state = "failed" if failed else "succeeded"
        row.response_message_id = response.id
        row.lease_until = None
        conversation.updated_at = unix_now()
        if not failed:
            conversation.model = plan.model
            current_provider = await session.get(Provider, plan.provider.id, with_for_update=True)
            conversation.provider_id = current_provider.id if current_provider else None
            if memory:
                conversation.memory, conversation.memory_through_id = memory
            elif plan.memory_through_id is None and conversation.memory_through_id is not None:
                conversation.memory, conversation.memory_through_id = "", None
        await session.flush()
        return Result({
            "user_message": message_data(user_message), "assistant_message": message_data(response)
        }, failed)


async def run(session_factory, settings, identity, conversation_id, payload, idempotency_key, target_id=None):
    key = idempotency_key.encode("utf-8") if idempotency_key else uuid.uuid4().hex.encode()
    if not 1 <= len(key) <= 128:
        raise GenerationError("VALIDATION_ERROR", "Idempotency-Key must be at most 128 bytes.")
    plan = await start(session_factory, settings, identity, conversation_id, payload, key, target_id)
    if isinstance(plan, Result):
        return plan
    try:
        # Finish before the recovery job can release this request's slot.
        async with asyncio.timeout(min(settings.generation_lease_seconds - 5,
                                       2 * settings.provider_timeout_seconds + 5)):
            content, memory = await generate(plan, settings)
    except (client.ProviderError, TimeoutError) as error:
        message = str(error) if isinstance(error, client.ProviderError) else "The provider timed out."
        return await finish(session_factory, plan, "GENERATION ERROR: " + message, failed=True)
    except asyncio.CancelledError:
        await asyncio.shield(finish(
            session_factory, plan, "GENERATION ERROR: The request was interrupted.", failed=True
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
            if row.user_message_id is not None:
                latest = await latest_message(session, conversation_id)
                message = Message(
                    conversation_id=conversation_id, reply_to_id=row.user_message_id,
                    variant_group_id=latest.position if latest and latest.reply_to_id == row.user_message_id else None,
                    role="assistant", kind="generation_error",
                    content="GENERATION ERROR: The request was interrupted.",
                    is_current=latest is not None and latest.id == row.user_message_id,
                )
                session.add(message)
                await session.flush()
                if message.variant_group_id is None:
                    message.variant_group_id = message.id
                row.response_message_id = message.id
            row.state = "failed"
            row.lease_until = None
            conversation.updated_at = unix_now()
