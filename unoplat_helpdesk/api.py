"""Whitelisted central Helpdesk feedback intake endpoints."""

from __future__ import annotations

from typing import Any

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from unoplat_helpdesk import enrollment
from unoplat_helpdesk.auth import require_authenticated_intake_site
from unoplat_helpdesk.sanitize import build_ticket_content
from unoplat_helpdesk.submission import (
	record_submission_and_create_ticket,
	validate_feedback_type,
	validate_submission_id,
)
from unoplat_helpdesk.ticket import insert_helpdesk_ticket


def _require_intake_enabled() -> None:
	if not frappe.conf.get("setu_feedback_intake_enabled") or not frappe.db.exists("DocType", "HD Ticket"):
		frappe.throw(_("Feedback intake is not available."), frappe.DoesNotExistError)


@frappe.whitelist(methods=["POST"], allow_guest=True)  # nosemgrep: guest-whitelisted-method
@rate_limit(limit=10, seconds=3600, ip_based=True)
def start_enrollment(
	site_url: str,
	admin_email: str,
	setu_version: str = "",
) -> dict[str, Any]:
	"""Start one-time customer site enrollment and email a 6-digit verification code."""
	_require_intake_enabled()
	return enrollment.start_enrollment(
		site_url=site_url,
		admin_email=admin_email,
		setu_version=setu_version,
	)


@frappe.whitelist(methods=["POST"], allow_guest=True)  # nosemgrep: guest-whitelisted-method
@rate_limit(limit=20, seconds=3600, ip_based=True)
def complete_enrollment(site_id: str, code: str) -> dict[str, str]:
	"""Verify the 6-digit enrollment code and return the per-site bearer token once."""
	_require_intake_enabled()
	return enrollment.complete_enrollment(site_id=site_id, code=code)


@frappe.whitelist(methods=["POST"])
def create_ticket(
	message_html: str,
	feedback_type: str,
	submission_id: str,
	setu_version: str = "",
	reporter_name: str = "",
	reporter_email: str = "",
) -> dict[str, str]:
	"""Authenticated central feedback intake endpoint (POST only, per-site token via auth_hooks)."""
	_require_intake_enabled()
	site = require_authenticated_intake_site()

	# Validate & sanitize BEFORE opening savepoints or acquiring InnoDB locks.
	canonical_uuid = validate_submission_id(submission_id)
	canonical_type = validate_feedback_type(feedback_type)
	sanitized_message_html, subject, description_html = build_ticket_content(
		site=site,
		message_html=message_html,
		setu_version=setu_version,
		reporter_name=reporter_name,
		reporter_email=reporter_email,
	)

	return record_submission_and_create_ticket(
		site=site,
		submission_id=canonical_uuid,
		feedback_type=canonical_type,
		sanitized_message_html=sanitized_message_html,
		subject=subject,
		description_html=description_html,
		ticket_inserter=insert_helpdesk_ticket,
		setu_version=setu_version,
	)


@frappe.whitelist(methods=["POST"])
def disconnect_site() -> dict[str, str]:
	"""Revoke the calling enrolled site's token immediately."""
	_require_intake_enabled()
	site = require_authenticated_intake_site()
	return enrollment.disconnect_site(site)
