1. I used OpenCode CLI in my Fedora terminal with the open source model 
DeepSeek-V4.1-Flash-1214 and the HuggingFace Link:https://huggingface.co/deepseek-ai/DeepSeek-V4.1-Flash-1214

2. The prompts helped me the most because they broke the work into small, clear
 steps. In Stage 1, I asked the AI to build python3 pr_revise.py fetch <PR-URL> to validate GitHub
 pull request URLs, fetch review decisions, general comments, and inline review comments using
 urllib.request, filter out bots, and show clear errors for invalid URLs, HTTP 404, rate limits,
 network issues, and authentication failures. In Stage 2, I asked it to add an actionable correction
 checklist with clear categories (rebase branch, resolve merge conflict, add/update tests, match
 codebase pattern, and update code/docs), show file and line numbers for inline items, skip empty
 COMMENTED reviews, avoid wrong advice for phrases like don't rebase or no need to add test,
 and print a safe PR update reminder to run git push origin <your-branch> without closing the PR or
 opening a duplicate. Building one small stage at a time with only Python's standard library and
 without changing any Git files stopped the AI from writing messy code or giving wrong suggestions.

3. When I ran python3 pr_revise.py fetch ... --explain, it failed with an HTTP 404 error and then
 timed out. I checked the error message in my terminal and saw that the AI used outdated Gemini model
 names (gemini-2.0-flash and gemini-2.5-flash). To fix it, I told OpenCode to update the model name
 to gemini-3.5-flash-lite and increase the request timeout to 120 seconds, and then tested it again.

4. I decided to focus the tool on what happens after a beginner opens a PR, specifically when a
 owner asks for rebases, tests, or merge conflict fixes. I also chose to keep the core CLI tool 
working with only Python's built-in libraries and read-only Git checks so anyone can run it without
 installing extra packages or risking breaking their repository.
