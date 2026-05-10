from __future__ import annotations

import logging


def get_export_logger(module_name: str) -> logging.Logger:
    """Return a namespaced logger for CSV export components."""
    return logging.getLogger(f"app.exports.{module_name}")
