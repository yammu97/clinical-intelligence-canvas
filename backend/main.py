"""
FastAPI application entry point.

Configures CORS, structured logging, and route registration.
"""

import logging
import json
import os
import sys
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.config import LOG_LEVEL
from backend.routers import admin, chat, visual


# ── Structured JSON logging ──

LOG_DIR = Path(__file__).resolve().parent / "data" / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)


# Standard LogRecord fields to exclude from extra capture
_STANDARD_FIELDS = {
    "name", "msg", "args", "created", "relativeCreated", "exc_info",
    "exc_text", "stack_info", "lineno", "funcName", "filename", "module",
    "pathname", "thread", "threadName", "process", "processName",
    "levelname", "levelno", "message", "asctime", "msecs", "taskName",
}


class JSONFormatter(logging.Formatter):
    """Format log records as JSON with extra fields captured."""

    def format(self, record: logging.LogRecord) -> str:
        log_entry = {
            "timestamp": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        # Capture any extra fields passed via logger.info(..., extra={})
        for key, val in record.__dict__.items():
            if key not in _STANDARD_FIELDS and not key.startswith("_"):
                try:
                    json.dumps(val)
                    log_entry[key] = val
                except (TypeError, ValueError):
                    log_entry[key] = str(val)
        return json.dumps(log_entry)


formatter = JSONFormatter()

# Console handler — live monitoring
console_handler = logging.StreamHandler(sys.stdout)
console_handler.setFormatter(formatter)

# File handler — daily rotation, keeps 30 days
file_handler = TimedRotatingFileHandler(
    filename=LOG_DIR / "chat.log",
    when="midnight",
    backupCount=30,
    encoding="utf-8",
)
file_handler.setFormatter(formatter)

logging.basicConfig(
    level=getattr(logging, LOG_LEVEL),
    handlers=[console_handler, file_handler],
)

logger = logging.getLogger(__name__)

# ── App ──

app = FastAPI(
    title="SDTM Chat Agent",
    description="Clinical Trial SDTM Chat Agent with Anthropic Agent Skills",
    version="0.1.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://localhost:5174", "http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(admin.router)
app.include_router(chat.router)
app.include_router(visual.router)


@app.get("/health")
async def health():
    """Health check endpoint."""
    return {"status": "ok"}
