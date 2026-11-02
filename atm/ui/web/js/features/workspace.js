window.ATM = window.ATM || {};
window.ATM.features = window.ATM.features || {};

/**
 * ATM.Workspace
 * Architecture Rule 6: Manage Lifecycle (open, mount, leave, destroy)
 */
(function() {
    let currentGame = null;
    let currentFetchCtrl = null;

    const t = (k, p) => (window.ATM.i18n ? window.ATM.i18n.t(k, p) : k);

    function open(gameId) {
        if (window.ATM.navigation) {
            window.ATM.navigation.showWorkspace(gameId);
        }
        
        if (currentFetchCtrl) currentFetchCtrl.abort();
        currentFetchCtrl = new AbortController();
        
        // Fetch game details to show in header
        window.ATM.api.get(`games`, { signal: currentFetchCtrl.signal })
            .then(data => {
                if (!document.getElementById('workspace-container')) return; // View changed
                
                const game = data.games.find(g => g.id === gameId);
                if (game) {
                    currentGame = game;
                    const titleEl = document.getElementById('workspace-title');
                    const subtitleEl = document.getElementById('workspace-subtitle');
                    if (titleEl) {
                        titleEl.removeAttribute('data-i18n');
                        titleEl.textContent = game.game_name || 'Unknown Game';
                    }
                    if (subtitleEl) {
                        subtitleEl.removeAttribute('data-i18n');
                        subtitleEl.replaceChildren();
                        const engineLabel = document.createElement('span');
                        engineLabel.setAttribute('data-i18n', 'workspace.engine_label');
                        engineLabel.textContent = t('workspace.engine_label');
                        subtitleEl.appendChild(engineLabel);

                        const engineSpan = document.createElement('span');
                        engineSpan.className = 'engine-badge';
                        engineSpan.dataset.engine = game.engine || 'Unknown';
                        engineSpan.textContent = game.engine === 'Bakin' ? 'Bakin (BETA)' : (game.engine || 'Unknown');
                        subtitleEl.appendChild(engineSpan);

                        subtitleEl.appendChild(document.createTextNode(' \u00a0|\u00a0 '));

                        const transLabel = document.createElement('span');
                        transLabel.setAttribute('data-i18n', 'workspace.translator_label');
                        transLabel.textContent = t('workspace.translator_label');
                        subtitleEl.appendChild(transLabel);

                        const transSpan = document.createElement('span');
                        transSpan.className = 'engine-badge translator-badge';
                        transSpan.textContent = game.translator || 'Google';
                        subtitleEl.appendChild(transSpan);
                    }
                    
                    mount(game);
                } else {
                    console.error("Game not found in library");
                    leave();
                }
            })
            .catch(err => {
                console.error("Failed to fetch game details:", err);
            });
    }

    function mount(game) {
        const container = document.getElementById('workspace-container');
        if (!container) return;
        
        const template = document.getElementById('workspace-shell-template');
        if (!template) {
            console.error("Missing workspace-shell-template");
            return;
        }
        
        const clone = template.content.cloneNode(true);
                const dockStatusText = clone.querySelector('.workspace-status-text');
        if (dockStatusText) dockStatusText.id = `workspace-status-text-${game.id}`;

        const dockPercentText = clone.querySelector('.workspace-percent-text');
        if (dockPercentText) dockPercentText.id = `workspace-percent-text-${game.id}`;
        
        const dockProgressBar = clone.querySelector('.workspace-progress-bar');
        if (dockProgressBar) dockProgressBar.id = `workspace-progress-bar-${game.id}`;

        const btnRefresh = clone.querySelector('.btn-refresh-workspace');
        if (btnRefresh) {
            const needsSync = localStorage.getItem('atm_needs_sync_' + String(game.id)) === 'true';
            if (needsSync) {
                btnRefresh.classList.add('heartbeat-neon-red', 'btn-needs-sync');
            } else {
                btnRefresh.classList.remove('heartbeat-neon-red', 'btn-needs-sync');
            }
            btnRefresh.addEventListener('click', () => {
                if (!currentGame) return;
                const i18n = window.ATM.i18n;
                const confirmMsg = i18n ? i18n.t('confirm.sync_translation') : 'Sync translation data?';
                
                if (window.ATM.Modals && window.ATM.Modals.confirm) {
                    window.ATM.Modals.confirm(confirmMsg).then(agreed => {
                        if (!agreed) return;
                        doSync();
                    });
                } else {
                    if (!confirm(confirmMsg)) return;
                    doSync();
                }

                function doSync() {
                    if (!currentGame) return;
                    btnRefresh.classList.remove('heartbeat-neon-red', 'btn-needs-sync');
                    const gameId = currentGame.id;
                    const statusText = document.getElementById(`workspace-status-text-${gameId}`);
                    const percentText = document.getElementById(`workspace-percent-text-${gameId}`);
                    const progressBar = document.getElementById(`workspace-progress-bar-${gameId}`);
                    
                    if (statusText && percentText) {
                        statusText.textContent = i18n ? i18n.t('workspace.refreshing') : 'Syncing...';
                        statusText.style.color = '#8b5cf6';
                        percentText.style.color = '#8b5cf6';
                    }
                    if (progressBar) {
                        progressBar.style.backgroundColor = '#8b5cf6';
                    }
                    
                    window.ATM.api.post('games/sync', { game_id: gameId })
                        .then((res) => {
                            localStorage.removeItem('atm_needs_sync_' + gameId);
                            if (window.ATM.events) window.ATM.events.publish('cache:synced', { gameId: gameId });
                            if (res.is_running) {
                                setTimeout(() => {
                                    if (window.ATM.events) {
                                        window.ATM.events.publish('force_poller_restart', { gameId: gameId });
                                    }
                                }, 1000);
                            }
                            if (window.ATM.Toast) {
                                if (res && res.status === 'warning') {
                                    const warnMsg = (res.code && i18n ? i18n.t(res.code) : null) || res.message || 'File locked. Press Alt+R in game to reload.';
                                    window.ATM.Toast.show(warnMsg, 'warning');
                                } else {
                                    const now = new Date();
                                    const timeStr = now.getHours().toString().padStart(2, '0') + ':' + now.getMinutes().toString().padStart(2, '0') + ':' + now.getSeconds().toString().padStart(2, '0');
                                    let msg = i18n ? i18n.t('workspace.sync_success') : '[OK] Synced at {time}';
                                    if (msg) msg = msg.replace('{time}', timeStr);
                                    window.ATM.Toast.show(msg, 'success');
                                }
                            }
                        })
                        .catch(e => {
                            if (window.ATM.Toast) {
                                let fallback = i18n ? i18n.t('error.sync_failed') : 'Sync Error';
                                const errMsg = (e && (e.error || e.message)) || fallback;
                                window.ATM.Toast.show(errMsg, 'error');
                            }
                        });
                }
            });
        }

        const tabEditor = clone.querySelector('.tab-editor');
        const tabGlossary = clone.querySelector('.tab-glossary');
        const tabTm = clone.querySelector('.tab-tm');
        const tabAudit = clone.querySelector('.tab-audit');
        const tabExtract = clone.querySelector('.tab-extract');
        
        const tabs = [tabEditor, tabGlossary, tabTm, tabAudit, tabExtract];
        function setActiveTab(activeTab) {
            tabs.forEach(t => { if(t) t.classList.remove('active'); });
            if(activeTab) activeTab.classList.add('active');
        }

        async function confirmAllWorkspaceDiscards() {
            if (window.ATM.Editor && window.ATM.Editor.confirmDiscard && !(await window.ATM.Editor.confirmDiscard())) return false;
            if (window.ATM.Glossary && window.ATM.Glossary.confirmDiscard && !(await window.ATM.Glossary.confirmDiscard())) return false;
            return true;
        }

        if (tabEditor) {
            tabEditor.addEventListener('click', async () => {
                if (!(await confirmAllWorkspaceDiscards())) return;
                setActiveTab(tabEditor);
                startEditor(game.id);
            });
        }
        if (tabGlossary) {
            tabGlossary.addEventListener('click', async () => {
                if (!(await confirmAllWorkspaceDiscards())) return;
                setActiveTab(tabGlossary);
                startGlossary(game.id);
            });
        }
        if (tabTm) {
            tabTm.addEventListener('click', async () => {
                if (!(await confirmAllWorkspaceDiscards())) return;
                setActiveTab(tabTm);
                startTM(game.id);
            });
        }

        
        // Cập nhật id động cho các element theo game.id (nếu cần cho poller truy xuất)
        const progressContainer = clone.querySelector('.job-progress-container');
        if (progressContainer) progressContainer.id = `job-progress-container-${game.id}`;
        
        const progressText = clone.querySelector('.job-progress-text');
        if (progressText) progressText.id = `job-progress-text-${game.id}`;
        
        const progressBar = clone.querySelector('.job-progress-bar');
        if (progressBar) progressBar.id = `job-progress-bar-${game.id}`;
        
        container.replaceChildren(clone);
        if (window.ATM.i18n && window.ATM.i18n.updateDOM) window.ATM.i18n.updateDOM();
        
        const card = document.getElementById(`card-${game.id}`);
        const initPct = (card && card.dataset.percent) ? parseFloat(card.dataset.percent) : 0;
        const initState = (card && card.dataset.state) ? card.dataset.state : (game.runtime_state || '');
        updateProgress(game.id, initState, initPct);
        
        startEditor(game.id);
        
    }

    
    function updateProgress(gameId, state, percent, statusObj) {
        const statusText = document.getElementById(`workspace-status-text-${gameId}`);
        const percentText = document.getElementById(`workspace-percent-text-${gameId}`);
        const progressBar = document.getElementById(`workspace-progress-bar-${gameId}`);
        const displayPercent = (state === 'COMPLETE') ? 100 : percent;
        if (statusText && percentText) {
            percentText.textContent = `${displayPercent.toFixed(1)}%`;
            if (state === 'TRANSLATING') {
                const isRealtime = (statusObj && statusObj.code === 'translation.realtime_running');
                if (isRealtime && statusObj.translated_lines !== undefined) {
                    percentText.textContent = `${statusObj.translated_lines} ${t('common.lines')}`;
                }
                const statusCode = (statusObj && (statusObj.code || statusObj.message_code)) || 'status.running';
                statusText.setAttribute('data-i18n', statusCode);
                statusText.textContent = t(statusCode, statusObj ? statusObj.params : null);
                statusText.style.color = 'var(--accent)';
                percentText.style.color = 'var(--accent)';
            } else if (state === 'COMPLETE') {
                statusText.setAttribute('data-i18n', 'status.completed');
                statusText.textContent = t('status.completed');
                statusText.style.color = 'var(--success)';
                percentText.style.color = 'var(--success)';
            } else if (state === 'INTERRUPTED' || state === 'PAUSED') {
                const statusCode = (statusObj && (statusObj.code || statusObj.message_code)) || 'status.interrupted';
                statusText.setAttribute('data-i18n', statusCode);
                statusText.textContent = t(statusCode, statusObj ? statusObj.params : null);
                statusText.style.color = 'var(--warning)';
                percentText.style.color = 'var(--warning)';
            } else {
                statusText.setAttribute('data-i18n', 'workspace.status_ready');
                statusText.textContent = t('workspace.status_ready');
                statusText.style.color = 'var(--text-muted)';
                percentText.style.color = 'var(--text-muted)';
            }
        }
        
        if (progressBar) {
            progressBar.style.width = `${displayPercent}%`;
            progressBar.style.backgroundColor = state === 'TRANSLATING' ? 'var(--accent)' : (state === 'COMPLETE' ? 'var(--success)' : 'var(--text-muted)');
        }
    }

    function startEditor(gameId) {
        if (window.ATM.Glossary && window.ATM.Glossary.close) {
            window.ATM.Glossary.close();
        }
        if (window.ATM.TM && window.ATM.TM.close) {
            window.ATM.TM.close();
        }
        const mountPoint = document.getElementById('editor-workspace-mount');
        const template = document.getElementById('workspace-editor-template');
        
        if (mountPoint && template) {
            mountPoint.replaceChildren(template.content.cloneNode(true));
            if (window.ATM.i18n && typeof window.ATM.i18n.updateDOM === 'function') {
                window.ATM.i18n.updateDOM();
            }
            if (window.ATM.Editor) {
                window.ATM.Editor.open(gameId);
            }
        }
    }

    function startGlossary(gameId) {
        if (window.ATM.Editor && window.ATM.Editor.close) {
            window.ATM.Editor.close();
        }
        if (window.ATM.TM && window.ATM.TM.close) {
            window.ATM.TM.close();
        }
        const mountPoint = document.getElementById('editor-workspace-mount');
        const template = document.getElementById('workspace-glossary-template');
        if (mountPoint && template) {
            mountPoint.replaceChildren(template.content.cloneNode(true));
            if (window.ATM.i18n && typeof window.ATM.i18n.updateDOM === 'function') {
                window.ATM.i18n.updateDOM();
            }
            if (window.ATM.Glossary && window.ATM.Glossary.mount) {
                window.ATM.Glossary.mount(gameId);
            }
        }
    }

    function startTM(gameId) {
        if (window.ATM.Editor && window.ATM.Editor.close) {
            window.ATM.Editor.close();
        }
        if (window.ATM.Glossary && window.ATM.Glossary.close) {
            window.ATM.Glossary.close();
        }
        const mountPoint = document.getElementById('editor-workspace-mount');
        const template = document.getElementById('workspace-tm-template');
        if (mountPoint && template) {
            mountPoint.replaceChildren(template.content.cloneNode(true));
            if (window.ATM.i18n && typeof window.ATM.i18n.updateDOM === 'function') {
                window.ATM.i18n.updateDOM();
            }
            if (window.ATM.TM && window.ATM.TM.mount) {
                window.ATM.TM.mount(gameId);
            }
        }
    }

    function cleanup() {
        if (currentGame) {
            if (window.ATM.ProgressManager) {
                window.ATM.ProgressManager.stop(currentGame.id + '_extract');
            }
        }
        if (window.ATM.Editor && window.ATM.Editor.close) {
            window.ATM.Editor.close();
        }
        if (window.ATM.Glossary && window.ATM.Glossary.close) {
            window.ATM.Glossary.close();
        }
        if (window.ATM.TM && window.ATM.TM.close) {
            window.ATM.TM.close();
        }
        currentGame = null;
        const titleEl = document.getElementById('workspace-title');
        const subtitleEl = document.getElementById('workspace-subtitle');
        if (titleEl) {
            titleEl.setAttribute('data-i18n', 'workspace.default_title');
            titleEl.textContent = t('workspace.default_title');
        }
        if (subtitleEl) {
            subtitleEl.setAttribute('data-i18n', 'workspace.default_subtitle');
            subtitleEl.textContent = t('workspace.default_subtitle');
        }
        const container = document.getElementById('workspace-container');
        if (container) container.replaceChildren(); // Clean up memory
    }

    async function leave() {
        if (window.ATM.Editor && window.ATM.Editor.confirmDiscard) {
            if (!(await window.ATM.Editor.confirmDiscard())) return;
        }
        if (window.ATM.Glossary && window.ATM.Glossary.confirmDiscard) {
            if (!(await window.ATM.Glossary.confirmDiscard())) return;
        }
        cleanup();
        if (window.ATM.ProgressManager) window.ATM.ProgressManager.stop('extract_job');
        if (window.ATM.navigation) {
            window.ATM.navigation.showLibrary();
        }
    }

    // Init listeners (script is deferred, so DOM is ready)
    const backBtn = document.getElementById('workspace-back-btn');
    if (backBtn) {
        backBtn.addEventListener('click', leave);
    }
    
    // Global translation progress listener
    if (window.ATM.events && !window.ATM.Workspace?._progSubscribed) {
        window.ATM.events.subscribe('translation_progress', (data) => {
            if (currentGame && String(data.gameId) === String(currentGame.id)) {
                updateProgress(data.gameId, data.state, data.percent, data.status);
            }
        });
        window.ATM.events.subscribe('glossary:changed', (payload) => {
            if (payload && payload.gameId) {
                localStorage.setItem('atm_needs_sync_' + payload.gameId, 'true');
            }
            if (payload && payload.gameId && currentGame && String(payload.gameId) !== String(currentGame.id)) return;
            const btn = document.querySelector('.btn-refresh-workspace');
            if (btn) btn.classList.add('heartbeat-neon-red', 'btn-needs-sync');
        });
        
        window.ATM.events.subscribe('cache:updated', (payload) => {
            const gId = (payload && payload.gameId) ? payload.gameId : (currentGame ? currentGame.id : null);
            if (gId) {
                localStorage.setItem('atm_needs_sync_' + gId, 'true');
            }
            if (payload && payload.gameId && currentGame && String(payload.gameId) !== String(currentGame.id)) return;
            const btn = document.querySelector('.btn-refresh-workspace');
            if (btn) btn.classList.add('heartbeat-neon-red', 'btn-needs-sync');
        });
        
        window.ATM.events.subscribe('cache:cleared', () => {
            if (currentGame) {
                localStorage.removeItem('atm_needs_sync_' + currentGame.id);
                const btn = document.querySelector('.btn-refresh-workspace');
                if (btn) btn.classList.remove('heartbeat-neon-red', 'btn-needs-sync');
                startEditor(currentGame.id);
            }
        });
        
        window.ATM.events.subscribe('editor:reload', (payload) => {
            if (currentGame && (!payload || !payload.gameId || String(payload.gameId) === String(currentGame.id))) {
                startEditor(currentGame.id);
            }
        });
        
        window.ATM.events.subscribe('lang:changed', () => {
            if (currentGame) {
                const subtitleEl = document.getElementById('workspace-subtitle');
                if (subtitleEl) {
                    const engineLabel = subtitleEl.querySelector('[data-i18n="workspace.engine_label"]');
                    if (engineLabel) engineLabel.textContent = t('workspace.engine_label');
                    const transLabel = subtitleEl.querySelector('[data-i18n="workspace.translator_label"]');
                    if (transLabel) transLabel.textContent = t('workspace.translator_label');
                }
            } else {
                const titleEl = document.getElementById('workspace-title');
                const subtitleEl = document.getElementById('workspace-subtitle');
                if (titleEl && titleEl.getAttribute('data-i18n') === 'workspace.default_title') {
                    titleEl.textContent = t('workspace.default_title');
                }
                if (subtitleEl && subtitleEl.getAttribute('data-i18n') === 'workspace.default_subtitle') {
                    subtitleEl.textContent = t('workspace.default_subtitle');
                }
            }
        });
        
        // Listen for sync flag changes from other tabs
        window.addEventListener('storage', (e) => {
            if (e.key && currentGame && e.key === 'atm_needs_sync_' + currentGame.id) {
                const btn = document.querySelector('.btn-refresh-workspace');
                if (btn) {
                    if (e.newValue === 'true') {
                        btn.classList.add('heartbeat-neon-red', 'btn-needs-sync');
                    } else if (e.newValue === null) {
                        btn.classList.remove('heartbeat-neon-red', 'btn-needs-sync');
                    }
                }
            }
        });
        
        // We defer attaching the flag to window.ATM.Workspace below
    }
    window.ATM.Workspace = {
        _progSubscribed: true,
        open,
        leave,
        mount,
        startEditor,
        cleanup
    };
})();


