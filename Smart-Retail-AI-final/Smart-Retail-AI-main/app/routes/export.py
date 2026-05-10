from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy.orm import Session

from app.database import get_db
from app.services.csv_export_service import CsvExportResult, csv_export_service
from app.services.export_logging import get_export_logger


logger = get_export_logger(__name__)
router = APIRouter()


def _export_success_message(table_name: str) -> str:
    return f"{table_name.title()} exported successfully"


def _export_response(result: CsvExportResult) -> dict:
    return {
        "success": True,
        "message": _export_success_message(result.table_name),
        "file_path": result.relative_file_path,
        "record_count": result.record_count,
        "duration_seconds": result.duration_seconds,
    }


def _export_table(
    table_name: str,
    db: Session,
    download: bool = False,
):
    # Temporary public access for Azure Data Factory ETL testing.
    try:
        result = csv_export_service.export_table(db, table_name)
    except ValueError as exc:
        logger.warning("CSV export validation failed for table %s: %s", table_name, exc)
        return JSONResponse({"success": False, "message": str(exc)}, status_code=400)
    except Exception:
        logger.exception("CSV export failed for table %s", table_name)
        return JSONResponse(
            {
                "success": False,
                "message": f"Unable to export {table_name}. Please check server logs.",
            },
            status_code=500,
        )

    if download:
        return FileResponse(
            path=result.file_path,
            media_type="text/csv",
            filename=result.file_path.name,
        )

    return JSONResponse(_export_response(result))


@router.get("/api/v1/export/products")
def export_products(
    download: bool = False,
    db: Session = Depends(get_db),
):
    return _export_table("products", db=db, download=download)


@router.get("/api/v1/export/orders")
def export_orders(
    download: bool = False,
    db: Session = Depends(get_db),
):
    return _export_table("orders", db=db, download=download)


@router.get("/api/v1/export/reviews")
def export_reviews(
    download: bool = False,
    db: Session = Depends(get_db),
):
    return _export_table("reviews", db=db, download=download)
