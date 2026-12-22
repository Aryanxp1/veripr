# Python Team Rules

1. Check mutable default arguments (`def f(x=[])`), bare `except:` clauses, swallowed exceptions, and missing timeouts on `requests` / `httpx` network calls.
2. Check SQL construction for string interpolation/f-strings (require parameterized queries) and file paths for unsanitized user joins (`..` traversal).
3. Verify context managers (`with open(...)`) and resource cleanup (`close()` / `shutdown()`) on error paths.
4. Do not duplicate existing helpers when a shared utility already exists in the repository.
