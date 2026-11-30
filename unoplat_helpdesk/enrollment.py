"""Per-site enrollment, 6-digit email verification, disconnect, and stale-site cleanup.

Note: Full H4 enrollment abuse hardening (normalized-email/domain/global caps, etc.) is tracked
separately in Envision as TASK-2026-00262 under TASK-2026-00250.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from typing import Any
from urllib.parse import urlsplit

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, get_datetime, now_datetime, validate_email_address

SITE_DOCTYPE = "Envision Feedback Site"
SUBMISSION_DOCTYPE = "Envision Feedback Submission"

VERIFICATION_TTL_SECONDS = 15 * 60
MAX_VERIFICATION_ATTEMPTS = 5
STALE_PENDING_CLEANUP_HOURS = 24
ORPHAN_ACTIVE_GRACE_DAYS = 7

_SITE_HEX_RE = re.compile(r"^[0-9a-f]{32}$")
_CODE_RE = re.compile(r"^\d{6}$")


def _validate_site_url(raw: object) -> str:
	if not isinstance(raw, str):
		frappe.throw(_("A valid site URL is required."), frappe.ValidationError)
	clean = raw.strip().rstrip("/")
	parsed = urlsplit(clean)
	allow_http = bool(frappe.conf.get("setu_feedback_allow_http_enrollment"))
	allowed_schemes = ("https", "http") if allow_http else ("https",)
	if (
		not clean
		or len(clean) > 255
		or parsed.scheme.lower() not in allowed_schemes
		or not parsed.hostname
		or parsed.username
		or parsed.password
		or parsed.query
		or parsed.fragment
	):
		frappe.throw(_("Site URL must be a valid HTTPS URL."), frappe.ValidationError)
	return clean


def _validate_admin_email(raw: object) -> str:
	if not isinstance(raw, str):
		frappe.throw(_("A valid contact email address is required."), frappe.ValidationError)
	clean = raw.strip().lower()
	if not clean or len(clean) > 254 or not validate_email_address(clean):
		frappe.throw(_("Enter a valid email address."), frappe.ValidationError)
	return clean


def _hash_verification_code(code: str, *, salt: str | None = None) -> str:
	used_salt = salt or secrets.token_hex(16)
	digest = hashlib.sha256(f"{used_salt}:{code}".encode()).hexdigest()
	return f"{used_salt}:{digest}"


def _verify_code_hash(code: str, stored_hash: str | None) -> bool:
	if not stored_hash or ":" not in stored_hash:
		return False
	salt, _expected = stored_hash.split(":", 1)
	candidate = _hash_verification_code(code, salt=salt)
	return hmac.compare_digest(candidate, stored_hash)


def _send_verification_email(recipient: str, code: str) -> None:
	"""Send the 6-digit verification code without including any self-reported site_url."""
	subject = _("Unoplat Feedback Verification Code: {0}").format(code)
	message = (
		"<p>Use this 6-digit verification code to connect your Envision site to Unoplat Support:</p>"
		f'<p style="font-size:24px;font-weight:700;letter-spacing:4px;font-family:monospace;">{code}</p>'
		"<p>This code expires in 15 minutes. If you did not request this connection, you can ignore this email.</p>"
	)
	frappe.sendmail(
		recipients=[recipient],
		subject=subject,
		message=message,
		delayed=False,
	)


def start_enrollment(
	*,
	site_url: str,
	admin_email: str,
	setu_version: str = "",
) -> dict[str, Any]:
	"""Always create a fresh Pending site record and email a 6-digit verification code."""
	clean_url = _validate_site_url(site_url)
	clean_email = _validate_admin_email(admin_email)
	clean_version = (setu_version or "").strip()[:64]

	site_id = secrets.token_hex(16)
	code = f"{secrets.randbelow(1_000_000):06d}"
	code_hash = _hash_verification_code(code)
	expires_on = add_to_date(now_datetime(), seconds=VERIFICATION_TTL_SECONDS, as_datetime=True)

	doc = frappe.get_doc(
		{
			"doctype": SITE_DOCTYPE,
			"site_id": site_id,
			"status": "Pending",
			"site_url": clean_url,
			"pending_email": clean_email,
			"setu_version": clean_version,
			"verification_code_hash": code_hash,
			"verification_expires_on": expires_on,
			"verification_attempts": 0,
		}
	)
	doc.insert(ignore_permissions=True)

	_send_verification_email(clean_email, code)

	return {
		"site_id": site_id,
		"expires_in": VERIFICATION_TTL_SECONDS,
	}


def complete_enrollment(*, site_id: str, code: str) -> dict[str, str]:
	"""Lock the Pending row, verify the 6-digit code, and return the per-site token once."""
	clean_site_id = (site_id or "").strip()
	if not _SITE_HEX_RE.fullmatch(clean_site_id):
		frappe.throw(_("Invalid enrollment site ID."), frappe.ValidationError)

	clean_code = re.sub(r"\s+", "", code or "")
	if not _CODE_RE.fullmatch(clean_code):
		frappe.throw(_("Enter the 6-digit verification code from your email."), frappe.ValidationError)

	row = frappe.db.get_value(
		SITE_DOCTYPE,
		clean_site_id,
		[
			"name",
			"status",
			"pending_email",
			"verification_code_hash",
			"verification_expires_on",
			"verification_attempts",
		],
		as_dict=True,
		for_update=True,
	)

	if not row or row.status != "Pending" or not row.verification_code_hash or not row.pending_email:
		frappe.throw(
			_("Enrollment session is invalid or expired. Start enrollment again."),
			frappe.ValidationError,
		)

	now_dt = now_datetime()
	if not row.verification_expires_on or get_datetime(row.verification_expires_on) < now_dt:
		frappe.db.set_value(
			SITE_DOCTYPE,
			row.name,
			{"verification_code_hash": None},
			update_modified=False,
		)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		frappe.throw(
			_("Verification code has expired. Request a new code to continue."),
			frappe.ValidationError,
		)

	attempts = cint(row.verification_attempts)
	if attempts >= MAX_VERIFICATION_ATTEMPTS:
		frappe.throw(
			_("Too many incorrect verification attempts. Start enrollment again."),
			frappe.ValidationError,
		)

	if not _verify_code_hash(clean_code, row.verification_code_hash):
		new_attempts = attempts + 1
		updates: dict[str, Any] = {"verification_attempts": new_attempts}
		if new_attempts >= MAX_VERIFICATION_ATTEMPTS:
			updates["verification_code_hash"] = None
		frappe.db.set_value(SITE_DOCTYPE, row.name, updates, update_modified=False)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		if new_attempts >= MAX_VERIFICATION_ATTEMPTS:
			frappe.throw(
				_("Too many incorrect verification attempts. Start enrollment again."),
				frappe.ValidationError,
			)
		frappe.throw(_("Incorrect verification code. Please try again."), frappe.ValidationError)

	site_token = secrets.token_urlsafe(32)
	token_hash = hashlib.sha256(site_token.encode("utf-8")).hexdigest()
	verified_email = row.pending_email.strip().lower()

	frappe.db.set_value(
		SITE_DOCTYPE,
		row.name,
		{
			"status": "Active",
			"verified_email": verified_email,
			"pending_email": None,
			"token_hash": token_hash,
			"enrolled_on": now_dt,
			"verification_code_hash": None,
			"verification_expires_on": None,
			"verification_attempts": 0,
		},
		update_modified=True,
	)

	return {
		"site_id": row.name,
		"site_token": site_token,
		"verified_email": verified_email,
	}


def disconnect_site(site: frappe._dict) -> dict[str, str]:
	"""Revoke an authenticated site's token immediately."""
	frappe.db.set_value(
		SITE_DOCTYPE,
		site.name,
		{
			"status": "Revoked",
			"verification_code_hash": None,
			"verification_expires_on": None,
		},
		update_modified=True,
	)
	return {"status": "Revoked"}


