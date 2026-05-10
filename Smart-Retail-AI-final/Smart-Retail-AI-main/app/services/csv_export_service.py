from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from time import perf_counter
from typing import Type

from sqlalchemy.orm import Session

from app.config import settings
from app.models import Order, Product, Review
from app.services.csv_export_utils import write_csv_file
from app.services.export_logging import get_export_logger


logger = get_export_logger(__name__)


@dataclass(frozen=True)
class CsvExportResult:
    table_name: str
    file_path: Path
    record_count: int
    duration_seconds: float

    @property
    def relative_file_path(self) -> str:
        try:
            return self.file_path.relative_to(Path.cwd()).as_posix()
        except ValueError:
            return self.file_path.as_posix()


class CsvExportService:
    EXPORT_SUBDIRECTORIES = ("raw", "staged", "curated")
    TABLE_MODELS: dict[str, Type] = {
        "products": Product,
        "orders": Order,
        "reviews": Review,
    }

    def __init__(self, export_base_dir: str | Path | None = None):
        configured_dir = export_base_dir or getattr(settings, "export_base_dir", "exports")
        self.export_base_dir = Path(configured_dir)
        if not self.export_base_dir.is_absolute():
            self.export_base_dir = Path.cwd() / self.export_base_dir

    def ensure_export_directories(self) -> None:
        for directory_name in self.EXPORT_SUBDIRECTORIES:
            (self.export_base_dir / directory_name).mkdir(parents=True, exist_ok=True)

    def export_table(self, db: Session, table_name: str) -> CsvExportResult:
        normalized_table_name = table_name.strip().lower()
        model = self.TABLE_MODELS.get(normalized_table_name)
        if model is None:
            raise ValueError(f"Unsupported export table: {table_name}")

        started_at = perf_counter()
        self.ensure_export_directories()

        headers = [column.name for column in model.__table__.columns]
        records = self._fetch_records(db, model)
        rows = [
            {column_name: getattr(record, column_name, None) for column_name in headers}
            for record in records
        ]

        file_path = self._raw_file_path(normalized_table_name)
        write_csv_file(file_path=file_path, headers=headers, rows=rows)

        duration_seconds = round(perf_counter() - started_at, 4)
        logger.info(
            "Exported %s records from %s to %s in %.4fs",
            len(rows),
            normalized_table_name,
            file_path,
            duration_seconds,
        )
        return CsvExportResult(
            table_name=normalized_table_name,
            file_path=file_path,
            record_count=len(rows),
            duration_seconds=duration_seconds,
        )

    def _fetch_records(self, db: Session, model: Type) -> list:
        query = db.query(model)
        primary_key = next(iter(model.__table__.primary_key.columns), None)
        if primary_key is not None:
            query = query.order_by(primary_key.asc())
        return query.all()

    def _raw_file_path(self, table_name: str) -> Path:
        timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
        file_path = self.export_base_dir / "raw" / f"{table_name}_{timestamp}.csv"
        if not file_path.exists():
            return file_path

        for suffix in range(1, 1000):
            candidate = self.export_base_dir / "raw" / f"{table_name}_{timestamp}_{suffix}.csv"
            if not candidate.exists():
                return candidate

        raise RuntimeError(f"Unable to create a unique export filename for {table_name}.")


csv_export_service = CsvExportService()
