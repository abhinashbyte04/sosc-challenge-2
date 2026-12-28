#!/usr/bin/env python3
"""PR Revise - Stage 1: fetch human review feedback from a GitHub pull request."""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

API_BASE = "https://api.github.com"
USER_AGENT = "pr-revise/1.0"
REQUEST_TIMEOUT = 20
PER_PAGE = 100
MAX_PAGES = 100

PR_URL_RE = re.compile(
    r"^https://(?:www\.)?github\.com/"
    r"([A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)/"
    r"([A-Za-z0-9._-]+)/"
    r"pull/([0-9]+)"
    r"(?:/(?:files|commits|checks))?/?"
    r"(?:[?#]\S*)?$"
)


class PrReviseError(Exception):
    """User-facing error raised while parsing or fetching pull request data."""


def parse_pr_url(url):
    """Validate a GitHub pull request URL and return (owner, repo, pr_number)."""
    if not isinstance(url, str):
        raise PrReviseError(
            "Invalid pull request URL. Expected format: "
            "https://github.com/<owner>/<repo>/pull/<number>"
        )

    candidate = url.strip()
    match = PR_URL_RE.fullmatch(candidate)
    if not match:
        raise PrReviseError(
            f"Invalid pull request URL: {url!r}\n"
            "Expected format: https://github.com/<owner>/<repo>/pull/<number>"
        )

    owner, repo, pr_number_text = match.groups()
    pr_number = int(pr_number_text)
    if pr_number <= 0:
        raise PrReviseError(
            f"Invalid pull request URL: {url!r}\n"
            "The pull request number must be a positive integer."
        )

    return owner, repo, pr_number


def _header_value(headers, name):
    """Read a header value without depending on a specific header container type."""
    if headers is None:
        return None
    try:
        value = headers.get(name)
        if value is not None:
            return value
    except Exception:
        pass
    try:
        wanted = name.lower()
        for key, value in headers.items():
            if str(key).lower() == wanted:
                return value
    except Exception:
        pass
    return None


def _http_error_message(exc):
    """Extract GitHub's JSON error message from an HTTPError, if present."""
    try:
        raw_body = exc.read()
    except Exception:
        return ""

    try:
        if isinstance(raw_body, bytes):
            body = raw_body.decode("utf-8", errors="replace")
        else:
            body = str(raw_body or "")
    except Exception:
        return ""

    if not body.strip():
        return ""

    try:
        payload = json.loads(body)
    except (TypeError, ValueError):
        return body.strip()[:300]

    if isinstance(payload, dict):
        message = payload.get("message")
        if isinstance(message, str):
            return message.strip()
        if message is not None:
            return str(message)
    return ""


def _is_rate_limit_error(exc, message):
    """Return True when a 403 response looks like a GitHub rate-limit error."""
    remaining = _header_value(getattr(exc, "headers", None), "X-RateLimit-Remaining")
    if remaining is not None and str(remaining).strip() == "0":
        return True

    if _header_value(getattr(exc, "headers", None), "Retry-After") is not None:
        return True

    reason = str(getattr(exc, "reason", "") or "")
    combined = f"{message} {reason}".lower()
    return (
        "rate limit" in combined
        or "secondary rate" in combined
        or "abuse detection" in combined
        or "too many requests" in combined
    )


def _http_error_to_pr_revise_error(exc, token_used):
    """Translate an HTTPError into a clear user-facing error."""
    status = getattr(exc, "code", None)
    message = _http_error_message(exc)
    reason = str(getattr(exc, "reason", "") or "")

    if status == 404:
        return PrReviseError(
            "Pull request or repository not found (HTTP 404).\n"
            "Check that the URL is correct and that the repository is public. "
            "For private repositories, set GITHUB_TOKEN to a token with access."
        )

    if status == 403:
        if _is_rate_limit_error(exc, message):
            return PrReviseError(
                "GitHub API rate limit exceeded (HTTP 403).\n"
                "Set the GITHUB_TOKEN environment variable to a GitHub token for a "
                "higher rate limit, or wait a while and try again."
            )
        detail = message or reason or "Access denied"
        hint = (
            "If you are using a token, check that it has permission to read this repository."
            if token_used
            else "If you are hitting the rate limit, set GITHUB_TOKEN and try again."
        )
        return PrReviseError(
            f"GitHub API access forbidden (HTTP 403): {detail}\n{hint}"
        )

    if status == 401:
        return PrReviseError(
            "GitHub authentication failed (HTTP 401).\n"
            "Check that GITHUB_TOKEN is valid, has not expired, and is typed correctly."
        )

    detail = message or reason or "Unknown error"
    return PrReviseError(
        f"GitHub API request failed (HTTP {status}): {detail}"
    )


def api_get(url, token=None):
    """Perform an authenticated (optional) GET request and return decoded JSON."""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    try:
        request = urllib.request.Request(url, headers=headers, method="GET")
    except ValueError as exc:
        raise PrReviseError(f"Could not build GitHub API request: {exc}") from exc

    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        try:
            error = _http_error_to_pr_revise_error(exc, token_used=bool(token))
        finally:
            try:
                exc.close()
            except Exception:
                pass
        raise error from exc
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise PrReviseError(
            f"Network error: could not reach GitHub ({reason}).\n"
            "Check your internet connection and try again."
        ) from exc
    except TimeoutError as exc:
        raise PrReviseError(
            "Network error: the request to GitHub timed out.\n"
            "Check your internet connection and try again."
        ) from exc
    except OSError as exc:
        raise PrReviseError(
            f"Network error while contacting GitHub: {exc}.\n"
            "Check your internet connection and try again."
        ) from exc
    except Exception as exc:
        raise PrReviseError(f"Failed to read response from GitHub: {exc}") from exc

    try:
        if isinstance(raw, bytes):
            text = raw.decode("utf-8")
        else:
            text = str(raw)
        return json.loads(text)
    except (UnicodeDecodeError, ValueError) as exc:
        raise PrReviseError(
            "GitHub API returned a response that was not valid JSON."
        ) from exc


