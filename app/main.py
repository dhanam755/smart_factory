import logging
from typing import Literal

from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.api.v1 import (
    auth,
    boms,
    customers,
    orders,
    products,
    purchases,
    production_runs,
    raw_materials,
    stock,
    suppliers,
    users,
)
from app.db.session import get_db_session

logger = logging.getLogger(__name__)
settings = get_settings()

app = FastAPI(title=settings.app_name)

if settings.cors_allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH"],
        allow_headers=["Authorization", "Content-Type"],
    )

app.include_router(auth.router, prefix="/api/v1/auth", tags=["authentication"])
app.include_router(users.router, prefix="/api/v1/users", tags=["users"])
app.include_router(
    customers.router, prefix="/api/v1/customers", tags=["customers"]
)
app.include_router(products.router, prefix="/api/v1/products", tags=["products"])
app.include_router(orders.router, prefix="/api/v1/orders", tags=["sales orders"])
app.include_router(
    raw_materials.router,
    prefix="/api/v1/raw-materials",
    tags=["raw materials"],
)
app.include_router(
    suppliers.router, prefix="/api/v1/suppliers", tags=["suppliers"]
)
app.include_router(
    purchases.router, prefix="/api/v1/purchases", tags=["purchases"]
)
app.include_router(stock.router, prefix="/api/v1/stock", tags=["stock"])
app.include_router(boms.router, prefix="/api/v1/boms", tags=["BOM"])
app.include_router(
    production_runs.router,
    prefix="/api/v1/production-runs",
    tags=["production"],
)


class HealthResponse(BaseModel):
    status: Literal["ok", "unhealthy"]
    database: Literal["connected", "unavailable"]


@app.get("/health", response_model=HealthResponse)
def health_check(
    session: Session = Depends(get_db_session),
) -> HealthResponse | JSONResponse:
    try:
        session.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logger.exception("Database health check failed")
        return JSONResponse(
            status_code=503,
            content={"status": "unhealthy", "database": "unavailable"},
        )

    return HealthResponse(status="ok", database="connected")
