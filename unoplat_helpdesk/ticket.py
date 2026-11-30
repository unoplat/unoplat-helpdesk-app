"""Helpdesk `HD Ticket` creation with Administrator-scoped attribution and email semantics (B1)."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any

import frappe
from frappe import _

FEEDBACK_TAG = "Envision feedback"
FEEDBACK_TYPE_MAP: dict[str, str | None] = {
	"Bug": "Bug",
	"Idea": "Idea",
	"Other": None,
}
MAX_SUBJECT_LENGTH = 140


@contextmanager
def as_administrator():
	"""Temporarily run as Administrator while preserving form_dict and restoring session state.

	`frappe.set_user()` resets `local.form_dict`, `local.session.sid`, `local.session.data`,
	`local.cache`, `local.role_permissions`, `local.new_doc_templates`, `local.user_perms`,
	and Jinja envs, without touching `local.flags` (so `frappe.flags.setu_feedback_site` stays intact).
	"""
	prev_user = frappe.session.user
	if prev_user == "Administrator":
		yield
		return

	prev_form_dict = frappe.local.form_dict
	prev_sid = frappe.local.session.get("sid")
	prev_session_data = frappe.local.session.get("data")

	try:
		frappe.set_user("Administrator")  # nosemgrep: frappe-setuser
		frappe.local.form_dict = prev_form_dict
		yield
	finally:
		# Calling set_user(prev_user) flushes Administrator's cached role_permissions,
		# user_perms, local.cache, new_doc_templates, and Jinja envs cleanly.
		frappe.set_user(prev_user)  # nosemgrep: frappe-setuser
		if prev_sid is not None:
			frappe.local.session.sid = prev_sid
		if prev_session_data is not None:
			frappe.local.session.data = prev_session_data
		frappe.local.form_dict = prev_form_dict


def resolve_ticket_type(feedback_type: str | None) -> str | None:
	"""Map Bug/Idea/Other to an enabled HD Ticket Type, or None to use HD Settings default."""
	mapped = FEEDBACK_TYPE_MAP.get((feedback_type or "").strip())
	if not mapped:
		return None

	filters: dict[str, Any] = {"name": mapped}
	if frappe.get_meta("HD Ticket Type").has_field("disabled"):
		filters["disabled"] = 0

	return mapped if frappe.db.exists("HD Ticket Type", filters) else None


def resolve_hd_customer(hd_customer: str | None) -> str | None:
	"""Return `hd_customer` only if non-empty and the linked HD Customer still exists."""
	if not hd_customer:
		return None
	return hd_customer if frappe.db.exists("HD Customer", hd_customer) else None


def insert_helpdesk_ticket(
	*,
	site: frappe._dict,
	subject: str,
	description_html: str,
	feedback_type: str | None = None,
) -> dict[str, str]:
	"""Insert an HD Ticket + initial Received Communication + Helpdesk tag as Administrator.

	Caller must run inside the same DB transaction as the `Envision Feedback Submission`
	idempotency row and pass already-sanitized `description_html` and plain-text `subject`.
	"""
	clean_subject = (subject or "").strip()[:MAX_SUBJECT_LENGTH]
	if not clean_subject:
		clean_subject = "Envision feedback"

	verified_email = (site.get("verified_email") or "").strip()
	if not verified_email:
		frappe.throw(_("Enrolled site has no verified email."), frappe.ValidationError)

	with as_administrator():
		meta = frappe.get_meta("HD Ticket")
		ticket_data: dict[str, Any] = {
			"doctype": "HD Ticket",
			"subject": clean_subject,
			"raised_by": verified_email,
		}

		if ticket_type := resolve_ticket_type(feedback_type):
			ticket_data["ticket_type"] = ticket_type

		if customer := resolve_hd_customer(site.get("hd_customer")):
			ticket_data["customer"] = customer

		# Non-portal email-ticket semantics on both Helpdesk `main` and `develop`:
		# prevents portal reply templates containing broken /help or /helpdesk links.
		if meta.has_field("source"):
			ticket_data["source"] = "Email"
		if meta.has_field("via_customer_portal"):
			ticket_data["via_customer_portal"] = 0

		# Intentionally omit `description` on insert (mirroring Frappe's InboundMail):
		# if `description` were set here, `HDTicket.after_insert()` would call
		# `create_communication_via_contact()` which hardcodes `c.sender = frappe.session.user`
		# ("Administrator"), breaking timeline sender attribution and card Reply-To.
		ticket = frappe.get_doc(ticket_data)
		ticket.insert(ignore_permissions=True)

		# Insert the initial incoming Communication with the customer's verified_email as
		# sender. `Communication.on_update()` invokes `HDTicket.on_communication_update()`,
		# which populates `ticket.description`, sets `last_customer_response`, and saves.
		comm = frappe.get_doc(
			{
				"doctype": "Communication",
				"communication_type": "Communication",
				"communication_medium": "Email",
				"sent_or_received": "Received",
				"email_status": "Open",
				"subject": ticket.subject,
				"sender": verified_email,
				"content": description_html,
				"status": "Linked",
				"reference_doctype": "HD Ticket",
				"reference_name": ticket.name,
			}
		)
		comm.flags.skip_add_signature = True
		comm.insert(ignore_permissions=True)

		# Must run inside `as_administrator()` because `DocTags.add()` -> `update_tags()`
		# enforces `doc.check_permission("write")`.
		ticket.add_tag(FEEDBACK_TAG)

		return {
			"ticket": str(ticket.name),
			"subject": ticket.subject,
		}
