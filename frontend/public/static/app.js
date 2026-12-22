// SPDX-License-Identifier: Apache-2.0
// Faithful OpenCodeReview Viewer replica adapted for VeriPR (Grounded PR Agent + Future AGI TraceAI & Evals)

(() => {
    const ICONS = {
        chevronRight: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" fill="currentColor" aria-hidden="true" focusable="false"><path d="M765.7 486.8L314.9 134.7A7.97 7.97 0 0 0 302 141v77.3c0 4.9 2.3 9.6 6.1 12.6l360 281.1-360 281.1c-3.9 3-6.1 7.7-6.1 12.6V883c0 6.7 7.7 10.4 12.9 6.3l450.8-352.1a31.96 31.96 0 0 0 0-50.4z"/></svg>',
        chevronLeft: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" fill="currentColor" aria-hidden="true" focusable="false"><path d="M724 218.3V141c0-6.7-7.7-10.4-12.9-6.3L260.3 486.8a31.86 31.86 0 0 0 0 50.3l450.8 352.1c5.3 4.1 12.9.4 12.9-6.3v-77.3c0-4.9-2.3-9.6-6.1-12.6l-360-281 360-281.1c3.8-3 6.1-7.7 6.1-12.6z"/></svg>',
        search: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" fill="currentColor" aria-hidden="true" focusable="false"><path d="M909.6 854.5L649.9 594.8C690.2 542.7 712 479 712 412c0-80.2-31.3-155.4-87.9-212.1-56.6-56.7-132-87.9-212.1-87.9s-155.5 31.3-212.1 87.9C143.2 256.5 112 331.8 112 412c0 80.1 31.3 155.5 87.9 212.1C256.5 680.8 331.8 712 412 712c67 0 130.6-21.8 182.7-62l259.7 259.6a8.2 8.2 0 0 0 11.6 0l43.6-43.5a8.2 8.2 0 0 0 0-11.6zM570.4 570.4C528 612.7 471.8 636 412 636s-116-23.3-158.4-65.6C211.3 528 188 471.8 188 412s23.3-116.1 65.6-158.4C296 211.3 352.2 188 412 188s116.1 23.2 158.4 65.6S636 352.2 636 412s-23.3 116.1-65.6 158.4z"/></svg>',
        settings: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" fill="currentColor" aria-hidden="true" focusable="false"><path d="M924.8 625.7l-65.5-56c3.1-19 4.7-38.4 4.7-57.8s-1.6-38.8-4.7-57.8l65.5-56a32.03 32.03 0 0 0 9.3-35.2l-.9-2.6a443.74 443.74 0 0 0-79.7-137.9l-1.8-2.1a32.12 32.12 0 0 0-35.1-9.5l-81.3 28.9c-30-24.6-63.5-44-99.7-57.6l-15.7-85a32.05 32.05 0 0 0-25.8-25.7l-2.7-.5c-52.1-9.4-106.9-9.4-159 0l-2.7.5a32.05 32.05 0 0 0-25.8 25.7l-15.8 85.4a351.86 351.86 0 0 0-99 57.4l-81.9-29.1a32 32 0 0 0-35.1 9.5l-1.8 2.1a446.02 446.02 0 0 0-79.7 137.9l-.9 2.6c-4.5 12.5-.8 26.5 9.3 35.2l66.3 56.6c-3.1 18.8-4.6 38-4.6 57.1 0 19.2 1.5 38.4 4.6 57.1L99 625.5a32.03 32.03 0 0 0-9.3 35.2l.9 2.6c18.1 50.4 44.9 96.9 79.7 137.9l1.8 2.1a32.12 32.12 0 0 0 35.1 9.5l81.9-29.1c29.8 24.5 63.1 43.9 99 57.4l15.8 85.4a32.05 32.05 0 0 0 25.8 25.7l2.7.5a449.4 449.4 0 0 0 159 0l2.7-.5a32.05 32.05 0 0 0 25.8-25.7l15.7-85a350 350 0 0 0 99.7-57.6l81.3 28.9a32 32 0 0 0 35.1-9.5l1.8-2.1c34.8-41.1 61.6-87.5 79.7-137.9l.9-2.6c4.5-12.3.8-26.3-9.3-35zM512 326c-97.2 0-176 78.8-176 176s78.8 176 176 176 176-78.8 176-176-78.8-176-176-176zm0 288c-61.9 0-112-50.1-112-112s50.1-112 112-112 112 50.1 112 112-50.1 112-112 112z"/></svg>',
        file: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1024 1024" fill="currentColor" aria-hidden="true" focusable="false"><path d="M854.6 288.6L639.4 73.4c-6-6-14.1-9.4-22.6-9.4H192c-17.7 0-32 14.3-32 32v832c0 17.7 14.3 32 32 32h640c17.7 0 32-14.3 32-32V311.3c0-8.5-3.4-16.7-9.4-22.7zM790.2 326H602V137.8L790.2 326zm1.8 562H232V136h302v216a42 42 0 0 0 42 42h216v494z"/></svg>',
    };

    const viewMount = document.getElementById("viewMount");
    const navCrumbs = document.getElementById("navCrumbs");
    const healthBadge = document.getElementById("healthBadge");
    const themeToggle = document.getElementById("themeToggle");
    const launcherCard = document.getElementById("launcherCard");
    const newReviewToggle = document.getElementById("newReviewToggle");
    const closeLauncherBtn = document.getElementById("closeLauncherBtn");
    const runReviewBtn = document.getElementById("runReviewBtn");
    const launcherStatus = document.getElementById("launcherStatus");

    const esc = (s) => String(s ?? "")
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;")
        .replaceAll("'", "&#39;");

    const trunc = (s, n = 12) => {
        const str = String(s ?? "");
        return str.length > n ? str.slice(0, n) : str;
    };

    const fmtDate = (iso) => {
        if (!iso) return "-";
        const d = new Date(iso);
        if (Number.isNaN(d.getTime())) return String(iso);
        return d.toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });
    };

    const fmtDuration = (ms) => {
        const val = Number(ms || 0);
        if (!val) return "-";
        if (val < 1000) return `${Math.round(val)}ms`;
        return `${(val / 1000).toFixed(2)}s`;
    };

    const fmtNum = (n) => Number(n || 0).toLocaleString();

    async function api(url, opts = {}) {
        const res = await fetch(url, { headers: { "Content-Type": "application/json" }, ...opts });
        const text = await res.text();
        let data = {};
        try { data = text ? JSON.parse(text) : {}; } catch { data = { detail: text }; }
        if (!res.ok) throw new Error(data.detail || `HTTP ${res.status}`);
        return data;
    }

    function pagerHtml(prefix, label) {
        return `<nav id="${prefix}-pagination" class="pagination" aria-label="${esc(label)}" hidden>
            <button type="button" class="page-step" data-page-step="-1" aria-label="Previous page">${ICONS.chevronLeft}</button>
            <span id="${prefix}-page-numbers" class="page-numbers"></span>
            <button type="button" class="page-step" data-page-step="1" aria-label="Next page">${ICONS.chevronRight}</button>
        </nav>`;
    }

    function renderMarkdownWithCitations(rawText, obsMap, runHrefBase) {
        const codeBlocks = [];
        let html = esc(rawText || "");
        html = html.replace(/```(\w*)\n([\s\S]*?)```/g, (_, _lang, code) => {
            codeBlocks.push(code.replace(/^\n|\n$/g, ""));
            return `%%CODEBLOCK_${codeBlocks.length - 1}%%`;
        });
        html = html
            .replace(/`([^`]+)`/g, '<code class="inline-code">$1</code>')
            .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
            .replace(/^### (.+)$/gm, '<div class="md-h3">$1</div>')
            .replace(/^## (.+)$/gm, '<div class="md-h2">$1</div>')
            .replace(/^# (.+)$/gm, '<div class="md-h1">$1</div>')
            .replace(/^[-*] (.+)$/gm, '<div class="md-li">&bull; $1</div>')
            .replace(/\n{2,}/g, "<br><br>")
            .replace(/\n/g, "<br>");
        codeBlocks.forEach((code, idx) => {
            html = html.replace(`%%CODEBLOCK_${idx}%%`, () => `<pre class="code-block"><code>${code}</code></pre>`);
        });
        if (obsMap && runHrefBase) {
            html = html.replace(/\[\[(obs-\d+)\]\]/g, (_, id) => {
                if (!obsMap.has(id)) return `<code>[[${id}]]</code>`;
                const num = Number(id.slice(4));
                return `<a class="evidence-citation" data-jump-obs="${id}" href="${runHrefBase}?tab=analysis&evidence=${encodeURIComponent(id)}" title="Inspect observation ${id}">[${num}]</a>`;
            });
        }
        return html;
    }

    function renderNumberedLines(text, startLine) {
        const lines = String(text ?? "").split("\n");
        const base = startLine && startLine > 0 ? startLine : 1;
        return lines
            .map((line, i) => `<div class="code-line"><span class="line-no">${base + i}</span><span class="line-text">${esc(line)}</span></div>`)
            .join("");
    }

    function statusClassFor(status) {
        if (status === "verified") return "veripr-status-verified";
        if (status === "suppressed_memory") return "veripr-status-suppressed";
        return "veripr-status-quarantined";
    }

    function renderDiffPanels(f) {
        const a = f.anchor || {};
        const start = a.start_line > 0 ? a.start_line : 1;
        const panels = [];
        if (f.existing_code) {
            panels.push(`<div class="code-panel code-existing">
                <div class="code-panel-label">Existing Code</div>
                <pre class="code-numbered"><code>${renderNumberedLines(f.existing_code, start)}</code></pre>
            </div>`);
        }
        if (f.suggestion_code) {
            panels.push(`<div class="code-panel code-suggestion">
                <div class="code-panel-label">Suggested Change</div>
                <pre class="code-numbered code-gutter-offset"><code>${esc(f.suggestion_code)}</code></pre>
            </div>`);
        }
        if (!panels.length && !f.patch_diff) return "";
        const patchAccordion = f.patch_diff
            ? `<details class="tool-detail" style="margin-top:0.6rem;border:1px solid var(--border-subtle);border-radius:var(--radius-sm);">
                <summary class="tool-detail-toggle"><span class="chevron-sm">${ICONS.chevronRight}</span><span>Unified Patch (${f.patch_valid ? "git apply --check OK" : "patch preview"})</span></summary>
                <div class="tool-detail-body"><div class="tool-section"><pre>${esc(f.patch_diff)}</pre></div></div>
               </details>`
            : "";
        return `<div class="comment-code-diff">${panels.join("")}</div>${patchAccordion}`;
    }

    function buildCommentCardHtml(f, { obsMap, runHrefBase, showActions = true, markState = "" }) {
        const a = f.anchor || {};
        const ev = f.eval_verdict || {};
        const locLabel = a.anchored
            ? `L${a.start_line}${a.end_line > a.start_line ? `–${a.end_line}` : ""} · ${a.anchor_side}`
            : `${f.path} (unanchored)`;
        const citesHtml = (f.citations || [])
            .map((c) => {
                if (obsMap && obsMap.has(c) && runHrefBase) {
                    return `<a class="evidence-citation" data-jump-obs="${esc(c)}" href="${runHrefBase}?tab=analysis&evidence=${encodeURIComponent(c)}" title="View observation ${esc(c)}">[[${esc(c)}]]</a>`;
                }
                return `<span class="comment-lines">[[${esc(c)}]]</span>`;
            })
            .join(" ");

        const quarantineBanner = f.status !== "verified"
            ? `<div class="veripr-quarantine-note"><strong>Blocked (${esc(f.status)}):</strong> ${esc(f.filter_reason || "Failed grounding or faithfulness verification")}</div>`
            : "";

        const markChipHidden = markState ? "" : "hidden";
        const markChipClass = markState ? `comment-badge mark-chip mark-${esc(markState)}` : "comment-badge mark-chip";

        const actionsHtml = showActions
            ? `<div class="comment-actions">
                <div class="comment-actions-group">
                    ${f.status === "verified" ? `
                        <button type="button" class="mark-btn btn-approve" data-hitl-decision="approved" data-finding-id="${esc(f.id)}">Approve</button>
                        <button type="button" class="mark-btn btn-reject" data-hitl-decision="rejected" data-finding-id="${esc(f.id)}">Reject (Memory)</button>
                        ${f.patch_diff ? `<button type="button" class="mark-btn btn-apply" data-hitl-apply="${esc(f.id)}" ${f.human_decision === "approved" && f.patch_valid ? "" : "disabled"}>Apply Patch</button>` : ""}
                    ` : ""}
                </div>
                <div class="comment-actions-group">
                    <button type="button" class="mark-btn" data-set-mark="fixed">Mark fixed</button>
                    <button type="button" class="mark-btn" data-set-mark="ignored">Ignore</button>
                    <button type="button" class="mark-btn mark-clear" data-set-mark="">Clear mark</button>
                </div>
               </div>`
            : "";

        return `<article class="comment-card" data-comment-card data-finding-id="${esc(f.id)}" data-mark-id="${esc(f.id)}" data-severity="${esc(f.severity)}" data-category="${esc(f.category)}" data-gate="${f.status === "verified" ? "verified" : "quarantined"}" ${markState ? `data-mark="${esc(markState)}"` : ""}>
            <div class="comment-meta">
                <span class="comment-badge severity-${esc(f.severity)}">${esc(f.severity)}</span>
                <span class="comment-badge cat-${esc(f.category)}">${esc(f.category)}</span>
                <span class="comment-badge ${statusClassFor(f.status)}">${esc(f.status)}</span>
                <span class="comment-lines">${esc(locLabel)}</span>
                <span class="comment-badge" title="Matched rule">rule: ${esc(f.rule_matched)}</span>
                <span class="comment-badge" title="Future AGI / Local Eval faithfulness">faithfulness ${Number(ev.faithfulness_score || 0).toFixed(2)}</span>
                ${f.patch_valid !== null ? `<span class="comment-badge">${f.patch_valid ? "patch check OK" : "patch invalid"}</span>` : ""}
                ${f.status === "verified" ? `<span class="comment-badge">HITL: ${esc(f.human_decision)}</span>` : ""}
                <span class="${markChipClass}" data-mark-chip ${markChipHidden}>${esc(markState)}</span>
            </div>
            <div class="comment-title"><strong>${esc(f.title)}</strong> ${citesHtml}</div>
            <div class="comment-content">${renderMarkdownWithCitations(f.content, obsMap, runHrefBase)}</div>
            ${quarantineBanner}
            ${renderDiffPanels(f)}
            ${actionsHtml}
        </article>`;
    }

    // ── Theme toggle ──
    const THEME_MODES = ["auto", "light", "dark"];
    function applyTheme(mode) {
        const current = THEME_MODES.includes(mode) ? mode : "auto";
        if (current === "auto") {
            document.documentElement.removeAttribute("data-theme");
        } else {
            document.documentElement.setAttribute("data-theme", current);
        }
        themeToggle.textContent = `Theme: ${current[0].toUpperCase()}${current.slice(1)}`;
        try { localStorage.setItem("veripr-viewer-theme", current); } catch {}
    }
    let savedTheme = "auto";
    try { savedTheme = localStorage.getItem("veripr-viewer-theme") || "auto"; } catch {}
    applyTheme(savedTheme);
    themeToggle.addEventListener("click", () => {
        const idx = THEME_MODES.indexOf(document.documentElement.getAttribute("data-theme") || "auto");
        applyTheme(THEME_MODES[(idx + 1) % THEME_MODES.length]);
    });

    // ── Launcher drawer ──
    function syncLauncherModeFields() {
        const mode = document.getElementById("diffModeInput").value;
        document.getElementById("rangeBaseWrap").hidden = mode !== "range";
        document.getElementById("rangeHeadWrap").hidden = mode !== "range";
        document.getElementById("commitWrap").hidden = mode !== "commit";
    }
    document.getElementById("diffModeInput").addEventListener("change", syncLauncherModeFields);
    newReviewToggle.addEventListener("click", () => {
        launcherCard.hidden = !launcherCard.hidden;
    });
    closeLauncherBtn.addEventListener("click", () => {
        launcherCard.hidden = true;
    });
    runReviewBtn.addEventListener("click", async () => {
        runReviewBtn.disabled = true;
        launcherStatus.classList.remove("is-error");
        launcherStatus.textContent = "Running agent + quote anchoring + Future AGI TraceAI & Evals…";
        try {
            const payload = {
                repo_path: document.getElementById("repoPathInput").value.trim() || ".",
                mode: document.getElementById("diffModeInput").value,
                base_ref: document.getElementById("baseRefInput").value.trim() || null,
                head_ref: document.getElementById("headRefInput").value.trim() || null,
                commit: document.getElementById("commitInput").value.trim() || null,
                pr_ref: document.getElementById("prRefInput").value.trim() || null,
                model: document.getElementById("modelInput").value.trim() || null,
            };
            const run = await api("/api/review", { method: "POST", body: JSON.stringify(payload) });
            launcherStatus.textContent = `Done: ${run.metrics.verified_count} verified, ${run.metrics.total_candidates - run.metrics.verified_count} quarantined.`;
            launcherCard.hidden = true;
            const repos = await api("/api/repos");
            const matched = repos.find((r) => r.latest_run_id === run.run_id) || repos[0];
            if (matched) {
                window.location.hash = `#/r/${encodeURIComponent(matched.repo_id)}/${encodeURIComponent(run.run_id)}`;
            } else {
                await route();
            }
        } catch (err) {
            launcherStatus.classList.add("is-error");
            launcherStatus.textContent = `Error: ${err.message}`;
        } finally {
            runReviewBtn.disabled = false;
        }
    });

    async function refreshHealth() {
        try {
            const h = await api("/api/health");
            healthBadge.textContent = `${h.model} · ${h.has_llm_key ? "LLM ready" : "Eval/Mock"} · ${h.has_future_agi_keys ? "TraceAI Cloud" : "OTel Local"}`;
            healthBadge.classList.toggle("is-ok", Boolean(h.has_llm_key));
        } catch {
            healthBadge.textContent = "Server offline";
        }
    }

    // ── View 1: Repositories ──
    async function renderRepos() {
        document.body.className = "repos-page";
        navCrumbs.innerHTML = "";
        const repos = await api("/api/repos");

        if (!repos.length) {
            launcherCard.hidden = false;
            viewMount.innerHTML = `<div class="page-heading"><h2>Repositories</h2></div>
                <div class="empty-state"><p class="empty-state-text">No review runs yet. Enter a local git repo path or GitHub PR above to run your first grounded VeriPR review.</p></div>`;
            return;
        }

        const rowsHtml = repos.map((repo) => `<tr>
            <td class="col-repository" data-repository-name>
                <a href="#/r/${encodeURIComponent(repo.repo_id)}">${esc(repo.repo_name)}</a>
                <span class="repo-subpath">${esc(repo.repo_path)}</span>
            </td>
            <td class="col-sessions">${esc(repo.session_count)}</td>
            <td>
                <span class="comment-badge veripr-status-verified">${esc(repo.verified_total)} verified</span>
                <span class="comment-badge veripr-status-quarantined">${esc(repo.quarantined_total)} caught</span>
            </td>
            <td class="col-modified">${esc(fmtDate(repo.last_modified))}</td>
            <td class="col-action"><a class="repo-check" href="#/r/${encodeURIComponent(repo.repo_id)}/${encodeURIComponent(repo.latest_run_id)}">Check</a></td>
        </tr>`).join("");

        viewMount.innerHTML = `<div class="page-heading">
                <h2>Repositories</h2>
                <div class="repository-search">
                    <label for="repository-search-input" class="sr-only">Filter repositories</label>
                    <div class="search-field">
                        <input id="repository-search-input" type="search" placeholder="Search repositories…" autocomplete="off" />
                        <span class="search-icon">${ICONS.search}</span>
                    </div>
                </div>
            </div>
            <div class="table-scroll">
                <table id="repositories-table" class="table">
                    <thead>
                        <tr>
                            <th class="col-repository">Repository</th>
                            <th class="col-sessions">Sessions</th>
                            <th>Anti-Hallucination</th>
                            <th class="col-modified">Last Modified</th>
                            <th class="col-action">Action</th>
                        </tr>
                    </thead>
                    <tbody>${rowsHtml}</tbody>
                </table>
            </div>
            ${pagerHtml("repos", "Repositories pages")}`;

        const input = document.getElementById("repository-search-input");
        const table = document.getElementById("repositories-table");
        const pager = document.getElementById("repos-pagination");
        const numbers = document.getElementById("repos-page-numbers");
        let query = "";
        const pagerApi = window.ocrPager({
            table,
            pager,
            numbers,
            pageSize: 10,
            filter: (row) => {
                if (!query) return true;
                const cell = row.querySelector("[data-repository-name]");
                return cell ? cell.textContent.toLowerCase().includes(query) : false;
            },
        });
        window.ocrArrowScroll(viewMount.querySelector(".table-scroll"));
        input.addEventListener("input", () => {
            query = input.value.trim().toLowerCase();
            pagerApi.reset();
        });
    }

    // ── View 2: Sessions List for a Repo ──
    async function renderSessions(repoId) {
        document.body.className = "sessions-page";
        const data = await api(`/api/repos/${encodeURIComponent(repoId)}/sessions`);
        const repo = data.repo;
        const sessions = data.sessions || [];
        document.getElementById("repoPathInput").value = repo.repo_path || "";

        navCrumbs.innerHTML = `<span class="sep">/</span><span class="current">${esc(repo.repo_name)}</span>`;

        const rowsHtml = sessions.map((s) => {
            const m = s.metrics || {};
            const verified = Number(m.verified_count || 0);
            const caught = Math.max(0, Number(m.total_candidates || 0) - verified);
            const compareHtml = s.previous_run_id
                ? `<a class="repo-check" href="#/r/${encodeURIComponent(repoId)}/compare?before=${encodeURIComponent(s.previous_run_id)}&after=${encodeURIComponent(s.run_id)}">Compare</a>`
                : `<span style="color:var(--text-faint);">—</span>`;
            return `<tr>
                <td class="col-session"><a class="session-id" href="#/r/${encodeURIComponent(repoId)}/${encodeURIComponent(s.run_id)}" title="${esc(s.run_id)}"><code>${esc(trunc(s.run_id, 14))}</code></a></td>
                <td class="col-branch"><code>${esc(s.target_label)}</code></td>
                <td class="col-mode">${esc(s.mode || "workspace")}</td>
                <td class="col-model">${esc(s.model)}</td>
                <td class="col-files">${esc(m.files_changed ?? 0)}</td>
                <td class="col-comments">
                    <span class="comment-badge veripr-status-verified">${verified} verified</span>
                    ${caught ? `<span class="comment-badge veripr-status-quarantined">${caught} caught</span>` : ""}
                </td>
                <td>${Number(m.avg_faithfulness || 0).toFixed(2)}</td>
                <td class="col-duration">${esc(fmtDuration(m.duration_ms))}</td>
                <td class="col-started">${esc(fmtDate(s.created_at))}</td>
                <td class="col-action">${compareHtml}</td>
            </tr>`;
        }).join("");

        viewMount.innerHTML = `<div class="page-heading">
                <a class="back-link" href="#/" aria-label="Back to repositories">${ICONS.chevronLeft}</a>
                <h2>${esc(repo.repo_name)}</h2>
                <button type="button" id="rerunRepoBtn" class="nav-btn nav-btn-primary">Review ${esc(repo.repo_name)}</button>
            </div>
            <div class="table-scroll">
                <table id="sessions-table" class="table">
                    <thead>
                        <tr>
                            <th class="col-session">Session ID</th>
                            <th class="col-branch">Target</th>
                            <th class="col-mode">Mode</th>
                            <th class="col-model">Model</th>
                            <th class="col-files">Files</th>
                            <th class="col-comments">Findings</th>
                            <th>Faithfulness</th>
                            <th class="col-duration">Duration</th>
                            <th class="col-started">Started At</th>
                            <th class="col-action">Action</th>
                        </tr>
                    </thead>
                    <tbody>${rowsHtml}</tbody>
                </table>
            </div>
            ${pagerHtml("sessions", "Sessions pages")}`;

        document.getElementById("rerunRepoBtn").addEventListener("click", () => {
            document.getElementById("repoPathInput").value = repo.repo_path || "";
            launcherCard.hidden = false;
            document.getElementById("repoPathInput").focus();
        });

        window.ocrPager({
            table: document.getElementById("sessions-table"),
            pager: document.getElementById("sessions-pagination"),
            numbers: document.getElementById("sessions-page-numbers"),
            pageSize: 12,
        });
        window.ocrArrowScroll(viewMount.querySelector(".table-scroll"));
    }

    // ── View 3: Session Detail (Review + Analysis Tabs) ──
    async function renderSessionDetail(repoId, runId, queryParams) {
        document.body.className = "session-page report-page";
        const [repoData, run] = await Promise.all([
            api(`/api/repos/${encodeURIComponent(repoId)}/sessions`),
            api(`/api/runs/${encodeURIComponent(runId)}`),
        ]);
        const repo = repoData.repo;
        const activeTab = queryParams.get("tab") === "analysis" ? "analysis" : "review";
        const selectedObsId = queryParams.get("evidence") || (run.observations[0]?.obs_id ?? "");
        const runHrefBase = `#/r/${encodeURIComponent(repoId)}/${encodeURIComponent(runId)}`;

        navCrumbs.innerHTML = `<span class="sep">/</span><a class="crumb-link" href="#/r/${encodeURIComponent(repoId)}">${esc(repo.repo_name)}</a><span class="sep">/</span><span class="current">${esc(trunc(run.run_id, 14))}</span>`;

        const m = run.metrics || {};
        const caught = Math.max(0, Number(m.total_candidates || 0) - Number(m.verified_count || 0));
        const obsMap = new Map((run.observations || []).map((o) => [o.obs_id, o]));
        const marksKey = `veripr-viewer-marks:${run.run_id}`;

        function loadMarks() {
            try {
                const parsed = JSON.parse(localStorage.getItem(marksKey) || "{}");
                return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
            } catch { return {}; }
        }
        function saveMarks(marks) {
            try {
                if (Object.keys(marks).length === 0) localStorage.removeItem(marksKey);
                else localStorage.setItem(marksKey, JSON.stringify(marks));
            } catch {}
        }
        let marks = loadMarks();
        let hideMarked = false;
        try { hideMarked = localStorage.getItem("veripr-viewer-hide-marked") === "1"; } catch {}

        // File breakdown table data
        const fileStats = (run.diff_files || []).map((df) => {
            const path = df.new_path && df.new_path !== "/dev/null" ? df.new_path : df.old_path;
            const ff = (run.findings || []).filter((f) => f.path === path);
            const ver = ff.filter((f) => f.status === "verified").length;
            const quar = ff.length - ver;
            const avgF = ff.length ? ff.reduce((acc, f) => acc + Number(f.eval_verdict?.faithfulness_score || 0), 0) / ff.length : 1;
            return {
                path,
                status: df.status,
                rule: run.rules_matched?.[path] || "default.md",
                hunks: (df.hunks || []).length,
                verified: ver,
                quarantined: quar,
                faithfulness: ff.length ? avgF.toFixed(2) : "—",
            };
        });

        // Group findings by file
        const groupsMap = new Map();
        for (const f of run.findings || []) {
            if (!groupsMap.has(f.path)) groupsMap.set(f.path, []);
            groupsMap.get(f.path).push(f);
        }

        const headerHtml = `<header class="session-header">
            <div class="page-heading">
                <a class="back-link" href="#/r/${encodeURIComponent(repoId)}" aria-label="Back to sessions">${ICONS.chevronLeft}</a>
                <h2>Session ${esc(run.run_id)}</h2>
                <div class="session-header-actions">
                    <a class="nav-btn" href="/api/runs/${encodeURIComponent(run.run_id)}/export" download>Export HTML</a>
                    <button type="button" id="postGithubBtn" class="nav-btn nav-btn-primary">Post Approved to GitHub PR</button>
                </div>
            </div>
            <div class="meta">
                <span class="meta-truncate" title="${esc(run.repo_path)}"><strong>CWD</strong> <code>${esc(run.repo_path)}</code></span>
                <span><strong>Target</strong> <code>${esc(run.target_label)}</code></span>
                <span><strong>Model</strong> <code>${esc(run.model)}</code></span>
                <span><strong>Eval Engine</strong> <code>${esc(run.eval_engine)}</code></span>
                <span><strong>Trace</strong> <code>${esc(run.trace_id || "-")}</code></span>
                <span><strong>Status</strong> <span class="meta-status status-complete">verified</span></span>
            </div>
            <nav class="report-tabs" aria-label="Session Views">
                <a href="${runHrefBase}" ${activeTab === "review" ? 'aria-current="page"' : ""}>Review</a>
                <a href="${runHrefBase}?tab=analysis" ${activeTab === "analysis" ? 'aria-current="page"' : ""}>Analysis &amp; Traces</a>
            </nav>
        </header>`;

        if (activeTab === "review") {
            const severities = ["all", "critical", "high", "medium", "low"];
            const categories = ["all", ...Array.from(new Set((run.findings || []).map((f) => f.category)))];

            const fileGroupsHtml = Array.from(groupsMap.entries()).map(([path, list]) => {
                const cardsHtml = list.map((f) => buildCommentCardHtml(f, {
                    obsMap,
                    runHrefBase,
                    showActions: true,
                    markState: marks[f.id] || "",
                })).join("");
                return `<details class="comment-file-group" open>
                    <summary class="comment-file-header">
                        <span class="chevron">${ICONS.chevronRight}</span>
                        <span class="file-path">${esc(path)}</span>
                        <span class="file-count-badge" data-comment-count>${list.length} comment${list.length === 1 ? "" : "s"}</span>
                    </summary>
                    <div class="comment-file-body">${cardsHtml}</div>
                </details>`;
            }).join("");

            const filesReviewedHtml = (run.diff_files || []).map((df) => {
                const p = df.new_path && df.new_path !== "/dev/null" ? df.new_path : df.old_path;
                return `<details class="file-accordion" data-pagination-item>
                    <summary class="file-accordion-header">
                        <span class="file-list-icon">${ICONS.file}</span>
                        <span class="file-path">${esc(p)}</span>
                        <span class="comment-badge">${esc(df.status)}</span>
                        <span class="file-count-badge">${(df.hunks || []).length} hunk${(df.hunks || []).length === 1 ? "" : "s"}</span>
                    </summary>
                    <div class="file-accordion-body">
                        <div class="tool-section"><pre>${esc(df.raw_diff || "No raw diff stored.")}</pre></div>
                    </div>
                </details>`;
            }).join("");

            viewMount.innerHTML = `${headerHtml}
            <div class="meta review-outcome">
                <span><strong>Verified</strong> ${m.verified_count ?? 0}</span>
                <span><strong>Hallucinations Caught</strong> ${caught}</span>
                <span><strong>Files</strong> ${m.files_changed ?? 0}</span>
                <span><strong>Rules Applied</strong> ${m.rules_applied ?? 0}</span>
                <span><strong>Duration</strong> ${esc(fmtDuration(m.duration_ms))}</span>
            </div>

            <section class="token-summary">
                <h3>Coverage &amp; Anti-Hallucination Gate</h3>
                <div class="token-stats">
                    <div class="token-item"><div class="token-label">Verified Findings</div><div class="token-value token-value-accent">${m.verified_count ?? 0}</div></div>
                    <div class="token-item"><div class="token-label">Hallucinations Caught</div><div class="token-value token-value-error">${caught}</div></div>
                    <div class="token-item"><div class="token-label">Ungrounded Dropped</div><div class="token-value">${m.quarantined_ungrounded ?? 0}</div></div>
                    <div class="token-item"><div class="token-label">Citation Dropped</div><div class="token-value">${m.quarantined_citation ?? 0}</div></div>
                    <div class="token-item"><div class="token-label">Eval / Fact Dropped</div><div class="token-value">${(m.quarantined_eval ?? 0) + (m.quarantined_fact_check ?? 0)}</div></div>
                    <div class="token-item"><div class="token-label">Memory Suppressed</div><div class="token-value">${m.suppressed_memory ?? 0}</div></div>
                </div>
            </section>

            <section class="token-summary">
                <h3>Token Usage &amp; Evals</h3>
                <div class="token-stats">
                    <div class="token-item"><div class="token-label">Total Tokens</div><div class="token-value">${fmtNum(m.total_tokens)}</div></div>
                    <div class="token-item"><div class="token-label">LLM Calls</div><div class="token-value">${fmtNum(m.llm_calls)}</div></div>
                    <div class="token-item"><div class="token-label">Avg Faithfulness</div><div class="token-value">${Number(m.avg_faithfulness || 0).toFixed(2)}</div></div>
                    <div class="token-item"><div class="token-label">Avg Groundedness</div><div class="token-value">${Number(m.avg_groundedness || 0).toFixed(2)}</div></div>
                    <div class="token-item"><div class="token-label">Observations</div><div class="token-value">${(run.observations || []).length}</div></div>
                    <div class="token-item"><div class="token-label">OTel Spans</div><div class="token-value">${(run.spans || []).length}</div></div>
                </div>
                <details class="token-breakdown">
                    <summary class="token-breakdown-toggle">
                        <span class="chevron-sm">${ICONS.chevronRight}</span>
                        <span>File &amp; Rule Breakdown</span>
                        <span class="file-count-badge">${fileStats.length} files</span>
                    </summary>
                    <div class="token-breakdown-body">
                        <table class="token-table">
                            <thead><tr><th>File</th><th>Diff Status</th><th>Matched Rule</th><th>Hunks</th><th>Verified</th><th>Quarantined</th><th>Faithfulness</th></tr></thead>
                            <tbody>${fileStats.map((fs) => `<tr>
                                <td><code>${esc(fs.path)}</code></td>
                                <td>${esc(fs.status)}</td>
                                <td><code>${esc(fs.rule)}</code></td>
                                <td>${fs.hunks}</td>
                                <td>${fs.verified}</td>
                                <td>${fs.quarantined}</td>
                                <td>${esc(fs.faithfulness)}</td>
                            </tr>`).join("") || '<tr><td colspan="7">No changed files recorded.</td></tr>'}</tbody>
                        </table>
                    </div>
                </details>
            </section>

            <section class="comments-section">
                <h3>Review Comments <span class="findings-count">(${m.verified_count ?? 0} verified · ${caught} quarantined · ${groupsMap.size} files)</span></h3>
                <div class="comments-toolbar">
                    <div class="toolbar-filters">
                        <div class="comment-filter-bar" role="group" aria-label="Gate filter">
                            <span class="comment-filter-label">Gate</span>
                            <button type="button" class="comment-filter-chip" data-filter-kind="gate" data-filter-value="all">All (${(run.findings || []).length})</button>
                            <button type="button" class="comment-filter-chip is-active" data-filter-kind="gate" data-filter-value="verified">Verified (${m.verified_count ?? 0})</button>
                            <button type="button" class="comment-filter-chip" data-filter-kind="gate" data-filter-value="quarantined">Quarantined (${caught})</button>
                        </div>
                        <div class="comment-filter-bar" role="group" aria-label="Severity filter">
                            <span class="comment-filter-label">Severity</span>
                            ${severities.map((sv) => `<button type="button" class="comment-filter-chip ${sv === "all" ? "is-active" : ""}" data-filter-kind="severity" data-filter-value="${sv}">${sv === "all" ? "All" : sv}</button>`).join("")}
                        </div>
                        <div class="comment-filter-bar" role="group" aria-label="Category filter">
                            <span class="comment-filter-label">Category</span>
                            ${categories.map((ct) => `<button type="button" class="comment-filter-chip ${ct === "all" ? "is-active" : ""}" data-filter-kind="category" data-filter-value="${ct}">${ct === "all" ? "All" : ct}</button>`).join("")}
                        </div>
                    </div>
                    <div class="marks-row">
                        <span class="comment-filter-label" data-marks-count aria-live="polite">0 marked, 0 hidden</span>
                        <div class="marks-actions">
                            <label class="marks-toggle"><input type="checkbox" data-hide-marked ${hideMarked ? "checked" : ""} /> Hide marked</label>
                            <button type="button" class="clear-marks-link" data-clear-all-marks>Clear all</button>
                        </div>
                    </div>
                </div>
                <div class="comment-groups">${fileGroupsHtml || '<p class="comment-filter-empty">No review findings recorded in this session.</p>'}</div>
                <p class="comment-filter-empty" data-comment-filter-empty hidden aria-live="polite">No comments match this filter.</p>
                ${pagerHtml("comments", "Review comments pages")}
            </section>

            <details class="file-accordion section-accordion">
                <summary class="file-accordion-header">
                    <span class="chevron">${ICONS.chevronRight}</span>
                    <span class="section-title">Files Reviewed</span>
                    <span class="file-count-badge">${(run.diff_files || []).length} files</span>
                </summary>
                <div class="file-accordion-body">${filesReviewedHtml || '<p class="empty-state-text">No diff files stored.</p>'}</div>
            </details>`;

            // Wire Review tab interactions (filters, pager, local marks, HITL actions, GitHub post)
            bindCommentFilteringAndHitl();
        } else {
            // ── Tab 2: Analysis & OTel Traces + Evidence Ledger ──
            const obsByTool = new Map();
            for (const o of run.observations || []) {
                if (!obsByTool.has(o.tool_name)) obsByTool.set(o.tool_name, []);
                obsByTool.get(o.tool_name).push(o);
            }
            const selectedObs = obsMap.get(selectedObsId) || run.observations?.[0] || null;
            const spans = run.spans || [];
            const maxDur = Math.max(1, ...spans.map((s) => Number(s.duration_ms || 0)));

            const evidenceGroupsHtml = Array.from(obsByTool.entries()).map(([tool, items]) => `
                <div class="evidence-group">
                    <h3>${esc(tool)} (${items.length})</h3>
                    <ul>${items.map((o) => `<li><a class="evidence-chip" data-observation-id="${esc(o.obs_id)}" href="${runHrefBase}?tab=analysis&evidence=${encodeURIComponent(o.obs_id)}" ${selectedObs && selectedObs.obs_id === o.obs_id ? 'aria-current="true"' : ""}>${esc(o.obs_id)}</a></li>`).join("")}</ul>
                </div>`).join("");

            const selectedObsHtml = selectedObs ? `
                <section id="evidence" class="evidence-detail card">
                    <div class="evidence-heading">
                        <h3>Observation <code>[[${esc(selectedObs.obs_id)}]]</code> · ${esc(selectedObs.tool_name)}</h3>
                        <span class="badge ${selectedObs.ok ? "veripr-status-verified" : "badge-error"}">${selectedObs.ok ? "OK" : esc(selectedObs.error_class || "Error")}</span>
                    </div>
                    <p class="evidence-note"><strong>Target:</strong> <code>${esc(selectedObs.target)}</code> &middot; ${esc(selectedObs.summary)}</p>
                    <pre class="evidence-excerpt">${esc(selectedObs.excerpt || selectedObs.summary || "No excerpt recorded.")}</pre>
                </section>` : '<p class="empty-state-text">No observations recorded in this session.</p>';

            const spansHtml = spans.map((s, idx) => `
                <details class="file-accordion" data-pagination-item>
                    <summary class="file-accordion-header">
                        <span class="chevron">${ICONS.chevronRight}</span>
                        <span class="request-label">Span #${idx + 1}: ${esc(s.name)}</span>
                        <span class="badge badge-duration">${Number(s.duration_ms || 0).toFixed(2)} ms</span>
                        <span class="badge ${s.status === "OK" ? "veripr-status-verified" : "badge-error"}">${esc(s.status)}</span>
                        <span style="margin-left:auto;"><span class="span-bar-wrap"><span class="span-bar" style="width:${Math.max(3, (Number(s.duration_ms || 0) / maxDur) * 100)}%"></span></span></span>
                    </summary>
                    <div class="file-accordion-body">
                        <div class="tool-section">
                            <div class="tool-section-label">Span Metadata &amp; OpenTelemetry Attributes</div>
                            <pre>${esc(JSON.stringify({ trace_id: s.trace_id, span_id: s.span_id, parent_span_id: s.parent_span_id, attributes: s.attributes }, null, 2))}</pre>
                        </div>
                    </div>
                </details>`).join("");

            viewMount.innerHTML = `${headerHtml}
            <article class="analysis-report">
                <h2>TraceAI &amp; Synthesis Report</h2>
                <dl class="analysis-facts">
                    <div><dt>Target</dt><dd><code>${esc(run.target_label)}</code></dd></div>
                    <div><dt>Eval Engine</dt><dd><code>${esc(run.eval_engine)}</code></dd></div>
                    <div><dt>Trace ID</dt><dd><code>${esc(run.trace_id || "-")}</code></dd></div>
                    <div><dt>Summary Citations Valid</dt><dd>${run.summary_citations_valid ? "Yes" : "Flagged"}</dd></div>
                    <div><dt>Observations</dt><dd>${(run.observations || []).length}</dd></div>
                    <div><dt>OTel Spans</dt><dd>${spans.length}</dd></div>
                </dl>
                <div class="analysis-prose">${renderMarkdownWithCitations(run.summary_markdown || "No summary prose recorded for this run.", obsMap, runHrefBase)}</div>
            </article>

            <details class="file-accordion section-accordion" open>
                <summary class="file-accordion-header">
                    <span class="chevron">${ICONS.chevronRight}</span>
                    <span class="section-title">Evidence Ledger (<code>[[obs-xxxxxx]]</code>)</span>
                    <span class="file-count-badge">${(run.observations || []).length} observations</span>
                </summary>
                <div class="file-accordion-body">
                    <div id="evidence-index">${evidenceGroupsHtml || '<p class="empty-state-text">No tool observations captured.</p>'}</div>
                    <div id="evidenceMount">${selectedObsHtml}</div>
                </div>
            </details>

            <details class="file-accordion section-accordion" id="analysis-conversations" open>
                <summary class="file-accordion-header">
                    <span class="chevron">${ICONS.chevronRight}</span>
                    <span class="section-title">OpenTelemetry &amp; Future AGI Trace Waterfall</span>
                    <span class="file-count-badge">${spans.length} spans</span>
                </summary>
                <div class="file-accordion-body">
                    <div class="conversations">${spansHtml || '<p class="empty-state-text">No OTel spans recorded.</p>'}</div>
                </div>
            </details>`;

            // Allow clicking evidence chips inline without full re-fetch
            viewMount.querySelectorAll("[data-observation-id]").forEach((chip) => {
                chip.addEventListener("click", (e) => {
                    e.preventDefault();
                    const obsId = chip.dataset.observationId;
                    const o = obsMap.get(obsId);
                    if (!o) return;
                    viewMount.querySelectorAll("[data-observation-id]").forEach((c) => {
                        if (c.dataset.observationId === obsId) c.setAttribute("aria-current", "true");
                        else c.removeAttribute("aria-current");
                    });
                    document.getElementById("evidenceMount").innerHTML = `<section id="evidence" class="evidence-detail card">
                        <div class="evidence-heading">
                            <h3>Observation <code>[[${esc(o.obs_id)}]]</code> · ${esc(o.tool_name)}</h3>
                            <span class="badge ${o.ok ? "veripr-status-verified" : "badge-error"}">${o.ok ? "OK" : esc(o.error_class || "Error")}</span>
                        </div>
                        <p class="evidence-note"><strong>Target:</strong> <code>${esc(o.target)}</code> &middot; ${esc(o.summary)}</p>
                        <pre class="evidence-excerpt">${esc(o.excerpt || o.summary || "No excerpt recorded.")}</pre>
                    </section>`;
                    document.getElementById("evidence")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
                });
            });
            if (queryParams.get("evidence")) {
                document.getElementById("evidence")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
            }
        }

        document.getElementById("postGithubBtn")?.addEventListener("click", async () => {
            const existingPr = document.getElementById("prRefInput").value.trim();
            const inferred = run.target_label.startsWith("github:") ? run.target_label.replace(/^github:/, "") : existingPr;
            const prRef = window.prompt("Enter GitHub PR (owner/repo#123 or URL):", inferred);
            if (!prRef) return;
            try {
                const res = await api(`/api/runs/${encodeURIComponent(run.run_id)}/post-github`, {
                    method: "POST",
                    body: JSON.stringify({ pr_ref: prRef.trim() }),
                });
                window.alert(res.message || "Posted approved findings to GitHub PR.");
            } catch (err) {
                window.alert(`GitHub post failed: ${err.message}`);
            }
        });

        function bindCommentFilteringAndHitl() {
            const filters = Array.from(viewMount.querySelectorAll(".comment-filter-chip[data-filter-kind]"));
            const groups = Array.from(viewMount.querySelectorAll(".comment-file-group"));
            const cards = Array.from(viewMount.querySelectorAll("[data-comment-card]"));
            const pager = document.getElementById("comments-pagination");
            const numbers = document.getElementById("comments-page-numbers");
            const emptyState = viewMount.querySelector("[data-comment-filter-empty]");
            const hideToggle = viewMount.querySelector("[data-hide-marked]");
            const marksCountEl = viewMount.querySelector("[data-marks-count]");
            const clearAllBtn = viewMount.querySelector("[data-clear-all-marks]");

            let activeGate = "verified";
            // If there are zero verified findings but quarantined findings exist, start on "all" so user sees something helpful!
            if (cards.length > 0 && !cards.some((c) => c.dataset.gate === "verified")) {
                activeGate = "all";
                filters.forEach((chip) => {
                    if (chip.dataset.filterKind === "gate") {
                        chip.classList.toggle("is-active", chip.dataset.filterValue === "all");
                    }
                });
            }
            let activeSeverity = "all";
            let activeCategory = "all";

            const matchesBase = (card) =>
                (activeGate === "all" || card.dataset.gate === activeGate) &&
                (activeSeverity === "all" || card.dataset.severity === activeSeverity) &&
                (activeCategory === "all" || card.dataset.category === activeCategory);

            const cardMatches = (card) => {
                const marked = Boolean(card.dataset.mark);
                return (!hideMarked || !marked) && matchesBase(card);
            };

            let commentsPager = null;
            if (cards.length && pager && numbers) {
                commentsPager = window.ocrPager({
                    rows: cards,
                    pager,
                    numbers,
                    pageSize: 20,
                    filter: cardMatches,
                    onRender: (state) => {
                        const visibleSet = new Set(state.visible);
                        const matchSet = new Set(state.filtered);
                        groups.forEach((grp) => {
                            const gCards = Array.from(grp.querySelectorAll("[data-comment-card]"));
                            const cnt = gCards.filter((c) => matchSet.has(c)).length;
                            grp.hidden = !gCards.some((c) => visibleSet.has(c));
                            const badge = grp.querySelector("[data-comment-count]");
                            if (badge) badge.textContent = `${cnt} comment${cnt === 1 ? "" : "s"}`;
                        });
                        let markedCount = 0;
                        let hiddenByMarks = 0;
                        cards.forEach((c) => {
                            if (!c.dataset.mark) return;
                            markedCount++;
                            if (hideMarked && matchesBase(c)) hiddenByMarks++;
                        });
                        if (emptyState) {
                            emptyState.hidden = state.visible.length !== 0;
                            emptyState.textContent = state.filtered.length === 0 && hiddenByMarks > 0
                                ? "All matching comments are hidden by marks."
                                : "No comments match this filter.";
                        }
                        if (marksCountEl) {
                            marksCountEl.textContent = `${markedCount} marked, ${hiddenByMarks} hidden`;
                        }
                    },
                });
            }

            filters.forEach((chip) => {
                chip.addEventListener("click", () => {
                    const kind = chip.dataset.filterKind;
                    const val = chip.dataset.filterValue;
                    if (kind === "gate") activeGate = val;
                    else if (kind === "severity") activeSeverity = activeSeverity === val ? "all" : val;
                    else activeCategory = activeCategory === val ? "all" : val;

                    filters.forEach((f) => {
                        const k = f.dataset.filterKind;
                        const activeVal = k === "gate" ? activeGate : (k === "severity" ? activeSeverity : activeCategory);
                        f.classList.toggle("is-active", f.dataset.filterValue === activeVal);
                    });
                    if (commentsPager) commentsPager.reset();
                });
            });

            viewMount.querySelectorAll("[data-set-mark]").forEach((btn) => {
                btn.addEventListener("click", () => {
                    const card = btn.closest("[data-comment-card]");
                    if (!card) return;
                    const fid = card.dataset.markId;
                    const state = btn.dataset.setMark;
                    if (state) {
                        marks[fid] = state;
                        card.dataset.mark = state;
                    } else {
                        delete marks[fid];
                        delete card.dataset.mark;
                    }
                    const chip = card.querySelector("[data-mark-chip]");
                    if (chip) {
                        chip.textContent = state;
                        chip.className = state ? `comment-badge mark-chip mark-${state}` : "comment-badge mark-chip";
                        chip.hidden = !state;
                    }
                    saveMarks(marks);
                    if (commentsPager) commentsPager.refresh();
                });
            });

            if (hideToggle) {
                hideToggle.addEventListener("change", () => {
                    hideMarked = hideToggle.checked;
                    try { localStorage.setItem("veripr-viewer-hide-marked", hideMarked ? "1" : "0"); } catch {}
                    if (commentsPager) commentsPager.refresh();
                });
            }

            if (clearAllBtn) {
                clearAllBtn.addEventListener("click", () => {
                    marks = {};
                    saveMarks(marks);
                    cards.forEach((card) => {
                        delete card.dataset.mark;
                        const chip = card.querySelector("[data-mark-chip]");
                        if (chip) { chip.textContent = ""; chip.hidden = true; }
                    });
                    if (commentsPager) commentsPager.refresh();
                });
            }

            viewMount.querySelectorAll("[data-hitl-decision]").forEach((btn) => {
                btn.addEventListener("click", async () => {
                    const fid = btn.dataset.findingId;
                    const decision = btn.dataset.hitlDecision;
                    const reason = decision === "rejected"
                        ? (window.prompt("Optional note saved to repo memory:") ?? "Dismissed by reviewer")
                        : "Approved by reviewer";
                    btn.disabled = true;
                    try {
                        await api(`/api/runs/${encodeURIComponent(run.run_id)}/findings/${encodeURIComponent(fid)}/decision`, {
                            method: "POST",
                            body: JSON.stringify({ decision, reason }),
                        });
                        await route();
                    } catch (err) {
                        btn.disabled = false;
                        window.alert(err.message);
                    }
                });
            });

            viewMount.querySelectorAll("[data-hitl-apply]").forEach((btn) => {
                btn.addEventListener("click", async () => {
                    const fid = btn.dataset.hitlApply;
                    btn.disabled = true;
                    try {
                        const res = await api(`/api/runs/${encodeURIComponent(run.run_id)}/findings/${encodeURIComponent(fid)}/apply`, {
                            method: "POST",
                        });
                        window.alert(res.message || "Patch applied.");
                        await route();
                    } catch (err) {
                        btn.disabled = false;
                        window.alert(err.message);
                    }
                });
            });
        }
    }

    // ── View 4: Session Compare ──
    async function renderCompare(repoId, queryParams) {
        document.body.className = "compare-page";
        const [repoData, compareData] = await Promise.all([
            api(`/api/repos/${encodeURIComponent(repoId)}/sessions`),
            api(`/api/compare?before=${encodeURIComponent(queryParams.get("before") || "")}&after=${encodeURIComponent(queryParams.get("after") || "")}&scope=${encodeURIComponent(queryParams.get("scope") || "verified")}`),
        ]);
        const sessions = repoData.sessions || [];
        const before = compareData.before;
        const after = compareData.after;
        navCrumbs.innerHTML = `<span class="sep">/</span><a class="crumb-link" href="#/r/${encodeURIComponent(repoId)}">${esc(compareData.repo_name)}</a><span class="sep">/</span><span class="current">Compare</span>`;

        const bucketClass = {
            new: "bucket-new",
            persisting: "bucket-persisting",
            resolved: "bucket-resolved",
            not_reviewed: "bucket-not-reviewed",
        };

        const bucketsHtml = (compareData.buckets || []).map((b) => {
            const listHtml = (b.findings || []).length
                ? b.findings.map((f) => buildCommentCardHtml(f, { showActions: false })).join("")
                : `<p class="empty-state-text" style="padding:0.5rem 0;color:var(--text-muted);">No ${esc(b.title.toLowerCase())} findings.</p>`;
            return `<section class="compare-bucket ${bucketClass[b.key] || ""}">
                <h3 class="compare-bucket-title">
                    <span class="bucket-dot" aria-hidden="true"></span>
                    <span>${esc(b.title)} (${(b.findings || []).length})</span>
                </h3>
                ${listHtml}
            </section>`;
        }).join("");

        const opt = (selectedId) => sessions.map((s) => `<option value="${esc(s.run_id)}" ${s.run_id === selectedId ? "selected" : ""}>${esc(trunc(s.run_id, 14))} · ${esc(s.target_label)} (${esc(fmtDate(s.created_at))})</option>`).join("");

        viewMount.innerHTML = `<header class="session-header">
            <div class="page-heading">
                <a class="back-link" href="#/r/${encodeURIComponent(repoId)}" aria-label="Back to sessions">${ICONS.chevronLeft}</a>
                <h2>Compare Sessions</h2>
            </div>
            <div class="meta">
                <span><strong>Before</strong> <code>${esc(trunc(before.run_id, 14))}</code> (${esc(before.target_label)})</span>
                <span><strong>After</strong> <code>${esc(trunc(after.run_id, 14))}</code> (${esc(after.target_label)})</span>
                <span><strong>Mode</strong> <code>${esc(after.mode)}</code></span>
            </div>
        </header>
        <div class="compare-controls">
            <label>Before <select id="compareBeforeSelect">${opt(before.run_id)}</select></label>
            <label>After <select id="compareAfterSelect">${opt(after.run_id)}</select></label>
            <button type="button" id="applyCompareBtn" class="nav-btn nav-btn-primary">Update Comparison</button>
        </div>
        ${compareData.warning ? `<div class="compare-warning">${esc(compareData.warning)}</div>` : ""}
        ${bucketsHtml}`;

        document.getElementById("applyCompareBtn").addEventListener("click", () => {
            const b = document.getElementById("compareBeforeSelect").value;
            const a = document.getElementById("compareAfterSelect").value;
            window.location.hash = `#/r/${encodeURIComponent(repoId)}/compare?before=${encodeURIComponent(b)}&after=${encodeURIComponent(a)}`;
        });
    }

    // ── Router ──
    async function route() {
        const rawHash = window.location.hash || "#/";
        const stripped = rawHash.startsWith("#") ? rawHash.slice(1) : rawHash;
        const [pathPart, queryPart = ""] = stripped.split("?");
        const query = new URLSearchParams(queryPart);
        const segments = pathPart.split("/").filter(Boolean).map(decodeURIComponent);

        try {
            if (segments[0] === "r" && segments.length === 2) {
                await renderSessions(segments[1]);
            } else if (segments[0] === "r" && segments.length === 3 && segments[2] === "compare") {
                await renderCompare(segments[1], query);
            } else if (segments[0] === "r" && segments.length >= 3) {
                await renderSessionDetail(segments[1], segments[2], query);
            } else {
                await renderRepos();
            }
        } catch (err) {
            navCrumbs.innerHTML = "";
            viewMount.innerHTML = `<div class="empty-state">
                <p class="empty-state-text" style="color:var(--danger);font-weight:600;">${esc(err.message)}</p>
                <p style="margin-top:0.75rem;"><a href="#/" class="nav-btn">Back to Repositories</a></p>
            </div>`;
        }
    }

    window.addEventListener("hashchange", route);
    refreshHealth();
    route();
})();
