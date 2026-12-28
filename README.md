# PR Revise (`pr-revise`)

A beginner-friendly, zero-dependency Python CLI tool that helps open-source contributors understand, organize, and safely respond to maintainer review feedback on their existing Pull Requests.

## The Problem
First-time open-source contributors often succeed in opening a Pull Request, only to get stuck when maintainers leave review comments such as *"Please rebase your branch"*, *"Resolve the merge conflict"*, or *"Add a test for this change"*. Beginners often struggle to locate inline review comments, prioritize requested fixes, check whether their local Git repository is safe before rebasing, or update their existing PR without accidentally opening a duplicate.

## What PR Revise Does
- **Fetches & Organizes PR Feedback (`fetch`):** Retrieves review decisions, general PR conversation comments, and inline file/line code review comments from any public GitHub Pull Request URL while filtering out automated `[bot]` accounts.
- **Builds an Actionable Checklist:** Categorizes maintainer feedback into clear next steps (`Rebase Branch`, `Resolve Merge Conflict`, `Add/Update Tests`, `Match Codebase Pattern`, or `Update Code/Docs`) with negation protection (ignoring phrases like *"do not rebase"*).
- **Safe PR Update Guide:** Reminds contributors how to push updates to their existing PR branch (`git push origin <branch>`) so their open PR updates automatically.
- **Read-Only Local Git Safety Check (`check`):** Inspects the local repository from any subfolder or worktree—warning if on `main`/`master`/detached `HEAD`, checking for an `upstream` remote, detecting unfinished rebases or merges, and scanning for `<<<<<<<` merge conflict markers without modifying any files.

## How to Run It

### Prerequisites
- Python 3.8 or higher (uses only Python's built-in standard library—no `pip install` needed)
- Git

### 1. Clone the Repository
```bash
git clone https://github.com/abhinashbyte04/sosc-challenge-2.git
cd sosc-challenge-2
```

### 2. Fetch and Organize Review Comments from a Public Pull Request
Pass any public GitHub Pull Request URL (for example, our live demo PR containing all 5 review scenarios):
```bash
python3 pr_revise.py fetch https://github.com/abhinashbyte04/sosc-challenge-2/pull/1

```
*(Optional: Set `export GITHUB_TOKEN=your_token` if you hit GitHub's 60 requests/hour unauthenticated rate limit.)*

### 3. Check Local Git Repository Safety Before Updating Your PR
Run inside any local Git repository (including subfolders):
```bash
python3 pr_revise.py check
```

## Bonus Challenge: Optional AI Explanation (`--explain`)
PR Revise includes an optional `--explain` flag that translates maintainer review comments into a beginner-friendly summary and step-by-step action plan using the Gemini API.

### How to Enable the AI Feature
1. Get a free API key from [Google AI Studio](https://google.com).
2. Create a `.env` file in the project root (already ignored in `.gitignore`):
   ```bash
   echo 'GEMINI_API_KEY="your-api-key-here"' > .env
   ```
3. Run `fetch` with `--explain`:
   ```bash
   python3 pr_revise.py fetch https://github.com/abhinashbyte04/sosc-challenge-2/pull/1
 --explain
   ```

## Screenshots
![PR Revise Output 1](docs/demo-1.png)

![PR Revise Output 2](docs/demo-2.png)

![Bonus AI Explanation](docs/demo-3.png)
