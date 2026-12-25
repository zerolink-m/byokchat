from cursedapi.auth import Policy


class AdminPolicy(Policy):
    def authorize(self, ctx):
        return ctx.principal is not None and ctx.principal.role == "admin"