def cleanup_stale_sites() -> None:
	"""Daily cleanup: purge expired Pending rows and revoke never-seen orphaned Active sites."""
	now_dt = now_datetime()
	pending_cutoff = add_to_date(now_dt, hours=-STALE_PENDING_CLEANUP_HOURS, as_datetime=True)
	active_cutoff = add_to_date(now_dt, days=-ORPHAN_ACTIVE_GRACE_DAYS, as_datetime=True)

	expired_pending = frappe.get_all(
		SITE_DOCTYPE,
		filters={
			"status": "Pending",
			"verification_expires_on": ["<", pending_cutoff],
		},
		pluck="name",
		limit_page_length=500,
	)
	for site_name in expired_pending:
		if not frappe.db.exists(SUBMISSION_DOCTYPE, {"site": site_name}):
			frappe.delete_doc(SITE_DOCTYPE, site_name, ignore_permissions=True, force=True)

	orphaned_active = frappe.get_all(
		SITE_DOCTYPE,
		filters={
			"status": "Active",
			"last_seen_on": ["is", "not set"],
			"enrolled_on": ["<", active_cutoff],
		},
		pluck="name",
		limit_page_length=500,
	)
	for site_name in orphaned_active:
		frappe.db.set_value(
			SITE_DOCTYPE,
			site_name,
			{"status": "Revoked"},
			update_modified=True,
		)
