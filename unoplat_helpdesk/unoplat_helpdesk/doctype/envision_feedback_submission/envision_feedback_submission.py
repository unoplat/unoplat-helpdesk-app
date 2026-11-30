from __future__ import annotations

import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.query_builder import Interval
from frappe.query_builder.functions import Now
from frappe.utils import cint

MIN_RETENTION_DAYS = 7
DEFAULT_RETENTION_DAYS = 90
_SITE_HEX_RE = re.compile(r"^[0-9a-f]{32}$")
_UUID_LOWER_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


class EnvisionFeedbackSubmission(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		payload_hash: DF.Data
		site: DF.Link
		submission_id: DF.Data
		submitted_on: DF.Datetime
		ticket: DF.Link | None
	# end: auto-generated types

	def validate(self) -> None:
		if not self.site or not _SITE_HEX_RE.fullmatch(self.site):
			frappe.throw(
				_("Invalid site identifier for feedback submission."),
				frappe.ValidationError,
			)
		if not self.submission_id or not _UUID_LOWER_RE.fullmatch(self.submission_id):
			frappe.throw(
				_("submission_id must be a canonical lowercase UUID."),
				frappe.ValidationError,
			)
		expected_name = f"{self.site}-{self.submission_id}"
		if self.name != expected_name:
			frappe.throw(
				_("Submission primary key must equal '<site>-<submission_id>'."),
				frappe.ValidationError,
			)
		if not self.payload_hash or not _SHA256_HEX_RE.fullmatch(self.payload_hash):
			frappe.throw(
				_("payload_hash must be a 64-character lowercase SHA-256 hex digest."),
				frappe.ValidationError,
			)

	@staticmethod
	def clear_old_logs(days: int = DEFAULT_RETENTION_DAYS) -> None:
		"""Delete aged submission ledger rows via Frappe's Log Settings.

		Enforces a minimum 7-day floor so misconfigured Log Settings can never
		erase rows inside the active 24-hour quota or short-term retry window.
		"""
		retention_days = max(cint(days), MIN_RETENTION_DAYS)
		table = frappe.qb.DocType("Envision Feedback Submission")
		frappe.db.delete(
			table,
			filters=(table.submitted_on < (Now() - Interval(days=retention_days))),
		)