def fetch_paginated(endpoint, token=None):
    """Fetch all pages from a GitHub list endpoint."""
    items = []
    page = 1
    while True:
        url = f"{API_BASE}{endpoint}?per_page={PER_PAGE}&page={page}"
        data = api_get(url, token=token)
        if not isinstance(data, list):
            raise PrReviseError(
                f"Unexpected response from GitHub API for {endpoint}: expected a list."
            )
        items.extend(data)
        if len(data) < PER_PAGE:
            break
        page += 1
        if page > MAX_PAGES:
            break
    return items


def fetch_feedback(owner, repo, pr_number, token=None):
    """Fetch reviews, general comments, and inline review comments for a PR."""
    reviews = fetch_paginated(
        f"/repos/{owner}/{repo}/pulls/{pr_number}/reviews", token=token
    )
    general_comments = fetch_paginated(
        f"/repos/{owner}/{repo}/issues/{pr_number}/comments", token=token
    )
    inline_comments = fetch_paginated(
        f"/repos/{owner}/{repo}/pulls/{pr_number}/comments", token=token
    )
    return reviews, general_comments, inline_comments


def is_bot(user):
    """Return True for automated accounts marked as bots."""
    if not isinstance(user, dict):
        return False

    login = user.get("login")
    if isinstance(login, str) and login.lower().endswith("[bot]"):
        return True

    user_type = user.get("type")
    if isinstance(user_type, str) and user_type.lower() == "bot":
        return True

    return False


def filter_human(items):
    """Keep only items whose author is not an automated bot."""
    human_items = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if is_bot(item.get("user")):
            continue
        human_items.append(item)
    return human_items


def reviewer_name(user):
    """Return a display name for a comment/review author."""
    if isinstance(user, dict):
        login = user.get("login")
        if isinstance(login, str) and login.strip():
            return login.strip()
    return "unknown"


def _format_body(body):
    """Return indented lines for a comment body."""
    if not isinstance(body, str):
        body = ""
    text = body.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ["  (no comment text)"]

    lines = []
    for line in text.split("\n"):
        if line.strip():
            lines.append("  " + line.rstrip())
        else:
            lines.append("")
    return lines


def _inline_line_number(comment):
    """Return the best available line number for an inline comment."""
    for key in ("line", "original_line", "position"):
        value = comment.get(key)
        if value is not None:
            return value
    return "?"


def render_feedback(owner, repo, pr_number, reviews, general_comments, inline_comments):
    """Build the grouped, human-readable output for a pull request."""
    lines = [f"PR Revise: {owner}/{repo} #{pr_number}", ""]

    lines.append("Review Decisions")
    lines.append("-" * len("Review Decisions"))
    if not reviews:
        lines.append("No human review decisions found.")
    else:
        for review in reviews:
            login = reviewer_name(review.get("user"))
            state = review.get("state")
            state_text = str(state).strip() if state else "UNKNOWN"
            lines.append(f"- {login} [{state_text}]")
            lines.extend(_format_body(review.get("body")))
    lines.append("")

    lines.append("General Comments")
    lines.append("-" * len("General Comments"))
    if not general_comments:
        lines.append("No human general comments found.")
    else:
        for comment in general_comments:
            login = reviewer_name(comment.get("user"))
            lines.append(f"- {login}")
            lines.extend(_format_body(comment.get("body")))
    lines.append("")

    lines.append("Inline File Comments")
    lines.append("-" * len("Inline File Comments"))
    if not inline_comments:
        lines.append("No human inline file comments found.")
    else:
        for comment in inline_comments:
            login = reviewer_name(comment.get("user"))
            path = comment.get("path")
            path_text = str(path) if path else "(unknown file)"
            line_number = _inline_line_number(comment)
            lines.append(f"- {path_text}:{line_number} - {login}")
            lines.extend(_format_body(comment.get("body")))

    return "\n".join(lines)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="pr_revise.py",
        description="Fetch and display human review feedback from a GitHub pull request.",
    )
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND", required=True)

    fetch_parser = subparsers.add_parser(
        "fetch",
        help="Fetch human review decisions, general comments, and inline comments.",
        description="Fetch and display human feedback for a GitHub pull request.",
    )
    fetch_parser.add_argument(
        "pr_url",
        metavar="PR-URL",
        help="GitHub pull request URL (e.g. https://github.com/owner/repo/pull/123)",
    )

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command != "fetch":
        parser.print_help()
        return 2

    token = os.environ.get("GITHUB_TOKEN", "").strip() or None

    try:
        owner, repo, pr_number = parse_pr_url(args.pr_url)
        reviews, general_comments, inline_comments = fetch_feedback(
            owner, repo, pr_number, token=token
        )
    except PrReviseError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130

    human_reviews = filter_human(reviews)
    human_general = filter_human(general_comments)
    human_inline = filter_human(inline_comments)

    output = render_feedback(
        owner,
        repo,
        pr_number,
        human_reviews,
        human_general,
        human_inline,
    )
    sys.stdout.write(output + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
