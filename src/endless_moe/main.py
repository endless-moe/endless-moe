from fastapi import FastAPI

from endless_moe.routers import utility

app = FastAPI(title="endless-moe")
app.include_router(utility.router)
