"""Ядро приложения: локальная Ollama и обработка документов."""
from .errors import (
    AppError,
    Cancelled,
    OllamaError,
    OllamaUnavailable,
    PipelineError,
    PromptError,
)
from .jobs import run_file_job, run_folder_job, write_report
from .ollama import ModelSet, OllamaClient, OllamaModel
from .pipeline import AnalysisResult, DocumentAnalyzer, PipelineOptions
from .processing import SUPPORTED_EXTENSIONS, DocumentProcessor
from .prompts import PROMPT_NAMES, PROMPT_TITLES, PromptStore
from .tasks import (
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_QUEUED,
    STATUS_RUNNING,
    TERMINAL_STATUSES,
    FileReporter,
    NullReporter,
    Task,
    TaskReporter,
    TaskRunner,
    TaskStore,
)

__all__ = [
    "AppError",
    "AnalysisResult",
    "Cancelled",
    "DocumentAnalyzer",
    "DocumentProcessor",
    "FileReporter",
    "ModelSet",
    "NullReporter",
    "OllamaClient",
    "OllamaError",
    "OllamaModel",
    "OllamaUnavailable",
    "PipelineError",
    "PipelineOptions",
    "PROMPT_NAMES",
    "PROMPT_TITLES",
    "PromptError",
    "PromptStore",
    "STATUS_CANCELLED",
    "STATUS_COMPLETED",
    "STATUS_FAILED",
    "STATUS_QUEUED",
    "STATUS_RUNNING",
    "SUPPORTED_EXTENSIONS",
    "TERMINAL_STATUSES",
    "Task",
    "TaskReporter",
    "TaskRunner",
    "TaskStore",
    "run_file_job",
    "run_folder_job",
    "write_report",
]
