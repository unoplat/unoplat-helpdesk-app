app_name = "unoplat_helpdesk"
app_title = "Unoplat Helpdesk"
app_publisher = "Unoplat Technologies Private Limited"
app_description = (
	"Central Helpdesk APIs to consume feedback from customer-hosted Frappe Envision and other Unoplat apps"
)
app_email = "jayghiya@unoplat.io"
app_license = "mit"

required_apps = ["helpdesk"]

# Auto-create prerequisite HD Ticket Type ("Idea") and intake Website User on install/migrate.
after_install = "unoplat_helpdesk.setup.after_install"
after_migrate = [
	"unoplat_helpdesk.setup.after_migrate",
]

# Authenticate per-site feedback tokens on POST /api/method/unoplat_helpdesk.api.{create_ticket,disconnect_site}.
auth_hooks = [
	"unoplat_helpdesk.auth.validate_intake_token",
]

# Allow Helpdesk agents/System Managers to delete spam or test HD Tickets without
# hitting frappe.LinkExistsError, while preserving Envision Feedback Submission rows
# for daily-quota integrity and duplicate-retry protection.
ignore_links_on_delete = [
	"Envision Feedback Submission",
]

# Auto-enroll in Frappe Log Settings with a 90-day default retention window.
default_log_clearing_doctypes = {
	"Envision Feedback Submission": 90,
}

# Daily housekeeping: purge expired Pending enrollments and revoke never-seen Active sites.
scheduler_events = {
	"daily": [
		"unoplat_helpdesk.enrollment.cleanup_stale_sites",
	],
}
