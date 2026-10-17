from pathlib import Path

from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader

PACKAGE_DIR = Path(__file__).parent
STATIC_DIR = PACKAGE_DIR / "static"

# explicit autoescape: Starlette's default only escapes .html/.htm/.xml by extension
templates = Jinja2Templates(
    env=Environment(loader=FileSystemLoader(PACKAGE_DIR / "templates"), autoescape=True)
)
