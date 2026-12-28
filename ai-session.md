# PR Revise — AI Session Export

## Project

- Working directory: `/home/abhinashsingh/sosc-challenge-2`
- Main file: `pr_revise.py`
- Constraints: Python 3 standard library only; no external dependencies, databases, or AI SDKs.

## Implemented Functionality

### Stage 1 — Fetch and Display PR Feedback

Command:

```bash
python3 pr_revise.py fetch <PR-URL>
```

Features:

- Validates GitHub pull request URLs of the form `https://github.com/<owner>/<repo>/pull/<number>`.
- Preserves owner/repository parsing.
- Fetches:
  - Review decisions: `/repos/{owner}/{repo}/pulls/{pr}/reviews`
  - General comments: `/repos/{owner}/{repo}/issues/{pr}/comments`
  - Inline review comments: `/repos/{owner}/{repo}/pulls/{pr}/comments`
- Uses `urllib.request` with `User-Agent`, optional `GITHUB_TOKEN` Bearer authentication, and pagination.
- Clear errors for invalid URLs, network failures, HTTP 404, HTTP 403 rate limits, and authentication failures.
- Filters bots using `user.type == "Bot"` or login ending in `[bot]`.
- Displays human feedback under:
  - Review Decisions
  - General Comments
  - Inline File Comments

### Stage 2 — Actionable Correction Checklist

Added at the end of `fetch` output:

- **Actionable Correction Checklist & PR Update Guide**
- Numbered checklist items: `[ ] 1. [Category] ...`
- Categories:
  - Rebase Branch
  - Resolve Merge Conflict
  - Add/Update Tests
  - Match Codebase Pattern
  - Update Code/Docs
- Inline items show target file and line number.
- Negation-aware classification prevents false advice for phrases such as:
  - `don't rebase`
  - `do not rebase`
  - `no need to add test`
- Empty `COMMENTED` reviews are skipped from the checklist so empty wrappers do not clutter it.
- Prints a **Safe PR Update Reminder** explaining:
  - `git push origin <your-branch>` updates the existing open PR.
  - Do not close the PR or open a duplicate.

### Stage 3 — Local Repository Check

Command:

```bash
python3 pr_revise.py check
```

Features:

- Read-only Git inspection; never modifies files or runs recovery commands automatically.
- Resolves repository root with `git rev-parse --show-toplevel`.
- Resolves actual Git directory with `git rev-parse --git-dir`, including worktree support.
- Friendly error outside a Git repository.
- Checks current branch with `git branch --show-current`; warns on `main`, `master`, and detached HEAD.
- Reminds users to create a local backup branch using `git branch backup-<branch>`.
- Displays `git remote -v` and warns when the `upstream` remote is missing, showing:
  - `git remote add upstream <upstream-repository-url>`
- Detects unfinished operations inside the actual Git directory:
  - Rebase: `rebase-merge`, `rebase-apply` → `git rebase --abort`
  - Merge: `MERGE_HEAD` → `git merge --abort`
- Scans tracked and non-ignored files for lines beginning with `<<<<<<<`, reporting relative file paths and line numbers while skipping binary files.
- Prints a final **Summary Checklist**.

### Bonus — Optional AI Explanation

Command:

```bash
python3 pr_revise.py fetch <PR-URL> --explain
```

Features:

- Reads API keys from environment variables or `.env` in the current directory or Git repository root.
- `.env` parsing supports `KEY=VALUE` lines and strips matching quotes.
- Prefers `OPENROUTER_API_KEY`, with fallback to `GEMINI_API_KEY`.
- If no key is found, prints friendly `.env` setup guidance using `OPENROUTER_API_KEY=your_key` and exits cleanly.
- OpenRouter endpoint:
  - `https://openrouter.ai/api/v1/chat/completions`
  - Model: `openrouter/free`
- Gemini endpoint uses `generateContent`.
- Gemini model configuration:
  - Default model: `gemini-3.8-flash`
  - `GEMINI_MODEL` can override it via environment variables or `.env`.
- AI request timeout: `120` seconds.
- Prompt asks for a beginner-friendly summary of maintainer requests and step-by-step fix instructions.
- Prints response under **Beginner-Friendly AI Explanation**.
- Handles HTTP/network errors politely and redacts API keys from error output.
- Normal `fetch` and `check` continue to work without any API key.

## Latest Verified State

- `pr_revise.py` compiles successfully with `python3 -m py_compile pr_revise.py`.
- Gemini default model is `gemini-3.8-flash`.
- AI explanation timeout is `timeout=120`.
- Gemini model override via `GEMINI_MODEL` was verified for environment and `.env` sources.
- Stage 1, Stage 2, and Stage 3 functionality were tested with mocked API responses and temporary Git repositories.
