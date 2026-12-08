from cursedapi.auth import Policy
from cursedapi.sqlalchemy import SQLAlchemyBackend

from byokchat.api.responses import document_crud_errors
from byokchat.prompt_templates.models import PromptTemplate
from byokchat.prompt_templates.schemas import PromptTemplateCreate, PromptTemplateRead, PromptTemplateUpdate


class PromptTemplatePolicy(Policy):
    def authorize(self, ctx) -> bool:
        return ctx.principal is not None

    async def scope(self, ctx):
        return PromptTemplate.user_id == ctx.principal.id


def register(api):
    templates = api.add_resource(
        "/prompt-templates",
        singular="prompt_template",
        plural="prompt_templates",
        backend=SQLAlchemyBackend(PromptTemplate),
        read_schema=PromptTemplateRead,
        create_schema=PromptTemplateCreate,
        update_schema=PromptTemplateUpdate,
        policy=PromptTemplatePolicy(),
        hide_forbidden=True,
        operations={"list", "get", "create", "update", "delete"},
        partial=True,
        search_fields={"name"},
        sort_fields={"id", "name", "added_at", "updated_at"},
    )
    document_crud_errors(api, templates, bearer=True)

    @templates.hook("before_create")
    async def assign_owner(ctx, values):
        return {**values, "user_id": ctx.principal.id}
