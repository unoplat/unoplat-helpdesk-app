"""Strict central HTML sanitization, subject derivation, and reporter context formatting."""

from __future__ import annotations

import html as html_lib
import ipaddress
import re
from urllib.parse import urlsplit

import frappe
import nh3
from bs4 import BeautifulSoup
from frappe import _

MAX_MESSAGE_HTML_BYTES = 64 * 1024
MAX_VISIBLE_CHARS = 3000
MAX_SUBJECT_CHARS = 140
MAX_REPORTER_NAME_CHARS = 120
MAX_REPORTER_EMAIL_CHARS = 254
MAX_SITE_URL_CHARS = 255
MAX_VERSION_CHARS = 64

ALLOWED_HTML_TAGS = frozenset(
	{
		"a",
		"b",
		"blockquote",
		"br",
		"code",
		"del",
		"em",
		"h1",
		"h2",
		"h3",
		"h4",
		"hr",
		"i",
		"img",
		"li",
		"ol",
		"p",
		"pre",
		"s",
		"strong",
		"u",
		"ul",
	}
)

ALLOWED_HTML_ATTRIBUTES: dict[str, set[str]] = {
	"a": {"href", "title"},
	"img": {"src", "alt", "title"},
}

ALLOWED_URL_SCHEMES = frozenset({"https"})

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
_WHITESPACE_RE = re.compile(r"\s+")
_PRIVATE_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
_SUBJECT_BLOCK_TAGS = ("h1", "h2", "h3", "h4", "p", "li", "blockquote", "pre")


def _clean_plain_text(raw: object, *, max_len: int) -> str:
	if not isinstance(raw, str):
		return ""
	cleaned = _CONTROL_CHARS_RE.sub("", raw)
	cleaned = _ZERO_WIDTH_RE.sub("", cleaned)
	cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
	return cleaned[:max_len]


def _is_public_https_url(url: str) -> bool:
	raw = (url or "").strip()
	if not raw:
		return False
	parsed = urlsplit(raw)
	if parsed.scheme.lower() != "https" or not parsed.hostname:
		return False
	if parsed.username or parsed.password:
		return False
	host = parsed.hostname.lower().rstrip(".")
	if not host or host == "localhost" or host.endswith(_PRIVATE_HOST_SUFFIXES):
		return False
	try:
		ip = ipaddress.ip_address(host)
	except ValueError:
		return "." in host
	return ip.is_global


def _strip_private_urls(sanitized_html: str) -> tuple[str, int]:
	"""Remove any private/non-public `<img>` elements and unsafe `<a>` hrefs after `nh3.clean`."""
	if not sanitized_html or ("<img" not in sanitized_html.lower() and "<a" not in sanitized_html.lower()):
		return sanitized_html, 0

	soup = BeautifulSoup(sanitized_html, "html.parser")
	kept_images = 0

	for img in list(soup.find_all("img")):
		src = img.get("src")
		if isinstance(src, str) and _is_public_https_url(src):
			kept_images += 1
		else:
			img.decompose()

	for anchor in list(soup.find_all("a")):
		href = anchor.get("href")
		if not isinstance(href, str) or not _is_public_https_url(href):
			anchor.unwrap()

	return str(soup), kept_images


def _extract_visible_text(sanitized_html: str) -> str:
	if not sanitized_html:
		return ""
	soup = BeautifulSoup(sanitized_html, "html.parser")
	raw_text = soup.get_text(" ")
	cleaned = raw_text.replace("\u00a0", " ")
	cleaned = _ZERO_WIDTH_RE.sub("", cleaned)
	cleaned = _CONTROL_CHARS_RE.sub("", cleaned)
	return _WHITESPACE_RE.sub(" ", cleaned).strip()


def _derive_subject(sanitized_html: str, visible_text: str) -> str:
	"""Derive a concise single-line plain-text subject (<= 140 chars) from the first block."""
	if sanitized_html:
		soup = BeautifulSoup(sanitized_html, "html.parser")
		for br in soup.find_all("br"):
			br.replace_with("\n")
		for block in soup.find_all(_SUBJECT_BLOCK_TAGS):
			first_line = block.get_text(" ").split("\n", 1)[0]
			candidate = _clean_plain_text(first_line, max_len=MAX_SUBJECT_CHARS)
			if candidate:
				return candidate
		for line in soup.get_text(" ").splitlines():
			candidate = _clean_plain_text(line, max_len=MAX_SUBJECT_CHARS)
			if candidate:
				return candidate
	fallback = _clean_plain_text(visible_text, max_len=MAX_SUBJECT_CHARS)
	return fallback or "Envision feedback"


