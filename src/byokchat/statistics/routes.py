from cursedapi.fastapi import ResponseSpec
from cursedapi.sqlalchemy import SQLAlchemyBackend
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select, union

from byokchat.auth.policy import AdminPolicy
from byokchat.api.responses import bearer_errors
from byokchat.bots.models import Bot
from byokchat.conversations.models import Conversation
from byokchat.messages.models import Message
from byokchat.statistics.models import UsageEvent


class StatisticsQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_: int | None = Field(default=None, alias="from", ge=0, le=2**63 - 1)
    to: int | None = Field(default=None, ge=0, le=2**63 - 1)

    @model_validator(mode="after")
    def ordered(self):
        if self.from_ is not None and self.to is not None and self.from_ > self.to:
            raise ValueError("from must not exceed to")
        return self


class PageQuery(StatisticsQuery):
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0, le=2**63 - 1)


class BotPath(BaseModel):
    object_id: int = Field(gt=0, le=2**64 - 1)


class StatisticsTotals(BaseModel):
    bot_created: int = 0
    bot_deleted: int = 0
    conversation_created: int = 0
    conversation_deleted: int = 0
    conversation_imported: int = 0
    message_sent: int = 0
    message_deleted: int = 0
    message_edited: int = 0
    message_regenerated: int = 0
    message_continued: int = 0
    message_imported: int = 0
    generation_succeeded: int = 0
    generation_failed: int = 0


class BotCurrentCounts(BaseModel):
    conversations: int = 0
    messages: int = 0
    variants: int = 0


class CurrentCounts(BotCurrentCounts):
    bots: int


class OverviewStatistics(BaseModel):
    collection_started: int | None
    current: CurrentCounts
    totals: StatisticsTotals


class BotStatistics(BaseModel):
    id: int
    name: str | None
    user_id: int | None
    exists: bool
    current: BotCurrentCounts
    totals: StatisticsTotals


class BotStatisticsPage(BaseModel):
    items: list[BotStatistics]
    limit: int
    offset: int
    total: int


def _events(query):
    statement = select(UsageEvent.event_type, func.sum(UsageEvent.amount)).where(
        UsageEvent.event_type != "collection_started",
    ).group_by(UsageEvent.event_type)
    if query.from_ is not None:
        statement = statement.where(UsageEvent.created_at >= query.from_)
    if query.to is not None:
        statement = statement.where(UsageEvent.created_at <= query.to)
    return statement


def _messages():
    return select(Message.is_current, func.count()).where(Message.kind == "text").group_by(Message.is_current)


async def _bot_statistics(session, rows, query):
    # Restrict every aggregation to the page, keeping the query count independent of its size.
    items = {row.id: {
        "id": row.id, "name": row.name, "user_id": row.user_id, "exists": row.user_id is not None,
        "current": {}, "totals": {},
    } for row in rows}
    if not items:
        return []
    ids = list(items)
    events = _events(query).add_columns(UsageEvent.bot_id).where(
        UsageEvent.bot_id.in_(ids),
    ).group_by(UsageEvent.bot_id)
    for event_type, amount, bot_id in await session.execute(events):
        items[bot_id]["totals"][event_type] = int(amount)

    origin = Conversation.origin_bot_id
    chats = select(origin, func.count()).where(origin.in_(ids)).group_by(origin)
    for bot_id, count in await session.execute(chats):
        items[bot_id]["current"]["conversations"] = count
    messages = select(
        origin, Message.is_current, func.count(),
    ).select_from(Message).join(Conversation, Message.conversation_id == Conversation.id).where(
        origin.in_(ids), Message.kind == "text",
    ).group_by(origin, Message.is_current)
    for bot_id, active, count in await session.execute(messages):
        items[bot_id]["current"]["messages" if active else "variants"] = count
    return list(items.values())


def _bot_index(bot_id=None):
    # A time filter limits activity, not the set of known bots or their live counts.
    live = select(Bot.id)
    history = select(UsageEvent.bot_id).where(UsageEvent.bot_id.is_not(None))
    if bot_id is not None:
        live = live.where(Bot.id == bot_id)
        history = history.where(UsageEvent.bot_id == bot_id)
    return union(live, history).subquery()


def _bot_rows(index):
    return select(index.c.id, Bot.name, Bot.user_id).outerjoin(Bot, Bot.id == index.c.id).order_by(index.c.id)


def register(api):
    common = {
        **bearer_errors(),
        "forbidden": ResponseSpec("FORBIDDEN", "Administrator access is required."),
        "invalid": ResponseSpec("VALIDATION_ERROR", "Invalid statistics parameters."),
    }
    backend = SQLAlchemyBackend(UsageEvent)
    description = (
        "Inclusive Unix-second bounds from and to apply only to historical totals. "
        "Current messages count active text only; variants count inactive text."
    )

    @api.action(
        "GET", "/admin/statistics", policy=AdminPolicy(), backend=backend, query_schema=StatisticsQuery,
        summary="Read global usage statistics", description=description,
        responses={
            "overview": ResponseSpec("SUCCESS", "Global usage statistics.", OverviewStatistics,
                                     response_key="statistics"), **common,
        },
    )
    async def overview(ctx):
        session = ctx.session
        started = await session.scalar(select(func.min(UsageEvent.created_at)).where(
            UsageEvent.event_type == "collection_started",
        ))
        totals = {name: int(amount) for name, amount in await session.execute(_events(ctx.query))}
        current = {
            "bots": await session.scalar(select(func.count()).select_from(Bot)),
            "conversations": await session.scalar(select(func.count()).select_from(Conversation)),
        }
        for active, count in await session.execute(_messages()):
            current["messages" if active else "variants"] = count
        return ctx.respond("overview", data={"collection_started": started, "current": current, "totals": totals})

    @api.action(
        "GET", "/admin/statistics/bots", policy=AdminPolicy(), backend=backend, query_schema=PageQuery,
        summary="Read paginated statistics for existing and deleted bots", description=description,
        responses={
            "list": ResponseSpec("SUCCESS", "Bot statistics ordered by ID.", BotStatisticsPage,
                                 response_key="statistics"), **common,
        },
    )
    async def bot_list(ctx):
        index = _bot_index()
        total = await ctx.session.scalar(select(func.count()).select_from(index))
        rows = await ctx.session.execute(_bot_rows(index).offset(ctx.query.offset).limit(ctx.query.limit))
        items = await _bot_statistics(ctx.session, rows, ctx.query)
        return ctx.respond("list", data={
            "items": items, "limit": ctx.query.limit, "offset": ctx.query.offset, "total": total,
        })

    @api.action(
        "GET", "/admin/statistics/bots/{object_id}", policy=AdminPolicy(), backend=backend,
        path_schema=BotPath, query_schema=StatisticsQuery, summary="Read one bot's statistics", description=description,
        responses={
            "detail": ResponseSpec("SUCCESS", "Statistics for an existing or deleted bot.", BotStatistics,
                                   response_key="statistics"),
            "not_found": ResponseSpec("OBJECT_NOT_FOUND", "Unknown bot."), **common,
        },
    )
    async def bot_detail(ctx):
        bot_id = ctx.path.object_id
        if ctx.session.get_bind().dialect.name == "sqlite" and bot_id > 2**63 - 1:
            return ctx.respond("not_found")
        rows = await ctx.session.execute(_bot_rows(_bot_index(bot_id)))
        items = await _bot_statistics(ctx.session, rows, ctx.query)
        if not items:
            return ctx.respond("not_found")
        return ctx.respond("detail", data=items[0])
