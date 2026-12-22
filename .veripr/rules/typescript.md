# TypeScript & JavaScript Team Rules

1. Reject unvalidated `JSON.parse` / dynamic property access on untrusted payloads without boundary schema checks.
2. Check async error paths for unhandled promise rejections, missing `AbortController`/timeouts on `fetch`, and leaked listeners/timers.
3. Flag `dangerouslySetInnerHTML`, unescaped DOM sinks (`innerHTML`), and raw `child_process.exec` with interpolated arguments.
