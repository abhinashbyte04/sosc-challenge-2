#!/usr/bin/env python3
"""PR Revise - fetch GitHub PR feedback and safely inspect a local Git repo."""

import argparse
import json
import os
import pathlib
import re
import subprocess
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


CATEGORY_PATTERNS = (
    (
        "Resolve Merge Conflict",
        (
            r"\bmerge\s+conflicts?\b",
            r"\bconflicts?\b",
            r"\bconflict\s+markers?\b",
            r"\bresolve\s+(?:the\s+|these\s+|any\s+)?conflicts?\b",
            r"\bconflicted\b",
        ),
    ),
    (
        "Rebase Branch",
        (
            r"\brebas(?:e|ed|ing)\b",
            r"\bsync(?:hronize|hronise)?\s+(?:your\s+|the\s+)?branch\b",
            r"\bbring\s+(?:your\s+|the\s+)?branch\s+up\s+to\s+date\b",
            r"\bupdate\s+(?:your\s+|the\s+)?branch\b",
            r"\bmerge\s+(?:the\s+)?(?:branch\s+)?(?:main|master|develop|upstream)\b",
        ),
    ),
    (
        "Add/Update Tests",
        (
            r"\btest(?:s|ed|ing)?\b",
            r"\bunit\s+tests?\b",
            r"\btest\s+(?:coverage|cases?|suite)\b",
            r"\b(?:pytest|unittest|vitest|jest)\b",
        ),
    ),
    (
        "Match Codebase Pattern",
        (
            r"\b(?:match|follow|use|keep|adopt|mirror)\b[^.!?\n]{0,45}"
            r"\b(?:pattern|patterns|convention|conventions|style|codebase|code\s+base|"
            r"existing\s+code|other\s+(?:files|modules|components|handlers|functions|classes|tests))\b",
            r"\b(?:consistent|consistency)\b[^.!?\n]{0,45}"
            r"\b(?:with|naming|style|pattern|codebase|existing|rest)\b",
            r"\b(?:existing|codebase|code\s+base|project|repo(?:sitory)?)\s+"
            r"(?:pattern|patterns|convention|conventions|style)\b",
            r"\bsame\s+(?:pattern|style|approach|way|structure)\s+as\b",
            r"\bnaming\s+conventions?\b",
            r"\bcode\s+style\b",
            r"\bstyle\s+guide\b",
            r"\blike\s+the\s+other\b",
            r"\bmatch\s+the\s+(?:codebase|rest|other|project|existing)\b",
        ),
    ),
)

