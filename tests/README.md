# Tests

Tests use the Python standard-library `unittest` runner. Files follow the
`test_*.py` naming convention and are grouped by scope:

- `unit/`: focused invoice state-cycle behavior using a temporary SQLite database.
- `integration/`: scheduler and built-in-mail flows with external services mocked.
- `e2e/`: the 41-reply Groq evaluation. This requires network access and a Groq
  key; `python test.py` skips it by default. Opt in with
  `GROQ_API_KEY` set in the process environment and `python test.py --e2e --network`.
  The runner deliberately does not load API keys from `backend/.env` for network tests.

Run the complete offline suite from the repository root with `python test.py`.
Use `--unit`, `--integration`, or `--e2e` to select a group; `-k` filters test
names and `-v` enables verbose output. `--fast` skips the live Groq evaluation;
it cannot be combined with `--network`. The remaining tests are local and fast.

`invoices.csv`, `playbook.json`, and `sample_replies.md` remain at the repository
root as the canonical demo/runtime data. The application and tests share those
files; do not make test-only copies that can drift from the demo inputs.

Add tests as `test_*.py` files in the closest group. Prefer deterministic
temporary databases and `unittest.mock`; never use real email or external APIs
in the default suite.
