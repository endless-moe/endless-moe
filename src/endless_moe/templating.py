from datetime import UTC, datetime
from pathlib import Path

from fastapi import Request
from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader

from endless_moe.config import get_settings
from endless_moe.lib.invite_codes import format_invite_code
from endless_moe.lib.time import describe_age

PACKAGE_DIR = Path(__file__).parent
STATIC_DIR = PACKAGE_DIR / "static"


def _site(request: Request) -> dict[str, object]:
    # read per render, not at import: settings need the environment, which the CLI may not have
    return {"site_name": get_settings().site_name}


# explicit autoescape: Starlette's default only escapes .html/.htm/.xml by extension
templates = Jinja2Templates(
    env=Environment(loader=FileSystemLoader(PACKAGE_DIR / "templates"), autoescape=True),
    context_processors=[_site],
)


def _age(then: datetime) -> str:
    return describe_age(then, datetime.now(UTC))


templates.env.filters["age"] = _age
templates.env.filters["invite_code"] = format_invite_code