CLAUSE_BREAK_RE = re.compile(r"[.!?;,\n]")
CONTRAST_WORD_RE = re.compile(
    r"\b(?:but|however|instead|rather|although|though)\b", re.IGNORECASE
)
NEGATION_PREFIX_RE = re.compile(
    r"(?:^|[\s(])(?:"
    r"do\s+not|don['\u2019]t|dont|"
    r"should\s+not|shouldn['\u2019]t|must\s+not|mustn['\u2019]t|"
    r"cannot|can['\u2019]t|"
    r"need\s+not|"
    r"not\s+(?:necessary|required)\s+(?:to|for)|"
    r"not\s+need\s+to|"
    r"not\s+to|"
    r"no\s+need(?:\s+(?:to|for))?|"
    r"does\s+not\s+need(?:\s+to)?|doesn['\u2019]t\s+need(?:\s+to)?|"
    r"avoid|skip|without|never"
    r")"
    r"(?:\s+(?!(?:and|or|but|then|just|also)\b)[A-Za-z0-9_/'.\u2019-]+){0,5}"
    r"\s*$",
    re.IGNORECASE,
)
NEGATION_SUFFIX_RE = re.compile(
    r"^\s*(?:(?:is|are|was|were|will\s+be|would\s+be|should\s+be|can\s+be|"
    r"may\s+be|seems?|looks?)\s+)?(?:"
    r"not\s+(?:needed|necessary|required|expected|wanted)|"
    r"isn['\u2019]t\s+(?:needed|necessary|required)|"
    r"aren['\u2019]t\s+(?:needed|necessary|required)|"
    r"will\s+not\s+be\s+(?:needed|necessary|required)|"
    r"won['\u2019]t\s+be\s+(?:needed|necessary|required)|"
    r"unnecessary|optional|skipped|omitted|ignored|no\s+need"
    r")\b",
    re.IGNORECASE,
)
NO_DIRECT_RE = re.compile(
    r"(?:^|[\s(])no"
    r"(?:\s+(?!(?:and|or|but)\b)[A-Za-z0-9_/'-]+){0,3}"
    r"\s*$",
    re.IGNORECASE,
)
NO_NEEDED_SUFFIX_RE = re.compile(
    r"^\s*(?:(?:is|are|was|were)\s+)?"
    r"(?:needed|necessary|required|expected|wanted|please)\b",
    re.IGNORECASE,
)
DOUBLE_NEGATION_RE = re.compile(
    r"(?:don['\u2019]t|do\s+not|never|cannot|can['\u2019]t|should\s+not|"
    r"shouldn['\u2019]t)\s+(?:skip|avoid|omit|forget|hesitate|fail)\b",
    re.IGNORECASE,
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


def _clause_before(text, index):
    """Return the part of the current clause before index."""
    prefix = text[:index]
    last_break = -1
    for char in ".!?;,\n":
        position = prefix.rfind(char)
        if position > last_break:
            last_break = position
    if last_break != -1:
        prefix = prefix[last_break + 1:]

    contrast_matches = list(CONTRAST_WORD_RE.finditer(prefix))
    if contrast_matches:
        prefix = prefix[contrast_matches[-1].end():]
    return prefix


def _clause_after(text, index):
    """Return the part of the current clause after index."""
    suffix = text[index:]
    break_match = CLAUSE_BREAK_RE.search(suffix)
    if break_match:
        suffix = suffix[:break_match.start()]
    contrast_match = CONTRAST_WORD_RE.search(suffix)
    if contrast_match:
        suffix = suffix[:contrast_match.start()]
    return suffix


def _is_negated_mention(text, start, end, category):
    """Return True when a keyword mention is negated in its local clause."""
    prefix = _clause_before(text, start)
    suffix = _clause_after(text, end)

    if DOUBLE_NEGATION_RE.search(prefix):
        return False

    if NEGATION_PREFIX_RE.search(prefix):
        return True

    if NEGATION_SUFFIX_RE.search(suffix):
        return True

    if NO_DIRECT_RE.search(prefix):
        if category in ("Rebase Branch", "Resolve Merge Conflict"):
            return True
        if NO_NEEDED_SUFFIX_RE.search(suffix):
            return True

    return False


def classify_action(text):
    """Pick a beginner-friendly action category for feedback text."""
    if not isinstance(text, str) or not text.strip():
        return "Update Code/Docs"

    for category, patterns in CATEGORY_PATTERNS:
        for pattern in patterns:
            for match in re.finditer(pattern, text, re.IGNORECASE):
                if not _is_negated_mention(
                    text, match.start(), match.end(), category
                ):
                    return category

    return "Update Code/Docs"


def _single_line(text):
    """Collapse whitespace so a checklist item stays readable on one line."""
    if not isinstance(text, str):
        return ""
    return re.sub(r"\s+", " ", text).strip()


def _checklist_items(reviews, general_comments, inline_comments):
    """Turn every human review and comment into a numbered checklist item."""
    entries = []

    for review in reviews:
        login = reviewer_name(review.get("user"))
        state = review.get("state")
        state_text = str(state).strip() if state else "UNKNOWN"
        raw_body = review.get("body")
        if not isinstance(raw_body, str):
            raw_body = ""
        body = _single_line(raw_body)
        # Skip empty COMMENTED review wrappers so they do not clutter the checklist.
        if state_text.upper() == "COMMENTED" and not raw_body.strip():
            continue
        category = classify_action(body)
        display_text = body or "(no comment text)"
        label = f"{login} (review: {state_text})"
        entries.append((category, label, display_text))

    for comment in general_comments:
        login = reviewer_name(comment.get("user"))
        body = _single_line(comment.get("body"))
        category = classify_action(body)
        display_text = body or "(no comment text)"
        label = f"{login} (general comment)"
        entries.append((category, label, display_text))

    for comment in inline_comments:
        login = reviewer_name(comment.get("user"))
        body = _single_line(comment.get("body"))
        category = classify_action(body)
        display_text = body or "(no comment text)"
        path = comment.get("path")
        path_text = str(path) if path else "(unknown file)"
        line_number = _inline_line_number(comment)
        label = f"{login} ({path_text}:{line_number})"
        entries.append((category, label, display_text))

    checklist = []
    for number, (category, label, display_text) in enumerate(entries, start=1):
        checklist.append(f"[ ] {number}. [{category}] {label} - {display_text}")
    return checklist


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

    lines.append("")
    checklist_heading = "Actionable Correction Checklist & PR Update Guide"
    lines.append(checklist_heading)
    lines.append("=" * len(checklist_heading))
    checklist = _checklist_items(
        reviews=reviews,
        general_comments=general_comments,
        inline_comments=inline_comments,
    )
    if checklist:
        lines.extend(checklist)
    else:
        lines.append("No human feedback items to add to the checklist.")

    lines.append("")
    lines.append("Safe PR Update Reminder")
    lines.append("-" * len("Safe PR Update Reminder"))
    lines.append(
        "Commit your changes to your existing PR branch and push them with:"
    )
    lines.append("  git push origin <your-branch>")
    lines.append(
        "Pushing new commits to your existing branch automatically updates the "
        "open Pull Request."
    )
    lines.append(
        "Do not close the Pull Request or open a duplicate PR to submit your updates."
    )

    return "\n".join(lines)


def _run_git(args, cwd=None):
    """Run a read-only Git command and return its CompletedProcess."""
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    try:
        return subprocess.run(
            ["git"] + list(args),
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            check=False,
        )
    except FileNotFoundError as exc:
        raise PrReviseError(
            "Git is not installed or not available on your PATH.\n"
            "Install Git and make sure the 'git' command works, then try again."
        ) from exc
    except OSError as exc:
        raise PrReviseError(f"Could not run Git: {exc}") from exc


def resolve_git_repository():
    """Return (repo_root, absolute_git_dir) for the current directory."""
    top_result = _run_git(["rev-parse", "--show-toplevel"])
    if top_result.returncode != 0:
        error_text = (top_result.stderr or "").strip()
        if "not a git repository" in error_text.lower():
            raise PrReviseError(
                "This folder is not inside a Git repository.\n"
                "Change into your cloned repository folder (for example with 'cd') "
                "and run 'python3 pr_revise.py check' again."
            )
        raise PrReviseError(
            "Could not inspect the local Git repository.\n"
            f"Git said: {error_text or 'git rev-parse --show-toplevel failed'}"
        )

    repo_root = top_result.stdout.strip()
    if not repo_root:
        raise PrReviseError(
            "Could not determine the Git repository root. "
            "Make sure you are inside a valid Git working tree."
        )
    repo_root = os.path.abspath(repo_root)

    git_dir_result = _run_git(["rev-parse", "--git-dir"], cwd=repo_root)
    if git_dir_result.returncode != 0:
        error_text = (git_dir_result.stderr or "").strip()
        raise PrReviseError(
            "Could not determine the Git directory for this repository.\n"
            f"Git said: {error_text or 'git rev-parse --git-dir failed'}"
        )

    git_dir_raw = git_dir_result.stdout.strip()
    if not git_dir_raw:
        raise PrReviseError("Git returned an empty path for --git-dir.")
    if os.path.isabs(git_dir_raw):
        git_dir = os.path.normpath(git_dir_raw)
    else:
        git_dir = os.path.normpath(os.path.join(repo_root, git_dir_raw))

    return repo_root, git_dir


def list_repo_text_candidates(repo_root):
    """List tracked files plus untracked, non-ignored files from the repo root."""
    paths = []
    seen = set()
    commands = (
        ["ls-files", "-z", "--cached"],
        ["ls-files", "-z", "--others", "--exclude-standard"],
    )
    for command in commands:
        result = _run_git(command, cwd=repo_root)
        if result.returncode != 0:
            continue
        for relative_path in result.stdout.split("\0"):
            if not relative_path or relative_path in seen:
                continue
            seen.add(relative_path)
            paths.append(relative_path)
    return paths


def find_conflict_markers(repo_root, relative_paths):
    """Return [(relative_path, line_number)] for lines starting with <<<<<<<."""
    markers = []
    for relative_path in relative_paths:
        full_path = os.path.join(repo_root, relative_path)
        if not os.path.isfile(full_path):
            continue
        try:
            with open(full_path, "rb") as handle:
                first_chunk = handle.read(8192)
                if b"\x00" in first_chunk:
                    continue
                handle.seek(0)
                for line_number, line in enumerate(handle, start=1):
                    if line.startswith(b"<<<<<<<"):
                        markers.append((relative_path, line_number))
        except (OSError, ValueError):
            continue
    return markers


def run_check():
    """Safely inspect the local Git repository without changing anything."""
    repo_root, git_dir = resolve_git_repository()

    title = "PR Revise - Local Repository Check"
    print(title)
    print("=" * len(title))
    print(f"Repository root: {repo_root}")
    print(f"Git directory: {git_dir}")
    print()

    summary = [(True, f"Inside a Git repository: {repo_root}")]

    # Current branch and backup reminder.
    print("Current Branch")
    print("--------------")
    branch_result = _run_git(["branch", "--show-current"], cwd=repo_root)
    if branch_result.returncode != 0:
        branch = ""
        branch_known = False
        print("Branch: (could not be determined)")
        print("Warning: Could not read the current branch with 'git branch --show-current'.")
        summary.append((False, "Current branch could not be determined"))
    else:
        branch_known = True
        branch = branch_result.stdout.strip()
        if not branch:
            print("Branch: detached HEAD (not on any branch)")
            print(
                "Warning: You are in detached HEAD state. Switch to (or create) a "
                "branch before making changes."
            )
            summary.append(
                (False, "Detached HEAD - switch to a branch before making changes")
            )
        elif branch in ("main", "master"):
            print(f"Branch: {branch}")
            print(
                f"Warning: You are on the '{branch}' branch. Consider making a "
                "feature branch for your changes."
            )
            summary.append(
                (False, f"On '{branch}' branch - consider using a feature branch")
            )
        else:
            print(f"Branch: {branch}")
            summary.append((True, f"Current branch: {branch}"))

    print(
        "Backup reminder: before rebasing, create a local backup branch: "
        "git branch backup-<branch>"
    )
    if branch_known and branch:
        print(f"  For your current branch: git branch backup-{branch}")
    summary.append(
        (False, "Create a local backup branch before rebasing: git branch backup-<branch>")
    )
    print()

    # Remotes and upstream warning.
    print("Configured Remotes")
    print("------------------")
    remotes_result = _run_git(["remote", "-v"], cwd=repo_root)
    remote_names = set()
    if remotes_result.returncode != 0:
        print("Warning: Could not list configured remotes.")
        summary.append((False, "Could not list configured remotes"))
    else:
        remote_lines = [
            line for line in remotes_result.stdout.splitlines() if line.strip()
        ]
        if not remote_lines:
            print("No remotes configured.")
            summary.append((False, "No remotes configured"))
        else:
            for line in remote_lines:
                print(f"  {line}")
                parts = line.split()
                if parts:
                    remote_names.add(parts[0])
            summary.append(
                (True, f"Remotes configured: {', '.join(sorted(remote_names))}")
            )

        if "upstream" not in remote_names:
            print(
                "Warning: No 'upstream' remote is configured. Add it with:"
            )
            print("  git remote add upstream <upstream-repository-url>")
            summary.append(
                (
                    False,
                    "Add missing 'upstream' remote: "
                    "git remote add upstream <upstream-repository-url>",
                )
            )
        else:
            print("Upstream remote: configured.")
            summary.append((True, "Upstream remote is configured"))
    if remotes_result.returncode != 0:
        print("Warning: No 'upstream' remote is configured. Add it with:")
        print("  git remote add upstream <upstream-repository-url>")
        summary.append(
            (
                False,
                "Add missing 'upstream' remote: "
                "git remote add upstream <upstream-repository-url>",
            )
        )
    print()

    # Unfinished rebase or merge detection inside the actual Git directory.
    print("Unfinished Git Operations")
    print("-------------------------")
    rebase_merge_path = os.path.join(git_dir, "rebase-merge")
    rebase_apply_path = os.path.join(git_dir, "rebase-apply")
    merge_head_path = os.path.join(git_dir, "MERGE_HEAD")
    rebase_in_progress = os.path.exists(rebase_merge_path) or os.path.exists(
        rebase_apply_path
    )
    merge_in_progress = os.path.exists(merge_head_path)

    if not rebase_in_progress and not merge_in_progress:
        print("No unfinished rebase or merge detected.")
        summary.append((True, "No unfinished rebase or merge in progress"))
    else:
        if rebase_in_progress:
            print("Warning: An unfinished rebase is in progress.")
            print("If you are stuck, you can safely abort it with: git rebase --abort")
            summary.append(
                (False, "Unfinished rebase - abort safely with: git rebase --abort")
            )
        if merge_in_progress:
            print("Warning: An unfinished merge is in progress.")
            print("If you are stuck, you can safely abort it with: git merge --abort")
            summary.append(
                (False, "Unfinished merge - abort safely with: git merge --abort")
            )
    print()

    # Conflict marker scan in tracked and modified/untracked text files.
    print("Merge Conflict Markers")
    print("----------------------")
    candidates = list_repo_text_candidates(repo_root)
    markers = find_conflict_markers(repo_root, candidates)
    if not markers:
        print("No merge conflict markers found.")
        summary.append((True, "No merge conflict markers found"))
    else:
        print(
            f"Warning: Found {len(markers)} merge conflict marker(s). "
            "Resolve these files before pushing:"
        )
        for relative_path, line_number in markers:
            print(f"  {relative_path}:{line_number}")
        summary.append(
            (
                False,
                f"Resolve {len(markers)} merge conflict marker(s) in tracked/modified files",
            )
        )
    print()

    # Final summary checklist.
    print("Summary Checklist")
    print("-----------------")
    for passed, text in summary:
        mark = "x" if passed else " "
        print(f"[{mark}] {text}")
    return 0


AI_MENTOR_INSTRUCTIONS = (
    "You are a patient, beginner-friendly programming mentor. Explain clearly, "
    "avoid unnecessary jargon, and give practical step-by-step instructions."
)


def _extract_env_value(raw_value):
    """Strip whitespace and matching quotes from a .env value."""
    value = raw_value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        value = value[1:-1]
    return value.strip()


def parse_dotenv_file(path):
    """Read simple KEY=VALUE lines from a .env file, stripping quotes."""
    values = {}
    try:
        content = pathlib.Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return values

    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        if "=" not in line:
            continue
        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        values[key] = _extract_env_value(raw_value)
    return values


def _dotenv_candidates():
    """Return .env paths in the current directory and Git repository root."""
    candidates = [pathlib.Path.cwd() / ".env"]
    try:
        result = _run_git(["rev-parse", "--show-toplevel"])
    except PrReviseError:
        result = None
    if result is not None and result.returncode == 0:
        root_text = result.stdout.strip()
        if root_text:
            root_env = pathlib.Path(root_text) / ".env"
            current_env = candidates[0]
            if os.path.abspath(str(root_env)) != os.path.abspath(str(current_env)):
                candidates.append(root_env)
    return candidates


def load_api_keys():
    """Load OpenRouter and Gemini keys from environment or local .env files."""
    openrouter_key = (os.environ.get("OPENROUTER_API_KEY") or "").strip()
    gemini_key = (os.environ.get("GEMINI_API_KEY") or "").strip()

    if not openrouter_key or not gemini_key:
        for candidate in _dotenv_candidates():
            values = parse_dotenv_file(candidate)
            if not openrouter_key:
                openrouter_key = (values.get("OPENROUTER_API_KEY") or "").strip()
            if not gemini_key:
                gemini_key = (values.get("GEMINI_API_KEY") or "").strip()
            if openrouter_key:
                break

    return openrouter_key or None, gemini_key or None


def build_explanation_prompt(reviews, general_comments, inline_comments):
    """Build a prompt asking for a beginner-friendly summary and fix steps."""
    feedback_lines = []

    for review in reviews:
        login = reviewer_name(review.get("user"))
        state = review.get("state")
        state_text = str(state).strip() if state else "UNKNOWN"
        body = _single_line(review.get("body")) or "(no comment text)"
        feedback_lines.append(f"- Review decision from {login} [{state_text}]: {body}")

    for comment in general_comments:
        login = reviewer_name(comment.get("user"))
        body = _single_line(comment.get("body")) or "(no comment text)"
        feedback_lines.append(f"- General comment from {login}: {body}")

    for comment in inline_comments:
        login = reviewer_name(comment.get("user"))
        path = comment.get("path")
        path_text = str(path) if path else "(unknown file)"
        line_number = _inline_line_number(comment)
        body = _single_line(comment.get("body")) or "(no comment text)"
        feedback_lines.append(
            f"- Inline comment from {login} at {path_text}:{line_number}: {body}"
        )

    if not feedback_lines:
        feedback_lines.append("- No human maintainer feedback was found.")

    feedback_text = "\n".join(feedback_lines)
    return (
        "You are helping a beginner programmer understand feedback on their "
        "GitHub pull request.\n"
        "Based only on the maintainer feedback below:\n"
        "1. Summarize in beginner-friendly language what the maintainer wants changed.\n"
        "2. Give clear, step-by-step instructions to fix each issue.\n"
        "3. Mention safe Git habits if relevant, such as pushing new commits to the "
        "existing PR branch instead of closing the PR.\n"
        "Do not invent feedback that is not present.\n\n"
        "Maintainer feedback:\n"
        f"{feedback_text}"
    )


def _redact_key(text, api_key):
    """Ensure an API key never appears in an error message."""
    result = str(text)
    if api_key:
        result = result.replace(api_key, "[redacted]")
    return result


def _read_http_error_detail(exc, api_key):
    """Read and sanitize a short error detail from an HTTPError."""
    try:
        raw_body = exc.read()
    except Exception:
        return "Unknown error"

    try:
        if isinstance(raw_body, bytes):
            body = raw_body.decode("utf-8", errors="replace")
        else:
            body = str(raw_body or "")
    except Exception:
        return "Unknown error"

    message = body.strip()
    if message:
        try:
            payload = json.loads(message)
            if isinstance(payload, dict):
                error_value = payload.get("error")
                if isinstance(error_value, dict):
                    message = str(error_value.get("message") or message)
                elif isinstance(error_value, str):
                    message = error_value
                elif isinstance(payload.get("message"), str):
                    message = payload["message"]
        except (TypeError, ValueError):
            pass

    message = _redact_key(message[:300] or "Unknown error", api_key)
    return message


def _post_json(url, payload, headers, api_key, service_name):
    """POST JSON to an AI endpoint and return the decoded JSON response."""
    data = json.dumps(payload).encode("utf-8")
    try:
        request = urllib.request.Request(
            url, data=data, headers=headers, method="POST"
        )
    except ValueError as exc:
        raise PrReviseError(
            f"Could not build the {service_name} request."
        ) from exc

    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        try:
            detail = _read_http_error_detail(exc, api_key)
        finally:
            try:
                exc.close()
            except Exception:
                pass
        raise PrReviseError(
            f"{service_name} request failed (HTTP {exc.code}): {detail}"
        ) from exc
    except urllib.error.URLError as exc:
        reason = _redact_key(getattr(exc, "reason", exc), api_key)
        raise PrReviseError(
            f"Network error while contacting {service_name}: {reason}"
        ) from exc
    except TimeoutError as exc:
        raise PrReviseError(
            f"Network error: the request to {service_name} timed out."
        ) from exc
    except OSError as exc:
        raise PrReviseError(
            f"Network error while contacting {service_name}: "
            f"{_redact_key(exc, api_key)}"
        ) from exc
    except Exception as exc:
        raise PrReviseError(
            f"Could not read the {service_name} response: "
            f"{_redact_key(exc, api_key)}"
        ) from exc

    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
        return json.loads(text)
    except (UnicodeDecodeError, ValueError) as exc:
        raise PrReviseError(
            f"{service_name} returned a response that was not valid JSON."
        ) from exc


def _extract_ai_text(data):
    """Extract assistant text from an OpenRouter or Gemini response."""
    if not isinstance(data, dict):
        raise PrReviseError("The AI service returned an unexpected response.")

    choices = data.get("choices")
    if isinstance(choices, list) and choices:
        first_choice = choices[0]
        if isinstance(first_choice, dict):
            message = first_choice.get("message")
            if isinstance(message, dict):
                content = message.get("content")
                if isinstance(content, str) and content.strip():
                    return content.strip()
                if isinstance(content, list):
                    parts = []
                    for item in content:
                        if isinstance(item, dict) and isinstance(item.get("text"), str):
                            parts.append(item["text"])
                        elif isinstance(item, str):
                            parts.append(item)
                    text = "\n".join(parts).strip()
                    if text:
                        return text

    candidates = data.get("candidates")
    if isinstance(candidates, list) and candidates:
        first_candidate = candidates[0]
        if isinstance(first_candidate, dict):
            content = first_candidate.get("content")
            if isinstance(content, dict):
                parts = content.get("parts")
                if isinstance(parts, list):
                    texts = [
                        part.get("text")
                        for part in parts
                        if isinstance(part, dict) and isinstance(part.get("text"), str)
                    ]
                    text = "\n".join(texts).strip()
                    if text:
                        return text

    raise PrReviseError("The AI service returned an empty or unexpected response.")


def _ask_openrouter(api_key, prompt):
    url = "https://openrouter.ai/api/v1/chat/completions"
    payload = {
        "model": "openrouter/free",
        "messages": [
            {"role": "system", "content": AI_MENTOR_INSTRUCTIONS},
            {"role": "user", "content": prompt},
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "HTTP-Referer": "https://github.com",
        "X-Title": "PR Revise",
    }
    data = _post_json(url, payload, headers, api_key, "OpenRouter")
    return _extract_ai_text(data)


def get_gemini_model():
    """Return GEMINI_MODEL from env or .env, defaulting to gemini-3.8-flash."""
    model = (os.environ.get("GEMINI_MODEL") or "").strip()
    if model:
        return model
    for candidate in _dotenv_candidates():
        values = parse_dotenv_file(candidate)
        model = (values.get("GEMINI_MODEL") or "").strip()
        if model:
            return model
    return "gemini-3.8-flash"


def _ask_gemini(api_key, prompt):
    model = get_gemini_model()
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model}:generateContent?key={api_key}"
    )
    payload = {
        "systemInstruction": {
            "parts": [{"text": AI_MENTOR_INSTRUCTIONS}]
        },
        "contents": [
            {"role": "user", "parts": [{"text": prompt}]}
        ],
    }
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    data = _post_json(url, payload, headers, api_key, "Gemini")
    return _extract_ai_text(data)


