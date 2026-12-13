from datetime import UTC, datetime
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader

from endless_moe.config import get_settings
from endless_moe.lib.invite_codes import format_invite_code
from endless_moe.lib.time import describe_age
from endless_moe.models.conversation import TEAM_NAME, TEAM_STATE_LABELS
from endless_moe.models.mod_note import MOD_NOTE_LABELS, MOD_NOTE_TEXT_MAX_LENGTH
from endless_moe.models.post import DISTINGUISHED_AS_LABELS
from endless_moe.models.tags import concealing_tags, covers, gate_label, tag_kind
from endless_moe.models.user_preferences import PAGE_WIDTH_LABELS, THEME_LABELS
from endless_moe.preferences.page_width import device_page_width, resolve_page_width
from endless_moe.preferences.theme import THEME_COLORS, THEME_SCHEMES, device_theme, resolve_theme

PACKAGE_DIR = Path(__file__).parent
STATIC_DIR = PACKAGE_DIR / "static"


def _site(request: Request) -> dict[str, object]:
    # read per render, not at import: settings need the environment, which the CLI may not have
    settings = get_settings()
    # an image built without the GIT_COMMIT arg has it set to ""
    return {"site_name": settings.site_name, "git_commit": settings.git_commit or None}


def _theme(request: Request) -> dict[str, object]:
    # a processor, not a dependency: pages rendered without current_viewer (errors) need it too
    return {
        "theme": resolve_theme(request),
        "device_theme": device_theme(request),
        "theme_colors": THEME_COLORS,
        "theme_schemes": THEME_SCHEMES,
        "theme_labels": THEME_LABELS,
    }


def _page_width(request: Request) -> dict[str, object]:
    # a processor for the same reason as _theme
    return {
        "page_width": resolve_page_width(request),
        "device_page_width": device_page_width(request),
        "page_width_labels": PAGE_WIDTH_LABELS,
    }


# explicit autoescape: Starlette's default only escapes .html/.htm/.xml by extension
templates = Jinja2Templates(
    env=Environment(loader=FileSystemLoader(PACKAGE_DIR / "templates"), autoescape=True),
    context_processors=[_site, _theme, _page_width],
)


def _age(then: datetime) -> str:
    return describe_age(then, datetime.now(UTC))


templates.env.filters["age"] = _age
templates.env.filters["invite_code"] = format_invite_code
# the mod note form appears on pages of several routers
templates.env.globals["mod_note_labels"] = MOD_NOTE_LABELS
templates.env.globals["mod_note_text_max_length"] = MOD_NOTE_TEXT_MAX_LENGTH
# the messages and team inbox pages name the moderation team
templates.env.globals["team_name"] = TEAM_NAME
templates.env.globals["team_state_labels"] = TEAM_STATE_LABELS
# distinguished posts and comments show in post pages, listings and moderation pages
templates.env.globals["distinguished_as_labels"] = DISTINGUISHED_AS_LABELS
# tag labels and spoiler/NSFW gates render on post pages, listings and comment partials
templates.env.globals["tag_kind"] = tag_kind
templates.env.globals["concealing_tags"] = concealing_tags
templates.env.globals["covers"] = covers
templates.env.globals["gate_label"] = gate_label
