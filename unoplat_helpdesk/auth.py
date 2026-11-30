"""Fail-closed Frappe `auth_hooks` handler for Setu per-site feedback tokens."""

from __future__ import annotations

import hashlib
import hmac
import re

import frappe
from frappe import _
from frappe.utils import get_datetime, now_datetime

SITE_HEADER = "X-Setu-Site"
TOKEN_HEADER = "X-Setu-Token"
METHOD_OVERRIDE_HEADERS = (
	"X-HTTP-Method-Override",
	"X-Method-Override",
	"X-HTTP-Method",
)

DEFAULT_INTAKE_USER = "setu-feedback-intake@unoplat.io"

CENTRAL_API_MODULE = "unoplat_helpdesk.api"
CREATE_TICKET_METHOD = f"{CENTRAL_API_MODULE}.create_ticket"
DISCONNECT_SITE_METHOD = f"{CENTRAL_API_MODULE}.disconnect_site"

# Exact canonical paths only: no trailing slash, no /api/v1/ or /api/v2/ aliases.
ALLOWED_INTAKE_PATHS = frozenset(
	{
		f"/api/method/{CREATE_TICKET_METHOD}",
		f"/api/method/{DISCONNECT_SITE_METHOD}",
	}
)

# Fixed 32-char lowercase hex site_id (128-bit) and 256-bit URL-safe/hex site_token bounds.
_SITE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,256}$")
_DUMMY_SHA256 = "0" * 64


def get_intake_user() -> str:
	return (frappe.conf.get("setu_feedback_intake_user") or DEFAULT_INTAKE_USER).strip()


def validate_intake_token() -> None:
	"""Frappe `auth_hooks` handler for Setu per-site feedback tokens.

	Fast-exits when the intake feature flag is off or neither X-Setu-* header is present.
	Otherwise fails closed on every routing, method, cmd, mixed-credential, or token error.
	"""
	if not frappe.conf.get("setu_feedback_intake_enabled"):
		return

	request = getattr(frappe.local, "request", None)
	if request is None:
		return

	headers = request.headers
	has_site_header = SITE_HEADER in headers
	has_token_header = TOKEN_HEADER in headers
	if not has_site_header and not has_token_header:
		return

	# --- Fail-closed boundary: at least one X-Setu-* header is present ---

	# 1. Strict POST-only check (runs BEFORE reading frappe.session so OPTIONS fails cleanly).
	if request.method != "POST":
		frappe.throw(_("Method not allowed for feedback intake."), frappe.PermissionError)

	if any(h in headers for h in METHOD_OVERRIDE_HEADERS):
		frappe.throw(_("Method override headers are not permitted."), frappe.PermissionError)

	# 2. Mixed-credential rejection.
	# Reject any Authorization header (including malformed/empty values that Frappe's
	# validate_oauth/validate_auth_via_api_keys silently ignore).
	if "Authorization" in headers:
		frappe.throw(
			_("Cannot combine Authorization header with Setu site token."),
			frappe.AuthenticationError,
		)

	# Reject if already authenticated via session cookie or `sid` param.
	# Uses PermissionError (403) rather than AuthenticationError (401) so frappe/app.py
	# does NOT call login_manager.clear_cookies() on a real user's browser session.
	current_user = getattr(getattr(frappe.local, "session", None), "user", None)
	if current_user not in (None, "", "Guest"):
		frappe.throw(
			_("Cannot combine session authentication with Setu site token."),
			frappe.PermissionError,
		)

	# 3. Close frappe/app.py (`elif frappe.form_dict.cmd:`) completely.
	# Check form_dict, query string, and form body (catches empty-body JSON + ?cmd=).
	form_dict = getattr(frappe.local, "form_dict", None)
	if (form_dict is not None and "cmd" in form_dict) or "cmd" in request.args or "cmd" in request.form:
		frappe.throw(_("RPC `cmd` override is not permitted."), frappe.PermissionError)

	# Reject non-object JSON bodies (e.g. JSON arrays placed under form_dict["data"]).
	if request.is_json and request.get_data():
		parsed_json = request.get_json(silent=True)
		if not isinstance(parsed_json, dict):
			frappe.throw(_("JSON body must be an object."), frappe.PermissionError)

	# 4. Exact canonical path check (no trailing slash, no v1/v2 alias, no extra segments).
	if request.path not in ALLOWED_INTAKE_PATHS:
		frappe.throw(_("Endpoint not permitted for Setu site token."), frappe.PermissionError)

	# 5. Header completeness and strict syntax bounds (no partial headers / whitespace).
	site_id = headers.get(SITE_HEADER) or ""
	token = headers.get(TOKEN_HEADER) or ""
	if (
		not has_site_header
		or not has_token_header
		or not _SITE_ID_RE.fullmatch(site_id)
		or not _TOKEN_RE.fullmatch(token)
	):
		frappe.throw(_("Invalid Setu feedback credentials."), frappe.AuthenticationError)

	# 6. Constant-time SHA-256 verification against Active Envision Feedback Site.
	presented_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
	site = frappe.db.get_value(
		"Envision Feedback Site",
		{"site_id": site_id},
		[
			"name",
			"site_id",
			"site_url",
			"verified_email",
			"status",
			"token_hash",
			"previous_token_hash",
			"previous_token_expires_on",
			"hd_customer",
			"daily_limit",
		],
		as_dict=True,
	)

	if not site or site.status != "Active":
		hmac.compare_digest(presented_hash, _DUMMY_SHA256)
		frappe.throw(_("Invalid or inactive Setu feedback site."), frappe.AuthenticationError)

	active_hash = site.token_hash or ""
	token_valid = bool(active_hash) and hmac.compare_digest(presented_hash, active_hash)

	if not token_valid:
		prev_hash = site.previous_token_hash or ""
		prev_expiry = site.previous_token_expires_on
		if (
			prev_hash
			and prev_expiry
			and get_datetime(prev_expiry) > now_datetime()
			and hmac.compare_digest(presented_hash, prev_hash)
		):
			token_valid = True

	if not token_valid:
		frappe.throw(_("Invalid Setu feedback token."), frappe.AuthenticationError)

	# 7. Verify dedicated zero-role Website User intake account.
	intake_user = get_intake_user()
	if not intake_user or intake_user in ("Administrator", "Guest"):
		frappe.throw(_("Feedback intake user is misconfigured."), frappe.AuthenticationError)

	user_info = frappe.db.get_value("User", intake_user, ["enabled", "user_type"], as_dict=True)
	if not user_info or not user_info.enabled or user_info.user_type != "Website User":
		frappe.throw(_("Feedback intake user is unavailable."), frappe.AuthenticationError)

	# 8. Bind intake user while preserving frappe.local.form_dict (wiped by set_user).
	saved_form_dict = frappe.local.form_dict
	frappe.set_user(intake_user)  # nosemgrep: frappe-setuser
	frappe.local.form_dict = saved_form_dict

	# Bind authenticated site record for the endpoint handler.
	frappe.flags.setu_feedback_site = site


def require_authenticated_intake_site() -> frappe._dict:
	"""Belt-and-suspenders guard called at the top of `create_ticket` and `disconnect_site`."""
	site = frappe.flags.get("setu_feedback_site")
	if not site or frappe.session.user != get_intake_user():
		frappe.throw(_("Setu feedback site authentication required."), frappe.AuthenticationError)
	return site
