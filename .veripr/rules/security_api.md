# Security & API Route Rules

1. Enforce authentication/authorization checks on all mutating endpoints and verify ownership checks before reading or modifying user-owned records.
2. Reject secrets, API tokens, or credentials hardcoded in defaults, logs, or error responses.
3. Validate bound checks, host-header allowlists for local services, and explicit input bounds before passing inputs to filesystem, SQL, or shell commands.
4. Check concurrency/idempotency on payment, webhook, or state-transition handlers (race conditions, missing locks/transactions).
