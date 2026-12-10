"""Layer akses data terstruktur untuk domain E-Surat."""

from .archive_repository import document_response, load_document, store_generated_document
from .history_repository import (
    build_history_filter,
    load_admin_overview,
    load_archive_file_formats,
    load_archive_file_ids,
    load_history_detail,
    load_history_export,
    load_history_page,
)
from .letter_repository import cancel_letter, mark_letter_status, reserve_letter
from .template_repository import (
    activate_custom_template,
    custom_templates_fingerprint,
    delete_custom_template,
    load_custom_template_blob,
    load_custom_templates,
    load_custom_templates_fingerprint,
    load_inactive_custom_templates,
    save_custom_template,
)

__all__ = [
    "activate_custom_template",
    "build_history_filter",
    "cancel_letter",
    "custom_templates_fingerprint",
    "delete_custom_template",
    "document_response",
    "load_admin_overview",
    "load_archive_file_formats",
    "load_archive_file_ids",
    "load_custom_template_blob",
    "load_custom_templates",
    "load_custom_templates_fingerprint",
    "load_document",
    "load_history_detail",
    "load_history_export",
    "load_history_page",
    "load_inactive_custom_templates",
    "mark_letter_status",
    "reserve_letter",
    "save_custom_template",
    "store_generated_document",
]
