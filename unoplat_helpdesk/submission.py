"""Atomic primary-key idempotency ledger and rolling 24-hour DB quota enforcement (H3)."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from uuid import UUID

import frappe
from frappe import _
from frappe.database.utils import commit_after_response
from frappe.query_builder.functions import Count
from frappe.utils import add_to_date, cint, now_datetime

SUBMISSION_DOCTYPE = "Envision Feedback Submission"
SITE_DOCTYPE = "Envision Feedback Site"
TICKET_DOCTYPE = "HD Ticket"

SUBMISSION_SAVEPOINT = "envision_feedback_submission"
DEFAULT_SITE_DAILY_LIMIT = 30
DEFAULT_GLOBAL_DAILY_LIMIT = 500
GLOBAL_ALERT_RATIO = 0.8
QUOTA_WINDOW_HOURS = 24
ALLOWED_FEEDBACK_TYPES = frozenset({"Bug", "Idea", "Other"})

_SITE_HEX_RE = re.compile(r"^[0-9a-f]{32}$")
_UUID_CANONICAL_RE = re.compile(
	r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)


class IdempotencyConflictError(frappe.ValidationError):
	"""Raised when an already-committed submission_id is reused with different payload content."""

	http_status_code = 409


@dataclass(frozen=True)
class QuotaSnapshot:
	site_count: int
	site_limit: int
	global_count: int
	global_limit: int

	@property
	def global_near_limit(self) -> bool:
		return self.global_limit > 0 and self.global_count >= int(self.global_limit * GLOBAL_ALERT_RATIO)


def validate_submission_id(raw: object) -> str:
	"""Validate and canonicalize a client submission_id to a 36-char lowercase UUID."""
	if not isinstance(raw, str) or not _UUID_CANONICAL_RE.fullmatch(raw):
		frappe.throw(
			_("submission_id must be a valid 36-character UUID."),
			frappe.ValidationError,
		)
	try:
		return str(UUID(raw))
	except ValueError:
		frappe.throw(
			_("submission_id must be a valid 36-character UUID."),
			frappe.ValidationError,
		)


def validate_feedback_type(raw: object) -> str:
	"""Validate `feedback_type` against the fixed Bug/Idea/Other allowlist."""
	value = raw.strip() if isinstance(raw, str) else ""
	if value not in ALLOWED_FEEDBACK_TYPES:
		frappe.throw(
			_("feedback_type must be one of Bug, Idea, or Other."),
			frappe.ValidationError,
		)
	return value


def make_submission_key(site_name: str, submission_id: str) -> str:
	"""Build the injective 69-character primary key `f"{site}-{submission_id}"`."""
	if not isinstance(site_name, str) or not _SITE_HEX_RE.fullmatch(site_name):
		frappe.throw(
			_("Invalid site identifier for feedback submission."),
			frappe.ValidationError,
		)
	canonical_uuid = validate_submission_id(submission_id)
	return f"{site_name}-{canonical_uuid}"


def compute_payload_hash(feedback_type: str, sanitized_message_html: str) -> str:
	"""Compute a deterministic SHA-256 hex digest of the normalized feedback payload."""
	canonical = json.dumps(
		[feedback_type, sanitized_message_html],
		separators=(",", ":"),
		ensure_ascii=False,
	)
	return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _resolve_site_daily_limit(site: frappe._dict) -> int:
	raw = site.get("daily_limit")
	if raw is None or raw == "":
		return DEFAULT_SITE_DAILY_LIMIT
	return max(0, cint(raw))


def _resolve_global_daily_limit() -> int:
	raw = frappe.conf.get("setu_feedback_global_daily_limit")
	if raw is None or raw == "":
		return DEFAULT_GLOBAL_DAILY_LIMIT
	return max(0, cint(raw))


def _check_daily_quotas(site: frappe._dict, now_dt: datetime) -> QuotaSnapshot:
	"""Enforce rolling 24-hour per-site and global quotas against the DB ledger.

	Called AFTER inserting the in-flight `Envision Feedback Submission` row inside the
	savepoint, so both `COUNT(*)` queries include the current uncommitted submission
	(reject when `count > limit`, never `>=`).
	"""
	cutoff = add_to_date(now_dt, hours=-QUOTA_WINDOW_HOURS, as_datetime=True)
	submission = frappe.qb.DocType(SUBMISSION_DOCTYPE)

	site_limit = _resolve_site_daily_limit(site)
	site_count = cint(
		frappe.qb.from_(submission)
		.select(Count(submission.name))
		.where((submission.site == site.name) & (submission.submitted_on >= cutoff))
		.run()[0][0]
	)
	if site_count > site_limit:
		frappe.throw(
			_("Daily feedback limit reached for this site. Please try again later."),
			frappe.TooManyRequestsError,
		)

	global_limit = _resolve_global_daily_limit()
	global_count = cint(
		frappe.qb.from_(submission)
		.select(Count(submission.name))
		.where(submission.submitted_on >= cutoff)
		.run()[0][0]
	)
	if global_count > global_limit:
		frappe.throw(
			_("Feedback service is temporarily at capacity. Please try again later."),
			frappe.TooManyRequestsError,
		)

	return QuotaSnapshot(
		site_count=site_count,
		site_limit=site_limit,
		global_count=global_count,
		global_limit=global_limit,
	)


def _resolve_duplicate_submission(
	submission_key: str,
	payload_hash: str,
) -> dict[str, str]:
	"""Resolve an existing submission after a PK `DuplicateEntryError`.

	Uses `for_update=True` (InnoDB current read) on BOTH `Envision Feedback Submission`
	and `HD Ticket` so a concurrent retry whose REPEATABLE READ snapshot was frozen
	during `validate_intake_token()` still sees the winning request's newly committed
	submission row and HD Ticket subject.
	"""
	try:
		existing = frappe.db.get_value(
			SUBMISSION_DOCTYPE,
			submission_key,
			["ticket", "payload_hash"],
			as_dict=True,
			for_update=True,
		)
	except frappe.QueryDeadlockError, frappe.QueryTimeoutError:
		frappe.throw(
			_("Feedback submission is temporarily busy. Please retry."),
			frappe.ServiceUnavailableError,
		)

	if not existing or not existing.ticket:
		frappe.throw(
			_("Could not resolve duplicate feedback submission. Please retry."),
			frappe.ServiceUnavailableError,
		)

	if existing.payload_hash and not hmac.compare_digest(existing.payload_hash, payload_hash):
		frappe.throw(
			_("This submission ID was already used for different feedback content."),
			IdempotencyConflictError,
		)

	try:
		ticket_row = frappe.db.get_value(
			TICKET_DOCTYPE,
			existing.ticket,
			["name", "subject"],
			as_dict=True,
			for_update=True,
		)
	except frappe.QueryDeadlockError, frappe.QueryTimeoutError:
		frappe.throw(
			_("Feedback submission is temporarily busy. Please retry."),
			frappe.ServiceUnavailableError,
		)

	if not ticket_row:
		# Agent deleted the HD Ticket after creation (`ignore_links_on_delete`).
		# Return the original ticket ID cleanly without recreating a deleted ticket.
		return {
			"ticket": str(existing.ticket),
			"subject": "",
		}

	return {
		"ticket": str(ticket_row.name),
		"subject": ticket_row.subject or "",
	}


def _schedule_site_touch(
	site_name: str,
	setu_version: str | None,
	seen_at: datetime,
) -> None:
	"""Update `last_seen_on` (and `setu_version`) outside the main ticket transaction."""
	updates: dict[str, object] = {"last_seen_on": seen_at}
	clean_version = (setu_version or "").strip()[:64]
	if clean_version:
		updates["setu_version"] = clean_version

	def _update() -> None:
		frappe.db.set_value(SITE_DOCTYPE, site_name, updates, update_modified=False)

	commit_after_response(_update)


def _notify_global_quota_approaching(global_count: int, global_limit: int) -> None:
	"""Emit at most one ops warning per day when global intake approaches its daily cap."""
	cache_key = f"setu:feedback:global_quota_alert:{now_datetime().strftime('%Y-%m-%d')}"
	try:
		if frappe.cache.get_value(cache_key):
			return
		frappe.cache.set_value(cache_key, 1, expires_in_sec=24 * 60 * 60)
		frappe.logger("unoplat_helpdesk.feedback").warning(
			"Global daily feedback intake approaching limit: %s / %s",
			global_count,
			global_limit,
		)
		frappe.log_error(
			title="Setu feedback intake approaching global daily limit",
			message=f"Rolling 24h feedback submissions reached {global_count} of {global_limit}.",
		)
	except Exception:
		pass


def record_submission_and_create_ticket(
	*,
	site: frappe._dict,
	submission_id: str,
	feedback_type: str,
	sanitized_message_html: str,
	subject: str,
	description_html: str,
	ticket_inserter: Callable[..., dict[str, str]],
	setu_version: str | None = None,
	now_dt: datetime | None = None,
) -> dict[str, str]:
	"""Atomically deduplicate, enforce DB daily quotas, and create one HD Ticket."""
	canonical_uuid = validate_submission_id(submission_id)
	canonical_type = validate_feedback_type(feedback_type)
	submission_key = make_submission_key(site.name, canonical_uuid)
	payload_hash = compute_payload_hash(canonical_type, sanitized_message_html)
	submitted_on = now_dt or now_datetime()

	messages = getattr(frappe.local, "message_log", None)
	kept_messages = len(messages) if messages is not None else 0

	frappe.db.savepoint(SUBMISSION_SAVEPOINT)

	# Step 1: Acquire InnoDB PRIMARY KEY lock before any quota check.
	try:
		frappe.get_doc(
			{
				"doctype": SUBMISSION_DOCTYPE,
				"name": submission_key,
				"site": site.name,
				"submission_id": canonical_uuid,
				"payload_hash": payload_hash,
				"submitted_on": submitted_on,
			}
		).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		frappe.db.rollback(save_point=SUBMISSION_SAVEPOINT)
		if messages is not None:
			del messages[kept_messages:]
		return _resolve_duplicate_submission(submission_key, payload_hash)
	except frappe.QueryDeadlockError:
		# InnoDB has already rolled back the full transaction; savepoint no longer exists.
		if messages is not None:
			del messages[kept_messages:]
		frappe.throw(
			_("Feedback submission is temporarily busy. Please retry."),
			frappe.ServiceUnavailableError,
		)
	except frappe.QueryTimeoutError:
		frappe.db.rollback(save_point=SUBMISSION_SAVEPOINT)
		if messages is not None:
			del messages[kept_messages:]
		frappe.throw(
			_("Feedback submission timed out. Please retry."),
			frappe.ServiceUnavailableError,
		)

	# Step 2: Enforce DB-backed rolling 24h per-site and global daily quotas.
	try:
		quota_state = _check_daily_quotas(site=site, now_dt=submitted_on)
	except Exception:
		frappe.db.rollback(save_point=SUBMISSION_SAVEPOINT)
		raise

	# Step 3: Insert HD Ticket + initial Received Communication + tag (B1), then link ticket.
	try:
		result = ticket_inserter(
			site=site,
			subject=subject,
			description_html=description_html,
			feedback_type=canonical_type,
		)
		frappe.db.set_value(
			SUBMISSION_DOCTYPE,
			submission_key,
			"ticket",
			result["ticket"],
			update_modified=False,
		)
		frappe.db.release_savepoint(SUBMISSION_SAVEPOINT)
	except frappe.QueryDeadlockError:
		if messages is not None:
			del messages[kept_messages:]
		frappe.throw(
			_("Feedback submission is temporarily busy. Please retry."),
			frappe.ServiceUnavailableError,
		)
	except frappe.QueryTimeoutError:
		frappe.db.rollback(save_point=SUBMISSION_SAVEPOINT)
		if messages is not None:
			del messages[kept_messages:]
		frappe.throw(
			_("Feedback submission timed out. Please retry."),
			frappe.ServiceUnavailableError,
		)
	except Exception:
		frappe.db.rollback(save_point=SUBMISSION_SAVEPOINT)
		raise

	# Step 4: Non-blocking post-commit / post-response housekeeping.
	if quota_state.global_near_limit:
		frappe.db.after_commit.add(
			partial(
				_notify_global_quota_approaching,
				quota_state.global_count,
				quota_state.global_limit,
			)
		)
	_schedule_site_touch(site.name, setu_version, submitted_on)

	return result