def _build_reporter_footer(
	*,
	site: frappe._dict,
	setu_version: str = "",
	reporter_name: str = "",
	reporter_email: str = "",
) -> str:
	"""Build an HTML-escaped context block; wraps self-reported site URL in `<code>`."""
	clean_name = _clean_plain_text(reporter_name, max_len=MAX_REPORTER_NAME_CHARS)
	clean_email = _clean_plain_text(reporter_email, max_len=MAX_REPORTER_EMAIL_CHARS)
	clean_site_url = _clean_plain_text(site.get("site_url"), max_len=MAX_SITE_URL_CHARS)
	clean_version = _clean_plain_text(setu_version, max_len=MAX_VERSION_CHARS)
	clean_site_id = _clean_plain_text(site.get("site_id") or site.get("name"), max_len=64)

	rows: list[str] = []
	if clean_name or clean_email:
		if clean_name and clean_email and clean_name.lower() != clean_email.lower():
			reporter_val = f"{html_lib.escape(clean_name)} &lt;{html_lib.escape(clean_email)}&gt;"
		else:
			reporter_val = html_lib.escape(clean_email or clean_name)
		rows.append(f"<li><strong>Reporter (unverified):</strong> {reporter_val}</li>")

	if clean_site_url:
		# Wrapped in <code> so HDTicket.on_communication_update's `sanitize_html(..., linkify=True)`
		# does not turn an unverified self-reported URL into a clickable link.
		rows.append(
			f"<li><strong>Site (self-reported):</strong> <code>{html_lib.escape(clean_site_url)}</code></li>"
		)

	if clean_version:
		rows.append(f"<li><strong>Setu version:</strong> <code>{html_lib.escape(clean_version)}</code></li>")

	if clean_site_id:
		rows.append(
			f"<li><strong>Enrolled site ID:</strong> <code>{html_lib.escape(clean_site_id)}</code></li>"
		)

	if not rows:
		return ""
	return "<hr><p><strong>Submission context</strong></p><ul>" + "".join(rows) + "</ul>"


def build_ticket_content(
	*,
	site: frappe._dict,
	message_html: str,
	setu_version: str = "",
	reporter_name: str = "",
	reporter_email: str = "",
) -> tuple[str, str, str]:
	"""Validate & sanitize `message_html`, derive subject, and append escaped context footer.

	Returns `(sanitized_message_html, subject, full_description_html)`.
	"""
	if not isinstance(message_html, str):
		frappe.throw(_("Feedback message is required."), frappe.ValidationError)

	stripped = _CONTROL_CHARS_RE.sub("", message_html).strip()
	if not stripped:
		frappe.throw(_("Feedback message is required."), frappe.ValidationError)

	if len(stripped.encode("utf-8")) > MAX_MESSAGE_HTML_BYTES:
		frappe.throw(_("Feedback message exceeds maximum allowed size."), frappe.ValidationError)

	sanitized = nh3.clean(
		stripped,
		tags=ALLOWED_HTML_TAGS,
		attributes=ALLOWED_HTML_ATTRIBUTES,
		url_schemes=ALLOWED_URL_SCHEMES,
		strip_comments=True,
		link_rel="noopener noreferrer nofollow",
	).strip()

	sanitized, kept_images = _strip_private_urls(sanitized)
	visible_text = _extract_visible_text(sanitized)

	if len(visible_text) > MAX_VISIBLE_CHARS:
		frappe.throw(
			_("Feedback message must be under {0} characters.").format(MAX_VISIBLE_CHARS),
			frappe.ValidationError,
		)

	if not visible_text and kept_images == 0:
		frappe.throw(_("Feedback message is empty after sanitization."), frappe.ValidationError)

	subject = _derive_subject(sanitized, visible_text)
	footer_html = _build_reporter_footer(
		site=site,
		setu_version=setu_version,
		reporter_name=reporter_name,
		reporter_email=reporter_email,
	)
	full_description_html = f"{sanitized}{footer_html}" if footer_html else sanitized
	return sanitized, subject, full_description_html
