from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from redis.asyncio import Redis
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from endless_moe.config import Settings, get_settings
from endless_moe.connectors.mail import create_mailer
from endless_moe.db import create_engine, create_session_factory
from endless_moe.error_pages import banned_page, error_page, not_allowed_page, not_found_page
from endless_moe.errors import Banned, NotAllowed, NotFound
from endless_moe.middleware import CrossOriginProtection, NulRejection, SecurityHeaders
from endless_moe.routers import (
    auth,
    bookmarks,
    comments,
    groups,
    ignores,
    item_actions,
    item_moderation,
    listings,
    messages,
    mod_bans,
    mod_log,
    mod_mail,
    mod_notes,
    mod_reports,
    mod_tags,
    moderators,
    notifications,
    posts,
    preferences,
    previews,
    tags,
    user_settings,
    users,
    utility,
    votes,
)
from endless_moe.templating import STATIC_DIR


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    app.state.engine = create_engine(settings.database_url)
    app.state.session_factory = create_session_factory(app.state.engine)
    app.state.redis = Redis.from_url(settings.redis_url)
    yield
    await app.state.mailer.aclose()
    await app.state.redis.aclose()
    await app.state.engine.dispose()


def create_app(settings: Settings) -> FastAPI:
    """Build the app. API docs and the OpenAPI schema are only served locally."""
    app = FastAPI(
        title="endless-moe",
        lifespan=lifespan,
        docs_url="/api-docs" if settings.is_local else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.is_local else None,
        exception_handlers={
            # covers FastAPI's HTTPException and the 404 and 405 from Starlette's routing
            StarletteHTTPException: error_page,
            NotFound: not_found_page,
            NotAllowed: not_allowed_page,
            # Starlette picks the handler of the most specific class, so Banned beats NotAllowed
            Banned: banned_page,
        },
    )
    app.state.mailer = create_mailer(settings)
    app.add_middleware(CrossOriginProtection)
    app.add_middleware(NulRejection)
    # requests for any host but site_url's get a 400
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[settings.site_host])
    # added last so it's outermost and also covers the other middlewares' rejections
    app.add_middleware(
        SecurityHeaders,
        csp_exempt_paths=[
            path for path in (app.docs_url, app.swagger_ui_oauth2_redirect_url) if path
        ],
    )
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    app.include_router(listings.router)
    app.include_router(posts.router)
    app.include_router(comments.router)
    app.include_router(item_actions.router)
    app.include_router(item_moderation.router)
    app.include_router(groups.router)
    app.include_router(previews.router)
    app.include_router(tags.router)
    app.include_router(users.router)
    app.include_router(mod_log.router)
    app.include_router(mod_notes.router)
    app.include_router(mod_bans.router)
    app.include_router(mod_mail.router)
    app.include_router(mod_reports.router)
    app.include_router(mod_tags.router)
    app.include_router(moderators.router)
    app.include_router(messages.router)
    app.include_router(notifications.router)
    app.include_router(bookmarks.router)
    app.include_router(ignores.router)
    app.include_router(votes.router)
    app.include_router(user_settings.router)
    app.include_router(preferences.router)
    app.include_router(auth.router)
    app.include_router(utility.router)
    return app


app = create_app(get_settings())
