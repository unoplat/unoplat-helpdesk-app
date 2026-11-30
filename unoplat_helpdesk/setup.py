"""Idempotent setup hooks to create feedback intake prerequisites on install and migrate."""

from __future__ import annotations

import frappe
from frappe.utils import validate_email_address

from unoplat_helpdesk.auth import get_intake_user

TICKET_TYPE_DOCTYPE = "HD Ticket Type"
IDEA_TICKET_TYPE = "Idea"
INTAKE_USER_FIRST_NAME = "Setu Feedback Intake"


def ensure_idea_ticket_type() -> bool:
	"""Create the `Idea` HD Ticket Type if it does not already exist."""
	if not frappe.db.exists("DocType", TICKET_TYPE_DOCTYPE):
		return False

	if frappe.db.exists(TICKET_TYPE_DOCTYPE, IDEA_TICKET_TYPE):
		return False

	doc = frappe.new_doc(TICKET_TYPE_DOCTYPE)
	doc.name = IDEA_TICKET_TYPE
	meta = frappe.get_meta(TICKET_TYPE_DOCTYPE)
	if meta.has_field("is_system"):
		doc.is_system = 0
	if meta.has_field("disabled"):
		doc.disabled = 0
	doc.insert(ignore_permissions=True, ignore_if_duplicate=True)
	return True


def ensure_intake_user() -> bool:
	"""Create the passwordless, zero-role Website User for feedback intake if missing."""
	intake_user = get_intake_user().lower()
	if (
		not intake_user
		or intake_user in ("administrator", "guest")
		or not validate_email_address(intake_user)
	):
		return False

	if frappe.db.exists("User", intake_user):
		return False

	user = frappe.get_doc(
		{
			"doctype": "User",
			"email": intake_user,
			"first_name": INTAKE_USER_FIRST_NAME,
			"enabled": 1,
			"user_type": "Website User",
			"send_welcome_email": 0,
			"allowed_in_mentions": 0,
			"thread_notify": 0,
			"roles": [],
		}
	)
	user.flags.no_welcome_mail = True
	user.insert(ignore_permissions=True, ignore_if_duplicate=True)
	return True


def ensure_prerequisites() -> None:
	"""Idempotently create required Helpdesk feedback intake records if missing."""
	ensure_idea_ticket_type()
	ensure_intake_user()


def after_install() -> None:
	ensure_prerequisites()


def after_migrate() -> None:
	ensure_prerequisites()