def generate_ai_explanation(
    reviews, general_comments, inline_comments, openrouter_key, gemini_key
):
    prompt = build_explanation_prompt(reviews, general_comments, inline_comments)
    if openrouter_key:
        return _ask_openrouter(openrouter_key, prompt)
    if gemini_key:
        return _ask_gemini(gemini_key, prompt)
    raise PrReviseError("No AI API key was found.")


def print_missing_api_key_message():
    print()
    print("Beginner-Friendly AI Explanation")
    print("--------------------------------")
    print("No AI API key was found, so the AI explanation was skipped.")
    print(
        "To enable it, add this line to a .env file in the current directory "
        "or your Git repository root:"
    )
    print("  OPENROUTER_API_KEY=your_key")
    print(
        "You can also set OPENROUTER_API_KEY in your environment, or use "
        "GEMINI_API_KEY instead."
    )


def build_parser():
    parser = argparse.ArgumentParser(
        prog="pr_revise.py",
        description="Fetch PR feedback and safely inspect a local Git repository.",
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
    fetch_parser.add_argument(
        "--explain",
        action="store_true",
        help="Ask an AI service for a beginner-friendly explanation of the feedback.",
    )

    check_parser = subparsers.add_parser(
        "check",
        help="Safely inspect the local Git repository (read-only).",
        description=(
            "Inspect the local Git repository for branch, remote, unfinished "
            "operation, and merge conflict issues without changing any files."
        ),
    )
    check_parser.set_defaults(command="check")

    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "check":
        try:
            return run_check()
        except PrReviseError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            print("\nInterrupted.", file=sys.stderr)
            return 130

    if args.command != "fetch":
        parser.print_help()
        return 2

    token = os.environ.get("GITHUB_TOKEN", "").strip() or None
    explain = bool(getattr(args, "explain", False))
    openrouter_key = None
    gemini_key = None

    try:
        owner, repo, pr_number = parse_pr_url(args.pr_url)
        if explain:
            openrouter_key, gemini_key = load_api_keys()
            if not openrouter_key and not gemini_key:
                print_missing_api_key_message()
                return 0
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

    if explain:
        try:
            explanation = generate_ai_explanation(
                human_reviews,
                human_general,
                human_inline,
                openrouter_key,
                gemini_key,
            )
        except PrReviseError as exc:
            print(
                f"Warning: Could not generate the AI explanation: {exc}",
                file=sys.stderr,
            )
            return 1
        except KeyboardInterrupt:
            print("\nInterrupted.", file=sys.stderr)
            return 130

        print()
        print("Beginner-Friendly AI Explanation")
        print("--------------------------------")
        print(explanation)

    return 0


if __name__ == "__main__":
    sys.exit(main())
