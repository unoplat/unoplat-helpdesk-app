from __future__ import annotations

import re

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

_SITE_HEX_RE = re.compile(r"^[0-9a-f]{32}$")


class EnvisionFeedbackSite(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		daily_limit: DF.Int
		enrolled_on: DF.Datetime | None
		hd_customer: DF.Link | None
		last_seen_on: DF.Datetime | None
		pending_email: DF.Data | None
		previous_token_expires_on: DF.Datetime | None
		previous_token_hash: DF.Data | None
		setu_version: DF.Data | None
		site_id: DF.Data
		site_url: DF.Data | None
		status: DF.Literal["Pending", "Active", "Revoked"]
		token_hash: DF.Data | None
		verification_attempts: DF.Int
		verification_code_hash: DF.Data | None
		verification_expires_on: DF.Datetime | None
		verified_email: DF.Data | None
	# end: auto-generated types

	def validate(self) -> None:
		if not self.site_id or not _SITE_HEX_RE.fullmatch(self.site_id):
			frappe.throw(
				_("Site ID must be a 32-character lowercase hex identifier."),
				frappe.ValidationError,
			)
		if self.daily_limit is not None and cint(self.daily_limit) < 0:
			frappe.throw(_("Daily Limit cannot be negative."), frappe.ValidationError)
		if self.status == "Revoked":
			self.verification_code_hash = None
			self.verification_expires_on = None
