window.ATM = window.ATM || {};

window.ATM.Data = (function() {
    const t = (k, p) => (window.ATM.i18n ? window.ATM.i18n.t(k, p) : k);

    return {
        init: () => {
            const refreshBtn = document.getElementById('data-refresh-btn');
            if (refreshBtn) {
                refreshBtn.addEventListener('click', () => window.ATM.Data.refresh());
            }

            const btnClearCache = document.getElementById('data-keep-clear-btn');
            if (btnClearCache) {
                btnClearCache.addEventListener('click', () => {
                    const input = document.getElementById('cache-keep-count');
                    const rawVal = input ? parseInt(input.value, 10) : 10;
                    const keep = (isNaN(rawVal) || rawVal < 0) ? 10 : rawVal;
                    window.ATM.api.post('data/clear', { type: 'cache', keep: keep })
                        .then(() => {
                            if (window.ATM.Toast) window.ATM.Toast.show(t('toast.cache_cleared'), 'success');
                            window.ATM.Data.refresh(true);
                        })
                        .catch((err) => {
                            if (window.ATM.Toast) window.ATM.Toast.show(err.message || t('toast.clear_cache_error'), 'error');
                        });
                });
            }

            const btnClearAllCache = document.getElementById('data-clear-all-cache-btn');
            if (btnClearAllCache) {
                btnClearAllCache.addEventListener('click', async () => {
                    const msg = t('data.clear_all_confirm');
                    if (await window.ATM.Modals.confirm(msg)) {
                        window.ATM.api.post('data/clear', { type: 'cache', keep: 0 })
                            .then(() => {
                                if (window.ATM.Toast) window.ATM.Toast.show(t('toast.cache_cleared'), 'success');
                                if (window.ATM.events) {
                                    window.ATM.events.publish('cache:cleared', {});
                                    window.ATM.events.publish('cache:synced', {});
                                }
                                window.ATM.Data.refresh(true);
                            }).catch((err) => {
                                if (window.ATM.Toast) window.ATM.Toast.show(err.message || t('toast.clear_cache_error_all'), 'error');
                            });
                    }
                });
            }

            const btnClearTM = document.getElementById('data-clear-tm-btn');
            if (btnClearTM) {
                btnClearTM.addEventListener('click', async () => {
                    const msg = t('data.clear_tm_confirm');
                    if (await window.ATM.Modals.confirm(msg)) {
                        window.ATM.api.post('data/clear', { type: 'tm' })
                            .then(() => {
                                if (window.ATM.Toast) window.ATM.Toast.show(t('toast.tm_cleared'), 'success');
                                if (window.ATM.events) {
                                    window.ATM.events.publish('glossary:changed', {});
                                }
                                window.ATM.Data.refresh(true);
                            }).catch((err) => {
                                if (window.ATM.Toast) window.ATM.Toast.show(err.message || t('toast.tm_error'), 'error');
                            });
                    }
                });
            }

            const btnOpenFolder = document.getElementById('data-open-folder-btn');
            if (btnOpenFolder) {
                btnOpenFolder.addEventListener('click', () => {
                    window.ATM.api.post('data/open_folder').catch((err) => {
                        if (window.ATM.Toast) window.ATM.Toast.show(err.message || t('toast.folder_error'), 'error');
                    });
                });
            }
            if (window.ATM.events) {
                window.ATM.events.subscribe('lang:changed', () => {
                    window.ATM.Data.refresh(true);
                });
                window.ATM.events.subscribe('game:deleted', (payload) => {
                    if (!payload || !payload.gameId) return;
                    const row = document.getElementById('data-card-' + payload.gameId) || document.querySelector(`.data-card[data-game-id="${payload.gameId}"]`);
                    if (row) {
                        if (payload.purgeData) {
                            row.remove();
                            const listContainer = document.getElementById('game-data-list');
                            if (listContainer && listContainer.querySelectorAll('.data-card').length === 0) {
                                const emptyDiv = document.createElement('div');
                                emptyDiv.className = 'text-secondary';
                                emptyDiv.style.padding = '10px';
                                emptyDiv.setAttribute('data-i18n', 'data.no_games');
                                emptyDiv.textContent = t('data.no_games');
                                listContainer.appendChild(emptyDiv);
                            }
                        } else {
                            let removedBadge = row.querySelector('.removed-from-library-badge');
                            if (!removedBadge) {
                                removedBadge = document.createElement('span');
                                removedBadge.className = 'engine-badge removed-from-library-badge';
                                removedBadge.style.marginLeft = '6px';
                                removedBadge.setAttribute('data-i18n', 'data.removed_from_library');
                                removedBadge.textContent = t('data.removed_from_library');
                                const titleDiv = row.querySelector('.data-card-title');
                                if (titleDiv) titleDiv.appendChild(removedBadge);
                            }
                        }
                    }
                });
            }
        },

        refresh: async (silent = false) => {
            const cacheCount = document.getElementById('stat-cache-count');
            const cacheSize = document.getElementById('stat-cache-size');
            const tmCount = document.getElementById('stat-memory-count');
            const tmSize = document.getElementById('stat-memory-size');

            if (cacheCount) cacheCount.textContent = '';
            if (cacheSize) cacheSize.textContent = '';
            if (tmCount) tmCount.textContent = '';
            if (tmSize) tmSize.textContent = '';

            try {
                const res = await window.ATM.api.get('data/stats');
                const gc = res.global_cache || {};
                const gm = res.global_memory || {};

                if (cacheCount) cacheCount.textContent = String(gc.count || 0);
                if (cacheSize) cacheSize.textContent = ((gc.size_bytes || 0) / 1024).toFixed(1) + ' KB';
                if (tmCount) tmCount.textContent = String(gm.count || 0);
                if (tmSize) tmSize.textContent = ((gm.size_bytes || 0) / 1024).toFixed(1) + ' KB';

                const listContainer = document.getElementById('game-data-list');
                if (listContainer) {
                    listContainer.textContent = '';
                    if (!res.games || res.games.length === 0) {
                        const emptyDiv = document.createElement('div');
                        emptyDiv.className = 'text-secondary';
                        emptyDiv.style.padding = '10px';
                        emptyDiv.setAttribute('data-i18n', 'data.no_games');
                        emptyDiv.textContent = t('data.no_games');
                        listContainer.appendChild(emptyDiv);
                    } else {
                        res.games.forEach(g => {
                            const sizeKb = g.size_kb !== undefined ? Number(g.size_kb).toFixed(1) : ((g.entries || 0) * 150 / 1024).toFixed(1);
                            const row = document.createElement('div');
                            row.className = 'data-card';
                            row.id = 'data-card-' + g.id;
                            row.setAttribute('data-game-id', g.id);
                            row.style.display = 'flex';
                            row.style.alignItems = 'center';
                            row.style.justifyContent = 'space-between';
                            row.style.padding = '10px';
                            row.style.marginBottom = '10px';
                            
                            const infoDiv = document.createElement('div');

                            const titleDiv = document.createElement('div');
                            titleDiv.className = 'data-card-title';
                            titleDiv.style.fontWeight = 'bold';
                            titleDiv.style.marginBottom = '4px';
                            titleDiv.textContent = `${t('data.game_name')}${g.name || t('data.orphaned_game')} `;

                            const engineBadge = document.createElement('span');
                            engineBadge.className = 'engine-badge';
                            engineBadge.setAttribute('data-engine', g.engine || '');
                            engineBadge.textContent = g.engine === 'Bakin' ? 'Bakin (BETA)' : (g.engine || '');
                            titleDiv.appendChild(engineBadge);

                            if (g.is_deleted) {
                                const removedBadge = document.createElement('span');
                                removedBadge.className = 'engine-badge removed-from-library-badge';
                                removedBadge.style.marginLeft = '6px';
                                removedBadge.setAttribute('data-i18n', 'data.removed_from_library');
                                removedBadge.textContent = t('data.removed_from_library');
                                titleDiv.appendChild(removedBadge);
                            }

                            const folderDiv = document.createElement('div');
                            folderDiv.style.fontSize = '12px';
                            folderDiv.style.color = 'var(--text-secondary)';
                            folderDiv.style.marginBottom = '4px';
                            folderDiv.textContent = `${t('data.folder')}${g.folder || ''}`;

                            const statsDiv = document.createElement('div');
                            statsDiv.style.fontSize = '12px';
                            statsDiv.style.color = 'var(--text-secondary)';

                            const entriesSpan = document.createElement('span');
                            entriesSpan.setAttribute('data-i18n', 'data.entries_count');
                            entriesSpan.textContent = t('data.entries_count');
                            const entriesStrong = document.createElement('strong');
                            entriesStrong.textContent = String(g.entries || 0);

                            const sep1 = document.createTextNode(' | ');

                            const termsSpan = document.createElement('span');
                            termsSpan.setAttribute('data-i18n', 'data.terms_count');
                            termsSpan.textContent = t('data.terms_count');
                            const termsStrong = document.createElement('strong');
                            termsStrong.textContent = String(g.terms || 0);

                            const sep2 = document.createTextNode(' | ');

                            const sizeSpan = document.createElement('span');
                            sizeSpan.setAttribute('data-i18n', 'data.size_display');
                            sizeSpan.textContent = t('data.size_display');
                            const sizeStrong = document.createElement('strong');
                            sizeStrong.textContent = `${sizeKb} KB`;

                            statsDiv.appendChild(entriesSpan);
                            statsDiv.appendChild(entriesStrong);
                            statsDiv.appendChild(sep1);
                            statsDiv.appendChild(termsSpan);
                            statsDiv.appendChild(termsStrong);
                            statsDiv.appendChild(sep2);
                            statsDiv.appendChild(sizeSpan);
                            statsDiv.appendChild(sizeStrong);

                            infoDiv.appendChild(titleDiv);
                            infoDiv.appendChild(folderDiv);
                            infoDiv.appendChild(statsDiv);

                            const actionsDiv = document.createElement('div');
                            actionsDiv.style.display = 'flex';
                            actionsDiv.style.gap = '8px';

                            const btnKeep = document.createElement('button');
                            btnKeep.className = 'btn-secondary btn-clear-keep';
                            btnKeep.setAttribute('data-id', g.id);
                            btnKeep.setAttribute('data-i18n-title', 'data.keep_clear');
                            btnKeep.title = t('data.keep_clear');
                            btnKeep.replaceChildren(window.ATM.dom.svg('<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"></path><polyline points="17 8 12 3 7 8"></polyline><line x1="12" y1="3" x2="12" y2="15"></line></svg>'));

                            const btnClearAll = document.createElement('button');
                            btnClearAll.className = 'btn-delete btn-clear-all';
                            btnClearAll.setAttribute('data-id', g.id);
                            btnClearAll.setAttribute('data-i18n-title', 'data.clear_all');
                            btnClearAll.title = t('data.clear_all');
                            btnClearAll.replaceChildren(window.ATM.dom.svg('<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18"></path><path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"></path><path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"></path><line x1="10" y1="11" x2="10" y2="17"></line><line x1="14" y1="11" x2="14" y2="17"></line></svg>'));

                            actionsDiv.appendChild(btnKeep);
                            actionsDiv.appendChild(btnClearAll);

                            row.appendChild(infoDiv);
                            row.appendChild(actionsDiv);
                            listContainer.appendChild(row);
                        });
                        
                        listContainer.querySelectorAll('.btn-clear-all').forEach(btn => {
                            btn.addEventListener('click', async (e) => {
                                const gameId = e.currentTarget.getAttribute('data-id');
                                const msg = t('data.clear_game_confirm');
                                const agreed = await window.ATM.Modals.confirm(msg);
                                if (agreed) {
                                    try {
                                        const res = await window.ATM.api.post('data/clear', { type: 'game_all', game_id: gameId });
                                        if (res.status === 'success') {
                                            if (window.ATM.Toast) window.ATM.Toast.show(t('toast.clear_game_success'), "success");
                                            if (window.ATM.events) {
                                                window.ATM.events.publish('glossary:changed', { gameId: gameId });
                                                window.ATM.events.publish('cache:updated', { gameId: gameId });
                                                window.ATM.events.publish('editor:reload', { gameId: gameId });
                                            }
                                            window.ATM.Data.refresh(true);
                                        }
                                    } catch (err) {
                                        console.error(err);
                                        if (window.ATM.Toast) window.ATM.Toast.show(`${t('toast.clear_error')}: ${err.message || 'Error'}`, 'error');
                                    }
                                }
                            });
                        });
                        
                        listContainer.querySelectorAll('.btn-clear-keep').forEach(btn => {
                            btn.addEventListener('click', async (e) => {
                                const gameId = e.currentTarget.getAttribute('data-id');
                                const promptMsg = t('data.keep_prompt');
                                const input = await window.ATM.Modals.prompt(promptMsg, "5000");
                                if (input !== null && input !== "") {
                                    const keepCount = parseInt(input, 10);
                                    if (isNaN(keepCount) || keepCount < 0) {
                                        if (window.ATM.Toast) window.ATM.Toast.show(t('toast.invalid_number'), "error");
                                        return;
                                    }
                                    window.ATM.api.post('data/clear', { type: 'game_lines', game_id: gameId, keep: keepCount })
                                        .then(() => {
                                            if (window.ATM.Toast) window.ATM.Toast.show(t('toast.game_cleared'), 'success');
                                            if (window.ATM.events) {
                                                window.ATM.events.publish('cache:updated', { gameId: gameId });
                                                window.ATM.events.publish('editor:reload', { gameId: gameId });
                                            }
                                            window.ATM.Data.refresh(true);
                                        }).catch(err => {
                                            if (window.ATM.Toast) window.ATM.Toast.show(`${t('toast.clear_error')}: ${err.message || 'Error'}`, 'error');
                                        });
                                }
                            });
                        });
                        
                        if (window.ATM.i18n) window.ATM.i18n.updateDOM(listContainer);
                    }
                }

                if (!silent && window.ATM.Toast) {
                    const refreshedMsg = t('toast.stats_refreshed');
                    if (refreshedMsg) window.ATM.Toast.show(refreshedMsg);
                }
            } catch (e) {
                console.error('Data stats error:', e);
                if (window.ATM.Toast) window.ATM.Toast.show(t('toast.stats_error'), 'error');
            }
        }
    };
})();
