# Default Team Engineering Rules

1. Flag bugs, broken edge cases, resource leaks, unhandled errors, and data corruption before style comments.
2. Never invent symbols, files, or behaviors you did not observe in the diff or via `read_repo_file` / `search_codebase`.
3. Every reported issue must quote exact changed/existing lines (`existing_code`) and cite at least one `[[obs-xxxxxx]]` observation ID.
4. When proposing a fix (`suggestion_code`), ensure the replacement preserves surrounding indentation and compiles cleanly.
