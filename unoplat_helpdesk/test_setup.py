"""Integration tests for `unoplat_helpdesk.setup` install/migrate prerequisite hooks."""

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from unoplat_helpdesk.auth import DEFAULT_INTAKE_USER, get_intake_user
from unoplat_helpdesk.setup import (
	IDEA_TICKET_TYPE,
	TICKET_TYPE_DOCTYPE,
	after_install,
	after_migrate,
	ensure_idea_ticket_type,
	ensure_intake_user,
)


class TestSetupPrerequisites(IntegrationTestCase):
	def tearDown(self) -> None:
		frappe.db.rollback()
		super().tearDown()

	def _has_password(self, user_name: str) -> bool:
		auth_table = frappe.qb.Table("__Auth")
		rows = (
			frappe.qb.from_(auth_table)
			.select(auth_table.name)
			.where(
				(auth_table.doctype == "User")
				& (auth_table.name == user_name)
				& (auth_table.fieldname == "password")
			)
			.run()
		)
		return bool(rows)

	def test_prerequisites_exist_after_install_and_migrate(self):
		expected_user = get_intake_user().lower()
		self.assertTrue(frappe.db.exists(TICKET_TYPE_DOCTYPE, IDEA_TICKET_TYPE))
		self.assertTrue(frappe.db.exists("User", expected_user))

		user = frappe.get_doc("User", expected_user)
		self.assertEqual(user.enabled, 1)
		self.assertEqual(user.user_type, "Website User")
		self.assertEqual(len(user.roles), 0)
		self.assertFalse(user.restrict_ip)
		self.assertFalse(self._has_password(expected_user))

	def test_creates_idea_ticket_type_when_missing_and_is_idempotent(self):
		if frappe.db.exists(TICKET_TYPE_DOCTYPE, IDEA_TICKET_TYPE):
			frappe.delete_doc(TICKET_TYPE_DOCTYPE, IDEA_TICKET_TYPE, ignore_permissions=True, force=True)

		self.assertFalse(frappe.db.exists(TICKET_TYPE_DOCTYPE, IDEA_TICKET_TYPE))
		self.assertTrue(ensure_idea_ticket_type())

		doc = frappe.get_doc(TICKET_TYPE_DOCTYPE, IDEA_TICKET_TYPE)
		self.assertEqual(doc.name, IDEA_TICKET_TYPE)
		if doc.meta.has_field("disabled"):
			self.assertEqual(doc.disabled, 0)
		if doc.meta.has_field("is_system"):
			self.assertEqual(doc.is_system, 0)

		# Running again must be a no-op and preserve existing customizations (e.g. disabled=1).
		if doc.meta.has_field("disabled"):
			doc.db_set("disabled", 1)
		self.assertFalse(ensure_idea_ticket_type())
		if doc.meta.has_field("disabled"):
			self.assertEqual(frappe.db.get_value(TICKET_TYPE_DOCTYPE, IDEA_TICKET_TYPE, "disabled"), 1)

	def test_creates_passwordless_zero_role_website_user_when_missing(self):
		if frappe.db.exists("User", DEFAULT_INTAKE_USER):
			frappe.delete_doc("User", DEFAULT_INTAKE_USER, ignore_permissions=True, force=True)

		self.assertFalse(frappe.db.exists("User", DEFAULT_INTAKE_USER))

		with patch.dict(frappe.conf, {"setu_feedback_intake_user": ""}):
			self.assertTrue(ensure_intake_user())
			self.assertFalse(ensure_intake_user())

		user = frappe.get_doc("User", DEFAULT_INTAKE_USER)
		self.assertEqual(user.name, DEFAULT_INTAKE_USER)
		self.assertEqual(user.email, DEFAULT_INTAKE_USER)
		self.assertEqual(user.enabled, 1)
		self.assertEqual(user.user_type, "Website User")
		self.assertEqual(user.send_welcome_email, 0)
		self.assertEqual(len(user.roles), 0)
		self.assertFalse(user.restrict_ip)
		self.assertFalse(user.reset_password_key)
		self.assertFalse(self._has_password(DEFAULT_INTAKE_USER))

	def test_respects_custom_intake_user_and_skips_invalid_values(self):
		custom_email = "custom-intake-test@unoplat.io"
		if frappe.db.exists("User", custom_email):
			frappe.delete_doc("User", custom_email, ignore_permissions=True, force=True)

		with patch.dict(frappe.conf, {"setu_feedback_intake_user": custom_email}):
			self.assertTrue(ensure_intake_user())
			self.assertTrue(frappe.db.exists("User", custom_email))
			self.assertFalse(ensure_intake_user())

		for invalid_value in ("Administrator", "Guest", "not-an-email"):
			with patch.dict(frappe.conf, {"setu_feedback_intake_user": invalid_value}):
				self.assertFalse(ensure_intake_user())

	def test_after_install_and_after_migrate_hooks_ensure_prerequisites(self):
		if frappe.db.exists(TICKET_TYPE_DOCTYPE, IDEA_TICKET_TYPE):
			frappe.delete_doc(TICKET_TYPE_DOCTYPE, IDEA_TICKET_TYPE, ignore_permissions=True, force=True)
		if frappe.db.exists("User", DEFAULT_INTAKE_USER):
			frappe.delete_doc("User", DEFAULT_INTAKE_USER, ignore_permissions=True, force=True)

		with patch.dict(frappe.conf, {"setu_feedback_intake_user": ""}):
			after_install()
			self.assertTrue(frappe.db.exists(TICKET_TYPE_DOCTYPE, IDEA_TICKET_TYPE))
			self.assertTrue(frappe.db.exists("User", DEFAULT_INTAKE_USER))

			# Re-running after_migrate must succeed idempotently.
			after_migrate()
			self.assertTrue(frappe.db.exists(TICKET_TYPE_DOCTYPE, IDEA_TICKET_TYPE))
			self.assertTrue(frappe.db.exists("User", DEFAULT_INTAKE_USER))
