# unoplat-helpdesk-app (`unoplat_helpdesk`)

Central Frappe Helpdesk intake APIs to consume feedback from customer-hosted Frappe Envision (`setu`) and other Unoplat apps.

## Endpoints

All endpoints are `POST`-only and return `404` unless `setu_feedback_intake_enabled` is enabled in `site_config.json` and `HD Ticket` exists:

- `/api/method/unoplat_helpdesk.api.start_enrollment` (`allow_guest=True`)
- `/api/method/unoplat_helpdesk.api.complete_enrollment` (`allow_guest=True`)
- `/api/method/unoplat_helpdesk.api.create_ticket` (`X-Setu-Site` + `X-Setu-Token` via `auth_hooks`)
- `/api/method/unoplat_helpdesk.api.disconnect_site` (`X-Setu-Site` + `X-Setu-Token` via `auth_hooks`)

## Production Site Setup (`unoplat-technologies.m.frappe.cloud`)

1. Install `unoplat_helpdesk` on the Helpdesk site (requires `helpdesk`; does **not** require `erpnext`).
   Installing or migrating the app automatically creates these prerequisite records if missing:
   - `HD Ticket Type` named **`Idea`** (alongside default `Bug`).
   - Passwordless, zero-role `Website User` named **`setu-feedback-intake@unoplat.io`** (or the email configured in `setu_feedback_intake_user`; enabled, no `restrict_ip`).
2. Configure `site_config.json`:
   ```json
   {
     "setu_feedback_intake_enabled": 1,
     "setu_feedback_intake_user": "setu-feedback-intake@unoplat.io",
     "setu_feedback_global_daily_limit": 500
   }
   ```
   If Frappe Helpdesk's `"block_endpoints": 1` is enabled, also add all four full canonical paths to `"allowed_custom_endpoints"`:
   ```json
   {
     "allowed_custom_endpoints": [
       "/api/method/unoplat_helpdesk.api.start_enrollment",
       "/api/method/unoplat_helpdesk.api.complete_enrollment",
       "/api/method/unoplat_helpdesk.api.create_ticket",
       "/api/method/unoplat_helpdesk.api.disconnect_site"
     ]
   }
   ```
3. For local HTTP testing only, set `"setu_feedback_allow_http_enrollment": 1` on the Helpdesk site and `"setu_feedback_allow_http_intake": 1` on the customer site.
