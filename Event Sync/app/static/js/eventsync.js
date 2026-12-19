/* EventSync Real-Time SSE Client, Countdown Timers & Retry-Safe Actions */

(function () {
    "use strict";

    const cfg = window.EVENTSYNC_CONFIG || {};
    const csrfToken = cfg.csrfToken || "";
    let eventSource = null;
    let lastSuccessfulSyncMs = Date.now();
    let simulatedOffline = false;
    let lastIdemKey = generateIdemKey();

    function generateIdemKey() {
        if (window.crypto && window.crypto.randomUUID) {
            return "idem-" + window.crypto.randomUUID();
        }
        return "idem-" + Date.now() + "-" + Math.random().toString(16).slice(2, 10);
    }

    function escapeHtml(value) {
        const div = document.createElement("div");
        div.textContent = value == null ? "" : String(value);
        return div.innerHTML;
    }

    function formatUtcShort(isoStr) {
        if (!isoStr) return "--:--:--";
        const d = new Date(isoStr);
        if (Number.isNaN(d.getTime())) return isoStr;
        return d.toISOString().slice(11, 19) + " UTC";
    }

    function setSyncState(mode, serverTimeIso) {
        const pill = document.getElementById("sync-pill");
        const modeText = document.getElementById("sync-mode-text");
        const lastSyncEl = document.getElementById("last-sync-text");
        const staleBanner = document.getElementById("stale-banner");
        const staleDetail = document.getElementById("stale-detail");

        if (!pill || !modeText) return;
        pill.classList.remove("is-stale", "is-disconnected", "is-polling");

        if (mode === "live") {
            lastSuccessfulSyncMs = Date.now();
            modeText.textContent = "LIVE · SSE";
            if (serverTimeIso && lastSyncEl) {
                lastSyncEl.textContent = formatUtcShort(serverTimeIso);
            }
            if (staleBanner) staleBanner.classList.remove("is-visible");
        } else if (mode === "polling") {
            lastSuccessfulSyncMs = Date.now();
            pill.classList.add("is-polling");
            modeText.textContent = "LIVE · POLLING";
            if (serverTimeIso && lastSyncEl) {
                lastSyncEl.textContent = formatUtcShort(serverTimeIso);
            }
            if (staleBanner) staleBanner.classList.remove("is-visible");
        } else {
            pill.classList.add("is-disconnected");
            modeText.textContent = "DISCONNECTED · STALE";
            if (staleBanner) {
                staleBanner.classList.add("is-visible");
                const ageSec = Math.max(0, Math.floor((Date.now() - lastSuccessfulSyncMs) / 1000));
                if (staleDetail) {
                    staleDetail.textContent =
                        "Live stream interrupted (" +
                        ageSec +
                        "s since last verified update). Displayed counts may be stale until connection recovers.";
                }
            }
        }
    }

    // Monitor staleness every second + update countdown timers
    setInterval(function () {
        const ageSec = Math.floor((Date.now() - lastSuccessfulSyncMs) / 1000);
        const ageEl = document.getElementById("sync-age-text");
        if (ageEl) {
            ageEl.textContent = ageSec + "s ago";
        }
        if (ageSec >= 18 || simulatedOffline) {
            setSyncState("disconnected");
        }
        tickCodeCountdowns();
    }, 1000);

    function tickCodeCountdowns() {
        const nodes = document.querySelectorAll("[data-expires-at]");
        const nowMs = Date.now();
        nodes.forEach(function (el) {
            const status = el.getAttribute("data-code-status");
            if (status !== "active") return;
            const expMs = Date.parse(el.getAttribute("data-expires-at") || "");
            if (Number.isNaN(expMs)) return;
            const rem = Math.max(0, Math.floor((expMs - nowMs) / 1000));
            if (rem === 0) {
                el.textContent = "EXPIRED";
                el.classList.remove("status-active");
                el.classList.add("status-expired");
            } else {
                const m = Math.floor(rem / 60);
                const s = String(rem % 60).padStart(2, "0");
                el.textContent = m + ":" + s + " left";
            }
        });
    }

    function currentFilterQuery() {
        const form = document.getElementById("filter-form");
        if (!form) return "";
        const params = new URLSearchParams(new FormData(form));
        return "?" + params.toString();
    }

    async function refreshSnapshot() {
        if (simulatedOffline) return;
        try {
            const resp = await fetch("/api/live-summary" + currentFilterQuery(), {
                headers: { Accept: "application/json" },
                credentials: "same-origin",
            });
            if (!resp.ok) {
                setSyncState("disconnected");
                return;
            }
            const data = await resp.json();
            if (!data.ok) return;
            renderSnapshot(data);
            setSyncState(eventSource && eventSource.readyState === 1 ? "live" : "polling", data.server_time);
        } catch (_err) {
            setSyncState("disconnected");
        }
    }

    function renderSnapshot(data) {
        const kpiChecked = document.getElementById("kpi-checked-in");
        const kpiCap = document.getElementById("kpi-capacity");
        const kpiLive = document.getElementById("kpi-live-sessions");
        const kpiAudit = document.getElementById("kpi-audit-count");

        if (kpiChecked) kpiChecked.textContent = data.totals.checked_in;
        if (kpiCap) kpiCap.textContent = data.totals.capacity;
        if (kpiLive) kpiLive.textContent = data.totals.live_sessions;
        if (kpiAudit) kpiAudit.textContent = data.audit_entries.length;

        const tabChk = document.getElementById("tab-count-checkins");
        const tabCodes = document.getElementById("tab-count-codes");
        const tabAudit = document.getElementById("tab-count-audit");
        if (tabChk) tabChk.textContent = (data.checkins || []).length;
        if (tabCodes) tabCodes.textContent = (data.codes || []).length;
        if (tabAudit) tabAudit.textContent = (data.audit_entries || []).length;

        renderSessions(data.sessions || []);
        syncSessionSelects(data.sessions || []);
        renderCodes(data.codes || []);
        renderCheckins(data.checkins || []);
        renderAudits(data.audit_entries || []);
    }

    function syncSessionSelects(sessions) {
        ["checkin-session-select", "reg-session", "f-session"].forEach(function (selectId) {
            const sel = document.getElementById(selectId);
            if (!sel) return;
            const prevVal = sel.value;
            const includeAll = selectId === "f-session";
            let html = includeAll ? '<option value="">All Sessions</option>' : "";
            sessions.forEach(function (s) {
                const suffix =
                    selectId === "reg-session"
                        ? " (" + s.token_ttl_seconds + "s TTL)"
                        : selectId === "checkin-session-select"
                        ? " (" + s.status + ")"
                        : "";
                html += `<option value="${escapeHtml(s.id)}">${escapeHtml(s.id)} · ${escapeHtml(s.title)}${escapeHtml(suffix)}</option>`;
            });
            sel.innerHTML = html;
            if (prevVal && Array.from(sel.options).some(function (o) { return o.value === prevVal; })) {
                sel.value = prevVal;
            }
        });
    }

    function renderSessions(sessions) {
        const grid = document.getElementById("sessions-grid");
        if (!grid) return;
        if (!sessions.length) {
            grid.innerHTML = '<div class="empty-state">No workshop sessions configured yet.</div>';
            return;
        }
        const isOrganizer = cfg.userRole === "organizer";
        grid.innerHTML = sessions
            .map(function (s) {
                const isFull = s.verified_count >= s.max_seats;
                const isHigh = s.fill_pct >= 75 && !isFull;
                const fillClass = isFull ? "is-full" : isHigh ? "is-high" : "";
                return `
                <div class="session-card is-${escapeHtml(s.status)}">
                    <div style="display:flex;justify-content:space-between;align-items:center;gap:0.5rem;">
                        <span class="mono" style="font-size:0.72rem;color:var(--text-secondary);font-weight:700;">${escapeHtml(s.id)} · ${escapeHtml(s.room)}</span>
                        <span class="status-pill status-${escapeHtml(s.status)}">${escapeHtml(s.status)}</span>
                    </div>
                    <div style="font-family:var(--font-display);font-weight:800;font-size:0.98rem;">${escapeHtml(s.title)}</div>
                    <div style="font-size:0.76rem;color:var(--text-secondary);">Lead: <strong style="color:var(--text-primary);">${escapeHtml(s.instructor)}</strong> · TTL <span class="mono">${escapeHtml(s.token_ttl_seconds)}s</span></div>
                    <div style="display:flex;justify-content:space-between;align-items:baseline;margin-top:0.15rem;">
                        <span class="mono" style="font-size:1.15rem;font-weight:800;">${s.verified_count} / ${s.max_seats} <span style="font-size:0.74rem;color:var(--text-secondary);font-weight:500;">(${s.fill_pct}%)</span></span>
                        <span class="mono" style="font-size:0.72rem;color:${isFull ? "#fda4af" : "var(--text-secondary)"};">${isFull ? "FULL" : s.remaining_seats + " left"} · ${s.active_tokens_count} active</span>
                    </div>
                    <div class="meter-track" aria-label="Capacity gauge">
                        <div class="meter-fill ${fillClass}" style="width:${s.fill_pct}%;"></div>
                    </div>
                    <div style="display:flex;gap:0.35rem;flex-wrap:wrap;margin-top:0.3rem;padding-top:0.45rem;border-top:1px solid var(--border-subtle);">
                        <button type="button" class="btn btn-sm" onclick="window.EventSyncApp.filterBySession('${escapeHtml(s.id)}')">Filter Roster</button>
                        ${isOrganizer ? `
                        ${s.status !== "live" ? `<button type="button" class="btn btn-sm btn-emerald" onclick="window.EventSyncApp.updateSession('${escapeHtml(s.id)}', 'live')">Set Live</button>` : ""}
                        ${s.status === "live" ? `<button type="button" class="btn btn-sm" onclick="window.EventSyncApp.updateSession('${escapeHtml(s.id)}', 'closed')">Close</button>` : ""}
                        <button type="button" class="btn btn-sm" onclick="window.EventSyncApp.bumpCapacity('${escapeHtml(s.id)}', ${s.max_seats + 5})">+5 Seats</button>
                        <button type="button" class="btn btn-sm" onclick="window.EventSyncApp.setTTL('${escapeHtml(s.id)}', ${s.token_ttl_seconds === 20 ? 120 : 20})">${s.token_ttl_seconds === 20 ? "TTL 120s" : "TTL 20s"}</button>
                        ` : ""}
                    </div>
                </div>`;
            })
            .join("");
    }

    function renderCodes(codes) {
        const tbody = document.getElementById("codes-tbody");
        if (!tbody) return;
        if (!codes.length) {
            tbody.innerHTML = '<tr><td colspan="6"><div class="empty-state">No participant tokens match the active filter.</div></td></tr>';
            return;
        }
        const canCheckin = cfg.userRole === "volunteer" || cfg.userRole === "organizer";
        const isOrganizer = cfg.userRole === "organizer";
        tbody.innerHTML = codes
            .map(function (c) {
                const eff = c.effective_status || c.status;
                const loadBtn =
                    canCheckin && eff === "active"
                        ? `<button type="button" class="btn btn-sm btn-primary" onclick="window.EventSyncApp.loadIntoKiosk('${escapeHtml(c.token_code)}', '${escapeHtml(c.session_id)}')">Use in Kiosk</button>`
                        : "";
                const revBtn =
                    isOrganizer && c.status === "active"
                        ? `<button type="button" class="btn btn-sm btn-vermilion" onclick="window.EventSyncApp.revokeCode('${escapeHtml(c.id)}')">Revoke</button>`
                        : "";
                const timerText =
                    eff === "active"
                        ? `${Math.floor(c.seconds_remaining / 60)}:${String(c.seconds_remaining % 60).padStart(2, "0")} left`
                        : eff.toUpperCase();
                return `
                <tr>
                    <td class="mono" style="font-weight:700;">${escapeHtml(c.token_code)}</td>
                    <td><strong>${escapeHtml(c.display_alias)}</strong><br><span class="mono" style="font-size:0.73rem;color:var(--text-secondary);">${escapeHtml(c.student_ref)} · ${escapeHtml(c.batch)}</span></td>
                    <td class="mono" style="font-size:0.75rem;">${escapeHtml(c.session_id)}</td>
                    <td><span class="status-pill status-${escapeHtml(eff)}" data-code-status="${escapeHtml(eff)}" data-expires-at="${escapeHtml(c.expires_at)}">${escapeHtml(timerText)}</span></td>
                    <td class="mono" style="font-size:0.74rem;color:var(--text-secondary);">${formatUtcShort(c.issued_at)}</td>
                    <td style="white-space:nowrap;display:flex;gap:0.3rem;">${loadBtn}${revBtn}</td>
                </tr>`;
            })
            .join("");
    }

    function renderCheckins(checkins) {
        const tbody = document.getElementById("checkins-tbody");
        if (!tbody) return;
        if (!checkins.length) {
            tbody.innerHTML = '<tr><td colspan="6"><div class="empty-state">No verified check-ins recorded for this filter yet.</div></td></tr>';
            return;
        }
        tbody.innerHTML = checkins
            .map(function (chk) {
                return `
                <tr>
                    <td class="mono" style="font-weight:700;">${escapeHtml(chk.id)}</td>
                    <td><strong>${escapeHtml(chk.display_alias)}</strong> <span class="mono" style="font-size:0.74rem;">(${escapeHtml(chk.student_ref)})</span></td>
                    <td class="mono">${escapeHtml(chk.session_id)}</td>
                    <td class="mono">${escapeHtml(chk.token_code)}</td>
                    <td class="mono">${escapeHtml(chk.kiosk_id)}</td>
                    <td class="mono" style="font-size:0.74rem;">${formatUtcShort(chk.checked_in_at)}</td>
                </tr>`;
            })
            .join("");
    }

    function renderAudits(entries) {
        const tbody = document.getElementById("audit-tbody");
        if (!tbody) return;
        if (!entries.length) {
            tbody.innerHTML = '<tr><td colspan="6"><div class="empty-state">No audit records match your filter.</div></td></tr>';
            return;
        }
        tbody.innerHTML = entries
            .map(function (a) {
                return `
                <tr>
                    <td class="mono" style="font-size:0.73rem;color:var(--text-secondary);">${formatUtcShort(a.created_at)}</td>
                    <td><strong>${escapeHtml(a.actor_name)}</strong><br><span class="mono" style="font-size:0.7rem;color:var(--text-muted);">${escapeHtml(a.actor_role)}</span></td>
                    <td class="mono" style="font-weight:700;font-size:0.75rem;">${escapeHtml(a.action)}</td>
                    <td><span class="status-pill status-${escapeHtml(a.result)}">${escapeHtml(a.result)}</span></td>
                    <td style="font-size:0.78rem;">${escapeHtml(a.detail)}</td>
                    <td class="mono" style="font-size:0.69rem;color:var(--text-muted);">${escapeHtml(a.old_state)} → ${escapeHtml(a.new_state)}</td>
                </tr>`;
            })
            .join("");
    }

    function connectSSE() {
        if (simulatedOffline || !document.getElementById("sync-pill")) return;
        if (eventSource) {
            eventSource.close();
        }
        eventSource = new EventSource("/api/stream");
        eventSource.addEventListener("connected", function (ev) {
            const payload = JSON.parse(ev.data || "{}");
            setSyncState("live", payload.server_time);
        });
        eventSource.addEventListener("heartbeat", function (ev) {
            const payload = JSON.parse(ev.data || "{}");
            setSyncState("live", payload.server_time);
        });
        eventSource.addEventListener("state_changed", function (ev) {
            const payload = JSON.parse(ev.data || "{}");
            setSyncState("live", payload.server_time);
            refreshSnapshot();
        });
        eventSource.onerror = function () {
            setSyncState("disconnected");
        };
    }

    function showFeedback(boxId, kind, msg) {
        const box = document.getElementById(boxId);
        if (!box) return;
        box.className = "feedback-box is-visible " + (kind === "ok" ? "feedback-ok" : kind === "warn" ? "feedback-warn" : "feedback-err");
        box.textContent = msg;
    }

    function renderIssuedPass(code) {
        const holder = document.getElementById("issued-pass-holder");
        if (!holder) return;
        let bars = "";
        for (let i = 0; i < 28; i++) {
            const w = ((code.token_code.charCodeAt(i % code.token_code.length) + i) % 3) + 1;
            bars += `<span style="width:${w}px;"></span>`;
        }
        holder.innerHTML = `
        <div class="boarding-pass">
            <div style="display:flex;justify-content:space-between;align-items:center;">
                <span class="mono" style="font-size:0.7rem;font-weight:700;">SHORT-LIVED WORKSHOP PASS</span>
                <span class="status-pill status-active" data-code-status="active" data-expires-at="${escapeHtml(code.expires_at)}">${code.ttl_seconds}s TTL</span>
            </div>
            <div class="pass-code-big">${escapeHtml(code.token_code)}</div>
            <div style="font-size:0.8rem;"><strong>${escapeHtml(code.display_alias)}</strong> · <span class="mono">${escapeHtml(code.student_ref)}</span> (${escapeHtml(code.batch)})</div>
            <div class="mono" style="font-size:0.72rem;color:var(--text-secondary);">Session: ${escapeHtml(code.session_id)} · Expires ${formatUtcShort(code.expires_at)}</div>
            <div class="barcode-bars">${bars}</div>
        </div>`;
    }

    async function apiPost(url, method, body) {
        const resp = await fetch(url, {
            method: method,
            headers: {
                "Content-Type": "application/json",
                "X-CSRFToken": csrfToken,
                Accept: "application/json",
            },
            credentials: "same-origin",
            body: JSON.stringify(body),
        });
        const data = await resp.json();
        return { ok: resp.ok, status: resp.status, data: data };
    }

    function wireForms() {
        const registerForm = document.getElementById("register-form");
        if (registerForm) {
            registerForm.addEventListener("submit", async function (e) {
                e.preventDefault();
                const fd = new FormData(registerForm);
                const payload = Object.fromEntries(fd.entries());
                const res = await apiPost("/api/register", "POST", payload);
                if (res.ok) {
                    showFeedback("register-feedback", "ok", "Issued pass " + res.data.code.token_code + " (" + res.data.code.ttl_seconds + "s TTL).");
                    renderIssuedPass(res.data.code);
                    const tokenInput = document.getElementById("checkin-token-input");
                    if (tokenInput && !tokenInput.value) {
                        tokenInput.value = res.data.code.token_code;
                    }
                    refreshSnapshot();
                } else {
                    showFeedback("register-feedback", "err", "[" + (res.data.code || res.status) + "] " + res.data.error);
                }
            });
        }

        const checkinForm = document.getElementById("checkin-form");
        if (checkinForm) {
            const idemInput = document.getElementById("checkin-idem-key");
            if (idemInput) idemInput.value = lastIdemKey;

            checkinForm.addEventListener("submit", async function (e) {
                e.preventDefault();
                const submitter = e.submitter;
                const isRetrySame = submitter && submitter.id === "btn-retry-idem";
                if (!isRetrySame) {
                    lastIdemKey = generateIdemKey();
                }
                if (idemInput) idemInput.value = lastIdemKey;

                const fd = new FormData(checkinForm);
                const payload = Object.fromEntries(fd.entries());
                payload.idempotency_key = lastIdemKey;

                const res = await apiPost("/api/checkin", "POST", payload);
                if (res.ok) {
                    const chk = res.data.checkin;
                    if (res.data.idempotent_replay) {
                        showFeedback(
                            "checkin-feedback",
                            "warn",
                            "IDEMPOTENT REPLAY: Key matched existing check-in " + chk.id + " (" + chk.student_ref + "). Count kept at " + chk.checked_in_count + "/" + chk.max_seats + "."
                        );
                    } else {
                        showFeedback(
                            "checkin-feedback",
                            "ok",
                            "CHECKED IN: " + chk.student_ref + " (" + chk.display_alias + ") at " + chk.kiosk_id + " -> " + chk.checked_in_count + "/" + chk.max_seats + " seats."
                        );
                    }
                    refreshSnapshot();
                } else {
                    showFeedback("checkin-feedback", "err", "REJECTED [" + (res.data.code || res.status) + "]: " + res.data.error);
                    refreshSnapshot();
                }
            });
        }

        const createSessionForm = document.getElementById("create-session-form");
        if (createSessionForm) {
            createSessionForm.addEventListener("submit", async function (e) {
                e.preventDefault();
                const fd = new FormData(createSessionForm);
                const payload = Object.fromEntries(fd.entries());
                const res = await apiPost("/api/sessions", "POST", payload);
                if (res.ok) {
                    showFeedback("session-create-feedback", "ok", "Created session " + res.data.session.id + " (" + res.data.session.title + ").");
                    createSessionForm.reset();
                    refreshSnapshot();
                } else {
                    showFeedback("session-create-feedback", "err", "[" + (res.data.code || res.status) + "] " + res.data.error);
                }
            });
        }

        const filterForm = document.getElementById("filter-form");
        if (filterForm) {
            filterForm.addEventListener("submit", function (e) {
                e.preventDefault();
                refreshSnapshot();
            });
        }

        const toggleOfflineBtn = document.getElementById("btn-toggle-stale");
        if (toggleOfflineBtn) {
            toggleOfflineBtn.addEventListener("click", function () {
                simulatedOffline = !simulatedOffline;
                if (simulatedOffline) {
                    if (eventSource) eventSource.close();
                    toggleOfflineBtn.textContent = "Restore Live Sync";
                    setSyncState("disconnected");
                } else {
                    toggleOfflineBtn.textContent = "Simulate Disconnect";
                    connectSSE();
                    refreshSnapshot();
                }
            });
        }

        const reconnectBtn = document.getElementById("btn-reconnect-now");
        if (reconnectBtn) {
            reconnectBtn.addEventListener("click", function () {
                simulatedOffline = false;
                if (toggleOfflineBtn) toggleOfflineBtn.textContent = "Simulate Disconnect";
                connectSSE();
                refreshSnapshot();
            });
        }
    }

    window.EventSyncApp = {
        loadIntoKiosk: function (tokenCode, sessionId) {
            const tokenEl = document.getElementById("checkin-token-input");
            const sessEl = document.getElementById("checkin-session-select");
            if (tokenEl) tokenEl.value = tokenCode;
            if (sessEl && sessionId) sessEl.value = sessionId;
            if (tokenEl) tokenEl.focus();
        },
        revokeCode: async function (codeId) {
            const res = await apiPost("/api/codes/" + encodeURIComponent(codeId) + "/revoke", "POST", {
                reason: "Revoked from Organizer desk",
            });
            if (res.ok) {
                refreshSnapshot();
            } else {
                alert(res.data.error || "Unable to revoke code.");
            }
        },
        updateSession: async function (sessionId, newStatus) {
            const res = await apiPost("/api/sessions/" + encodeURIComponent(sessionId), "PATCH", {
                status: newStatus,
            });
            if (res.ok) refreshSnapshot();
        },
        bumpCapacity: async function (sessionId, newMax) {
            const res = await apiPost("/api/sessions/" + encodeURIComponent(sessionId), "PATCH", {
                max_seats: newMax,
            });
            if (res.ok) refreshSnapshot();
        },
        setTTL: async function (sessionId, ttlSeconds) {
            const res = await apiPost("/api/sessions/" + encodeURIComponent(sessionId), "PATCH", {
                token_ttl_seconds: ttlSeconds,
            });
            if (res.ok) refreshSnapshot();
        },
        switchTab: function (paneId, btnEl) {
            document.querySelectorAll("#pane-checkins, #pane-codes, #pane-audit").forEach(function (el) {
                el.classList.remove("is-active");
            });
            document.querySelectorAll(".ledger-tab").forEach(function (el) {
                el.classList.remove("is-active");
            });
            const pane = document.getElementById(paneId);
            if (pane) pane.classList.add("is-active");
            if (btnEl) btnEl.classList.add("is-active");
        },
        switchDeckPane: function (paneId, btnEl) {
            document.querySelectorAll("#deck-pass, #deck-session").forEach(function (el) {
                el.classList.remove("is-active");
            });
            document.querySelectorAll(".mini-tab").forEach(function (el) {
                el.classList.remove("is-active");
            });
            const pane = document.getElementById(paneId);
            if (pane) pane.classList.add("is-active");
            if (btnEl) btnEl.classList.add("is-active");
        },
        filterBySession: function (sessionId) {
            const sel = document.getElementById("f-session");
            if (sel) sel.value = sessionId;
            refreshSnapshot();
        },
        resetFilters: function () {
            const form = document.getElementById("filter-form");
            if (form) form.reset();
            const sel = document.getElementById("f-session");
            if (sel) sel.value = "";
            refreshSnapshot();
        },
    };

    document.addEventListener("DOMContentLoaded", function () {
        wireForms();
        connectSSE();
        tickCodeCountdowns();
    });
})();
