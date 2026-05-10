from __future__ import annotations

import logging

from sqlalchemy import inspect, text

from app.database import engine
from app.models import Product


logger = logging.getLogger(__name__)


def ensure_product_image_columns() -> None:
    """Add nullable product image metadata columns for existing SQLite installs."""
    try:
        inspector = inspect(engine)
        existing_columns = {column["name"] for column in inspector.get_columns(Product.__tablename__)}
        required_columns = ("image_url", "image_blob_name", "image_uploaded_at")

        with engine.begin() as connection:
            for column_name in required_columns:
                if column_name in existing_columns:
                    continue
                column = Product.__table__.columns[column_name]
                column_type = column.type.compile(dialect=engine.dialect)
                connection.execute(
                    text(f"ALTER TABLE {Product.__tablename__} ADD COLUMN {column_name} {column_type}")
                )
                logger.info("Added products.%s column", column_name)
    except Exception:
        logger.exception("Unable to ensure product image metadata columns")
