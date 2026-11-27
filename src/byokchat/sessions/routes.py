from cursedapi.auth import Policy
from cursedapi.filtering import FilterField
from cursedapi.resources import Relation
from cursedapi.sqlalchemy import SQLAlchemyBackend

from byokchat.db.base import unix_now
from byokchat.sessions.models import Session
from byokchat.sessions.schemas import SessionRead
from byokchat.sessions.service import inactivity_cutoff
from byokchat.users.schemas import UserRead


class SessionPolicy(Policy):
    def authorize(self, ctx) -> bool:
        return ctx.principal is not None

    def scope(self, ctx):
        settings = ctx.request.app.state.settings
        cutoff = inactivity_cutoff(unix_now(), settings.session_idle_days)
        active = Session.last_login > cutoff
        return active if ctx.principal.is_admin else active & (Session.user_id == ctx.principal.id)


def register(api):
    api.add_resource(
        "/sessions",
        singular="session",
        plural="sessions",
        backend=SQLAlchemyBackend(Session, relations={"user": "user"}),
        read_schema=SessionRead,
        operations={"list", "get", "delete"},
        bulk={"get", "delete"},
        partial=True,
        policy=SessionPolicy(),
        relations={"user": Relation(UserRead)},
        hide_forbidden=True,
        selectable_fields=True,
        search_fields={"user_id", "user_agent", "time_zone", "language"},
        sort_fields={"id", "user_id", "last_login", "added_at", "updated_at"},
        filter_fields={
            "user_id": FilterField(int, {"==", "IN"}),
            "last_login": FilterField(int, {"==", ">=", "<=", "BETWEEN"}),
            "language": FilterField(str, {"==", "CONTAINS", "IS NULL"}),
        },
    )
