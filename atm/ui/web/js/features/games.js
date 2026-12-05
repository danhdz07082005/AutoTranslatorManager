// --- atm/ui/web/js/features/games.js ---
// Architecture Rule 6: UI and DOM Manipulation ONLY. No Business Logic.
// Security Rule 8: Zero innerHTML, Zero inline handlers.

window.ATM = window.ATM || {};

window.ATM.Games = (function() {
    const containerId = 'games-container';
    let languages = {};
    let appSettings = {};
    
    // Poller Registry: 1 Game = 1 Poller
    const pollers = new Map(); // gameId -> timeoutId
    let isSelectionMode = false;
    const selectedGameIds = new Set();

    // Play icon SVG constant - hoisted to module scope to avoid ReferenceError in updateCardPartial
    const PLAY_ICON_SVG =
        '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" ' +
        'stroke="currentColor" stroke-width="2" stroke-linecap="round" ' +
        'stroke-linejoin="round" xmlns="http://www.w3.org/2000/svg">' +
        '<line x1="6" y1="12" x2="10" y2="12"></line>' +
        '<line x1="8" y1="10" x2="8" y2="14"></line>' +
        '<line x1="15" y1="13" x2="15.01" y2="13"></line>' +
        '<line x1="18" y1="11" x2="18.01" y2="11"></line>' +
        '<rect x="2" y="6" width="20" height="12" rx="2"></rect>' +
        '</svg>';

    const getContainer = () => document.getElementById(containerId);

    const t = (key, paramsOrFallback = {}, maybeParams = {}) => 
        window.ATM.i18n ? window.ATM.i18n.t(key, paramsOrFallback, maybeParams) : (typeof paramsOrFallback === 'string' ? paramsOrFallback : key);

    function updateSelectionUI() {
        const textDeleteSelected = document.getElementById('games-delete-selected-text');
        const btnDeleteSelected = document.getElementById('games-delete-selected-btn');
        const textSelectAll = document.getElementById('games-select-all-text');
        const container = getContainer();
        const totalCards = container ? container.querySelectorAll('.game-card').length : 0;
        const count = selectedGameIds.size;

        if (textDeleteSelected) {
            textDeleteSelected.textContent = t('games.btn_delete_selected', { count });
        }
        if (btnDeleteSelected) {
            btnDeleteSelected.disabled = (count === 0);
        }
        if (textSelectAll) {
            if (totalCards > 0 && count === totalCards) {
                textSelectAll.textContent = t('games.btn_deselect_all');
            } else {
                textSelectAll.textContent = t('games.btn_select_all');
            }
        }
    }

    function enterSelectionMode() {
        isSelectionMode = true;
        selectedGameIds.clear();
        const container = getContainer();
        if (container) {
            container.classList.add('selection-mode');
        }
        const btnMode = document.getElementById('games-select-mode-btn');
        const controls = document.getElementById('games-selection-controls');
        if (btnMode) btnMode.style.display = 'none';
        if (controls) controls.style.display = 'flex';
        updateSelectionUI();
    }

    function exitSelectionMode() {
        isSelectionMode = false;
        selectedGameIds.clear();
        const container = getContainer();
        if (container) {
            container.classList.remove('selection-mode');
            container.querySelectorAll('.game-card').forEach(c => {
                c.classList.remove('is-selected');
                const cb = c.querySelector('.game-card-checkbox');
                if (cb) cb.checked = false;
            });
        }
        const btnMode = document.getElementById('games-select-mode-btn');
        const controls = document.getElementById('games-selection-controls');
        if (controls) controls.style.display = 'none';
        if (btnMode) btnMode.style.display = 'inline-flex';
    }

    function toggleCardSelection(gameId) {
        const card = document.getElementById(`card-${gameId}`);
        if (!card) return;
        const cb = card.querySelector('.game-card-checkbox');
        if (selectedGameIds.has(gameId)) {
            selectedGameIds.delete(gameId);
            card.classList.remove('is-selected');
            if (cb) cb.checked = false;
        } else {
            selectedGameIds.add(gameId);
            card.classList.add('is-selected');
            if (cb) cb.checked = true;
        }
        updateSelectionUI();
    }

    function toggleSelectAll() {
        const container = getContainer();
        if (!container) return;
        const cards = container.querySelectorAll('.game-card');
        if (cards.length === 0) return;

        const allSelected = (selectedGameIds.size === cards.length);
        if (allSelected) {
            selectedGameIds.clear();
            cards.forEach(c => {
                c.classList.remove('is-selected');
                const cb = c.querySelector('.game-card-checkbox');
                if (cb) cb.checked = false;
            });
        } else {
            cards.forEach(c => {
                const id = c.dataset.gameId;
                if (id) {
                    selectedGameIds.add(id);
                    c.classList.add('is-selected');
                    const cb = c.querySelector('.game-card-checkbox');
                    if (cb) cb.checked = true;
                }
            });
        }
        updateSelectionUI();
    }

    async function handleBatchDelete() {
        if (selectedGameIds.size === 0) return;
        const count = selectedGameIds.size;
        const ids = Array.from(selectedGameIds);

        const btnDeleteSelected = document.getElementById('games-delete-selected-btn');
        if (btnDeleteSelected) btnDeleteSelected.disabled = true;

        let totalSizeMb = 0;
        try {
            await Promise.all(ids.map(async (id) => {
                try {
                    const res = await window.ATM.api.get(`games/delete-info?game_id=${id}`);
                    if (res && res.status === 'success' && res.size_mb) {
                        totalSizeMb += res.size_mb;
                    }
                } catch (e) {
                    console.warn(`Failed to get delete info for ${id}`, e);
                }
            }));
        } catch (e) {
            console.error("Error calculating batch delete size", e);
        }

        totalSizeMb = Math.round(totalSizeMb * 100) / 100;

        const msg = t('games.delete_multiple_confirm', { count });
        const cbLabel = t('card.delete_purge_data', { size: totalSizeMb });

        const result = await window.ATM.Modals.confirm(msg, { checkboxLabel: cbLabel });
        if (!result || !result.agreed) {
            if (btnDeleteSelected) btnDeleteSelected.disabled = (selectedGameIds.size === 0);
            return;
        }

        let successCount = 0;
        for (const gameId of ids) {
            try {
                await window.ATM.api.post('games/delete', { game_id: gameId, purge_data: result.checked });
                cleanupPoller(gameId);
                localStorage.removeItem('atm_needs_sync_' + gameId);
                const card = document.getElementById(`card-${gameId}`);
                if (card) card.remove();
                if (window.ATM.events) {
                    window.ATM.events.publish('game:deleted', { gameId, purgeData: result.checked });
                }
                successCount++;
            } catch (err) {
                console.error(`Failed to delete game ${gameId}`, err);
            }
        }

        exitSelectionMode();

        const successMsg = t('games.delete_multiple_success', { count: successCount });
        if (window.ATM.Toast) {
            window.ATM.Toast.show(successMsg, 'success');
        }

        const container = getContainer();
        if (container && container.querySelectorAll('.game-card').length === 0) {
            renderEmptyState(container);
            const btnMode = document.getElementById('games-select-mode-btn');
            if (btnMode) btnMode.style.display = 'none';
        }
    }

    function isEngineConfigured(engine) {
        if (!engine || engine === 'google') return true;
        if (engine === 'custom_llm') {
            return Boolean(appSettings.custom_llm_configured || (appSettings.custom_llm_model && appSettings.custom_llm_base_url));
        }
        return Boolean(appSettings[`${engine}_api_key_configured`]);
    }

    function getEngineOptions() {
        const readyText = t('games.engine_ready');
        const noKeyText = t('games.engine_no_key');

        return [
            { value: 'google', text: `Google Translate [✓ ${readyText}]` },
            { value: 'gemini', text: `Google Gemini [${isEngineConfigured('gemini') ? '✓ ' + readyText : '⚠️ ' + noKeyText}]` },
            { value: 'deepseek', text: `DeepSeek (V3/R1) [${isEngineConfigured('deepseek') ? '✓ ' + readyText : '⚠️ ' + noKeyText}]` },
            { value: 'openai', text: `OpenAI (ChatGPT) [${isEngineConfigured('openai') ? '✓ ' + readyText : '⚠️ ' + noKeyText}]` },
            { value: 'claude', text: `Anthropic Claude [${isEngineConfigured('claude') ? '✓ ' + readyText : '⚠️ ' + noKeyText}]` },
            { value: 'kimi', text: `Kimi (Moonshot) [${isEngineConfigured('kimi') ? '✓ ' + readyText : '⚠️ ' + noKeyText}]` },
            { value: 'custom_llm', text: `Custom / Local LLM [${isEngineConfigured('custom_llm') ? '✓ ' + readyText : '⚠️ ' + noKeyText}]` },
            { value: 'deepl', text: `DeepL API [${isEngineConfigured('deepl') ? '✓ ' + readyText : '⚠️ ' + noKeyText}]` }
        ];
    }

    function updateCardEngineWarning(card) {
        if (!card) return;
        const engineSel = card.querySelector('.engine-select');
        if (!engineSel) return;
        const engine = engineSel.value;
        const isConfigured = isEngineConfigured(engine);
        const btnStart = card.querySelector('.btn-action-start');

        let warningEl = card.querySelector('.engine-key-warning');

        if (!isConfigured) {
            engineSel.classList.add('needs-key');
            if (btnStart && card.dataset.state !== 'TRANSLATING') {
                btnStart.classList.add('needs-key');
                btnStart.setAttribute('data-i18n-title', 'games.engine_warning_tooltip');
                btnStart.title = t('games.engine_warning_tooltip');
            }
            if (!warningEl) {
                warningEl = document.createElement('div');
                warningEl.className = 'engine-key-warning';
                warningEl.setAttribute('data-i18n', 'games.engine_warning_tooltip');
                warningEl.textContent = `⚠️ ${t('games.engine_warning_tooltip')}`;
                const parent = engineSel.parentNode;
                if (parent) parent.appendChild(warningEl);
            }
        } else {
            engineSel.classList.remove('needs-key');
            if (btnStart) {
                btnStart.classList.remove('needs-key');
                btnStart.title = '';
            }
            if (warningEl) {
                warningEl.remove();
            }
        }
    }

    function refreshAllEngineSelects() {
        const container = getContainer();
        if (!container) return;
        const cards = container.querySelectorAll('.game-card');
        const opts = getEngineOptions();

        cards.forEach(card => {
            const engineSel = card.querySelector('.engine-select');
            if (!engineSel) return;
            const currentVal = engineSel.value;
            buildOptions(engineSel, opts, currentVal);
            updateCardEngineWarning(card);
        });
    }

    // Initializer
    async function init() {
        try {
            const [langs, s] = await Promise.all([
                window.ATM.api.get('languages'),
                window.ATM.api.get('settings')
            ]);
            languages = langs || {};
            appSettings = s || {};
        } catch (err) {
            console.error("Failed to init settings or languages:", err);
        }
        setupEventDelegation();
        setupCrossTabSync();
        await loadGames();
    }
    
    function updateCardSyncState(gameId, needsSync) {
        if (needsSync) {
            localStorage.setItem('atm_needs_sync_' + gameId, 'true');
        } else {
            localStorage.removeItem('atm_needs_sync_' + gameId);
        }
        const card = document.getElementById(`card-${gameId}`);
        if (!card) return;
        updateCardPartial(card, card.dataset.state || 'READY', parseFloat(card.dataset.percent || '0'));
    }

    function refreshAllCardsSyncState() {
        const container = getContainer();
        if (!container) return;
        const cards = container.querySelectorAll('.game-card');
        cards.forEach(card => {
            const gameId = card.dataset.gameId;
            if (!gameId) return;
            updateCardPartial(card, card.dataset.state || 'READY', parseFloat(card.dataset.percent || '0'));
        });
    }

    // Cross-tab synchronization for the 'Sync' heartbeat
    function setupCrossTabSync() {
        if (window.ATM.events) {
            window.ATM.events.subscribe('settings:updated', (newSettings) => {
                appSettings = newSettings || {};
                refreshAllEngineSelects();
            });
        }
        window.ATM.events.subscribe('glossary:changed', (payload) => {
            if (payload && payload.gameId) {
                updateCardSyncState(payload.gameId, true);
            }
        });
        window.ATM.events.subscribe('cache:updated', (payload) => {
            if (payload && payload.gameId) {
                updateCardSyncState(payload.gameId, true);
            }
        });
        window.ATM.events.subscribe('cache:synced', (payload) => {
            if (payload && payload.gameId) {
                updateCardSyncState(payload.gameId, false);
            }
        });
        window.ATM.events.subscribe('cache:cleared', () => {
            refreshAllCardsSyncState();
        });
        window.addEventListener('storage', (e) => {
            if (e.key && e.key.startsWith('atm_needs_sync_')) {
                const gameId = e.key.replace('atm_needs_sync_', '');
                updateCardSyncState(gameId, e.newValue === 'true');
            }
        });
    }

    // TASK 4: Event Delegation - One listener to rule them all
    function setupEventDelegation() {
        const btnAdd = document.getElementById('add-game-btn');
        if (btnAdd) {
            btnAdd.addEventListener('click', async () => {
                btnAdd.disabled = true;
                try {
                    const res = await window.ATM.api.post('games/add', {}, { timeout: 300000 });
                    if (res && res.status === 'success' && res.game) {
                        appendGameCard(res.game);
                        
                        const container = getContainer();
                        const empty = container.querySelector('.empty-state');
                        if (empty) empty.remove();
                        const msg = window.ATM.i18n ? window.ATM.i18n.t('toast.add_game_success') || window.ATM.i18n.t('toast.add_game_success') : window.ATM.i18n.t('toast.add_game_success');
                        if (window.ATM.Toast) window.ATM.Toast.show(msg, "success");
                    } else if (res && res.status === 'cancelled') {
                        // User cancelled the file dialog  no action needed
                    } else if (res && res.error) {
                        const i18n = window.ATM.i18n;
                        const code = res.code;
                        const msg = (i18n && code && i18n.t(code)) ? i18n.t(code) : (res.error || (i18n ? i18n.t('toast.add_game_error') : 'Add game error'));
                        if (window.ATM.Toast) window.ATM.Toast.show(msg, "error");
                    }
                } catch(e) {
                    console.error("Failed to add game:", e);
                    const i18n = window.ATM.i18n;
                    const code = e.code || (e.data && e.data.code);
                    const msg = (i18n && code && i18n.t(code)) ? i18n.t(code) : (e.message || (i18n ? i18n.t('toast.add_game_error') : 'Add game error'));
                    if (window.ATM.Toast) window.ATM.Toast.show(msg, "error");
                } finally {
                    btnAdd.disabled = false;
                }
            });
        }

        const container = getContainer();
        const btnSelectMode = document.getElementById('games-select-mode-btn');
        const btnSelectAll = document.getElementById('games-select-all-btn');
        const btnDeleteSelected = document.getElementById('games-delete-selected-btn');
        const btnCancelSelect = document.getElementById('games-cancel-select-btn');

        if (btnSelectMode) btnSelectMode.addEventListener('click', enterSelectionMode);
        if (btnSelectAll) btnSelectAll.addEventListener('click', toggleSelectAll);
        if (btnDeleteSelected) btnDeleteSelected.addEventListener('click', handleBatchDelete);
        if (btnCancelSelect) btnCancelSelect.addEventListener('click', exitSelectionMode);

        if (!container) return;

        container.addEventListener('click', async (e) => {
            if (isSelectionMode) {
                const card = e.target.closest('.game-card');
                if (card && card.dataset.gameId) {
                    toggleCardSelection(card.dataset.gameId);
                }
                return;
            }

            const btn = e.target.closest('[data-action]');
            if (!btn) return;
            
            const card = btn.closest('.game-card');
            if (!card) return;
            
            const gameId = card.dataset.gameId;
            const action = btn.dataset.action;

            if (action === 'toggle-more-menu') {
                e.stopPropagation();
                const moreMenu = card.querySelector('.card-more-menu');
                const moreBtn = card.querySelector('.btn-card-more');
                if (moreMenu) {
                    const isOpen = moreMenu.style.display === 'flex';
                    document.querySelectorAll('.card-more-menu').forEach(m => m.style.display = 'none');
                    document.querySelectorAll('.btn-card-more').forEach(b => b.classList.remove('active'));
                    if (!isOpen) {
                        moreMenu.style.display = 'flex';
                        if (moreBtn) moreBtn.classList.add('active');
                    }
                }
                return;
            }

            // Close card more menus on action
            document.querySelectorAll('.card-more-menu').forEach(m => m.style.display = 'none');
            document.querySelectorAll('.btn-card-more').forEach(b => b.classList.remove('active'));

            // Handle Action Start/Pause
            if (action === 'start') {
                handleStartStop(gameId, card);
            } else if (action === 'play') {
                handlePlay(gameId);
            } else if (action === 'delete') {
                handleDelete(gameId, card);
            } else if (action === 'self-heal') {
                handleSelfHeal(gameId, card);
            } else if (action === 'install-mod') {
                handleInstallMod(gameId, card);
            } else if (action === 'revert-mod') {
                handleRevertMod(gameId, card);
            } else if (action === 'glossary' || action === 'tm' || action === 'editor') {
                // Tier 2 Architecture: Route all deep edits to the Workspace
                if (window.ATM.Workspace) {
                    window.ATM.Workspace.open(gameId);
                }
            }
        });

        // Global outside click listener to close card dropdowns
        if (!window._atm_card_dropdown_listener_bound) {
            window._atm_card_dropdown_listener_bound = true;
            document.addEventListener('click', (evt) => {
                if (!evt.target.closest('.card-more-wrapper')) {
                    document.querySelectorAll('.card-more-menu').forEach(m => m.style.display = 'none');
                    document.querySelectorAll('.btn-card-more').forEach(b => b.classList.remove('active'));
                }
            });
        }

        // Event delegation for select boxes (Config changes)
        container.addEventListener('change', (e) => {
            if (e.target.matches('.engine-select, .source-select, .target-select')) {
                const card = e.target.closest('.game-card');
                if (!card) return;
                
                // Block changing engine while translating
                if (card.dataset.state === 'TRANSLATING') {
                    if (window.ATM.Toast) {
                        const msg = t('games.cannot_change_engine');
                        window.ATM.Toast.show(msg, 'warning');
                    }
                    return;
                }

                const gameId = card.dataset.gameId;
                const engine = card.querySelector('.engine-select').value;
                const source = card.querySelector('.source-select').value;
                const target = card.querySelector('.target-select').value;

                updateCardEngineWarning(card);
                
                window.ATM.api.post('games/update-settings', {
                    game_id: gameId,
                    translator: engine,
                    input_lang: source,
                    output_lang: target
                }).catch(err => console.error("Error saving settings:", err));
            }
        });
    }

    function createGameCard(game) {
        const template = document.getElementById('game-card-template');
        if (!template) return null;

        const langArr = Object.keys(languages).map(k => ({value: k, text: languages[k]}));
        const clone = template.content.cloneNode(true);
        const card = clone.querySelector('.game-card');
        
        // Set dataset ID
        card.id = `card-${game.id}`;
        card.dataset.gameId = game.id;
        card.dataset.state = game.runtime_state || 'READY';
        card.dataset.engine = game.engine || 'Unknown';
        card.dataset.lines = game.runtime_lines || 0;
        const isRealtime = (game.capabilities && game.capabilities.realtime_hook) || Boolean(game.is_realtime_hook);
        card.dataset.isRealtime = isRealtime ? 'true' : 'false';
        
        // Sync Button
        const needsSync = localStorage.getItem('atm_needs_sync_' + String(game.id)) === 'true';
        if (needsSync) {
            const btnStart = card.querySelector('.btn-action-start');
            if (btnStart) {
                btnStart.classList.remove('btn-start', 'btn-success', 'btn-secondary');
                btnStart.classList.add('btn-delete', 'heartbeat-neon-red');
                btnStart.removeAttribute('data-i18n');
                btnStart.textContent = t('games.btn_sync');
            }
        }
        
        // Anti-XSS: textContent ONLY
        const gameName = game.game_name || 'Unknown';
        const nameEl = card.querySelector('.game-name');
        nameEl.textContent = gameName;
        nameEl.title = gameName;
        const pathEl = card.querySelector('.game-path');
        const exePath = game.exe_path || '';
        pathEl.textContent = exePath;
        pathEl.title = exePath;
        const badgeEl = card.querySelector('.engine-badge');
        if (badgeEl) {
            badgeEl.textContent = game.engine === 'Bakin' ? 'Bakin (BETA)' : (game.engine || 'Unknown');
            badgeEl.dataset.engine = game.engine || 'Unknown';
        }
        
        // Avatar
        const avatar = card.querySelector('.game-avatar');
        if (avatar) {
            avatar.textContent = gameName.charAt(0).toUpperCase();
        }

        // Build Selectors
        const engineSel = card.querySelector('.engine-select');
        buildOptions(engineSel, getEngineOptions(), game.translator);
        updateCardEngineWarning(card);

        const srcSel = card.querySelector('.source-select');
        buildOptions(srcSel, langArr, game.input_lang, false);

        const tgtSel = card.querySelector('.target-select');
        buildOptions(tgtSel, langArr, game.output_lang, true);

        const btnPlay = card.querySelector('.btn-play');
        if (btnPlay) {
            if (card.dataset.state === 'TRANSLATING') {
                btnPlay.disabled = true;
                btnPlay.setAttribute('data-i18n-title', 'card.play_disabled_translating');
                btnPlay.title = window.ATM.i18n ? window.ATM.i18n.t('card.play_disabled_translating') : 'Game is translating';
            } else {
                btnPlay.disabled = false;
                btnPlay.setAttribute('data-i18n-title', 'card.play_tooltip');
                btnPlay.title = window.ATM.i18n ? window.ATM.i18n.t('card.play_tooltip') : 'Play Game';
            }
        }

        const checkbox = card.querySelector('.game-card-checkbox');
        if (checkbox) {
            checkbox.checked = selectedGameIds.has(game.id);
            if (selectedGameIds.has(game.id)) {
                card.classList.add('is-selected');
            }
        }

        // Steam Readiness Badge & Mod buttons configuration
        const isSteamGame = Boolean(game.steam_app_id);
        const supportsPersistent = Boolean(game.capabilities && game.capabilities.supports_persistent_mod);
        const isPersistent = Boolean(game.persistent_mod);

        const steamBadge = card.querySelector('.badge-steam-ready');
        if (steamBadge) {
            // Show badge if Steam game and (offline engine or persistent mod active)
            if (isSteamGame && (!isRealtime || isPersistent)) {
                steamBadge.style.display = 'inline-block';
            } else {
                steamBadge.style.display = 'none';
            }
        }

        const btnSelfHeal = card.querySelector('.btn-self-heal');
        const btnInstallMod = card.querySelector('.btn-install-mod');
        const btnRevertMod = card.querySelector('.btn-revert-mod');
        const btnMoreWrapper = card.querySelector('.card-more-wrapper');

        if (supportsPersistent) {
            if (isPersistent) {
                if (btnInstallMod) btnInstallMod.style.display = 'none';
                if (btnRevertMod) btnRevertMod.style.display = 'flex';
                if (btnSelfHeal) btnSelfHeal.style.display = 'flex';
            } else {
                if (btnInstallMod) btnInstallMod.style.display = 'flex';
                if (btnRevertMod) btnRevertMod.style.display = 'none';
                if (btnSelfHeal) btnSelfHeal.style.display = 'none';
            }
        } else {
            // Non-Unity engines (RPG Maker, Ren'Py) support self-heal directly
            if (btnInstallMod) btnInstallMod.style.display = 'none';
            if (btnRevertMod) btnRevertMod.style.display = 'none';
            if (btnSelfHeal) btnSelfHeal.style.display = 'flex';
        }

        if (btnMoreWrapper) {
            const hasAny = (btnSelfHeal && btnSelfHeal.style.display !== 'none') ||
                           (btnInstallMod && btnInstallMod.style.display !== 'none') ||
                           (btnRevertMod && btnRevertMod.style.display !== 'none');
            btnMoreWrapper.style.display = hasAny ? 'inline-flex' : 'none';
        }

        return clone;
    }

    function appendGameCard(game) {
        const container = getContainer();
        if (!container) return;
        
        const clone = createGameCard(game);
        if (clone) {
            container.appendChild(clone);
            const card = document.getElementById(`card-${game.id}`);
            if (card) {
                updateCardPartial(card, card.dataset.state, 0);
            }
            const btnMode = document.getElementById('games-select-mode-btn');
            if (btnMode && !isSelectionMode) {
                btnMode.style.display = 'inline-flex';
            }
            if (window.ATM.i18n && typeof window.ATM.i18n.updateDOM === 'function') {
                window.ATM.i18n.updateDOM();
            }
        }
    }

    // TASK 3: Render Transaction using DocumentFragment and replaceChildren
    async function loadGames() {
        const container = getContainer();
        if (!container) return;
        if (isSelectionMode) {
            exitSelectionMode();
        }

        try {
            const data = await window.ATM.api.get('games');
            const games = data.games || [];
            
            const btnMode = document.getElementById('games-select-mode-btn');
            if (btnMode) {
                btnMode.style.display = games.length > 0 ? 'inline-flex' : 'none';
            }

            if (games.length === 0) {
                renderEmptyState(container);
                return;
            }

            const template = document.getElementById('game-card-template');
            if (!template) {
                console.error("Missing game-card-template in HTML");
                return;
            }

            const fragment = document.createDocumentFragment();
            const langArr = Object.keys(languages).map(k => ({value: k, text: languages[k]}));

            games.forEach(game => {
                const clone = createGameCard(game);
                if (clone) fragment.appendChild(clone);
            });

            // Commit Transaction - single DOM manipulation
            container.replaceChildren(fragment);

            // Re-apply states and start pollers if needed
            games.forEach(game => {
                const card = document.getElementById(`card-${game.id}`);
                if (card) {
                    card.dataset.lines = game.runtime_lines || 0;
                    card.dataset.engine = game.engine || 'Unknown';
                    const isRealtime = (game.capabilities && game.capabilities.realtime_hook) || Boolean(game.is_realtime_hook);
                    card.dataset.isRealtime = isRealtime ? 'true' : 'false';
                    const pct = game.runtime_total ? Math.round((game.runtime_progress / game.runtime_total) * 100) : 0;
                    const initialStatus = (game.runtime_state === 'TRANSLATING' && isRealtime) ? {
                        code: 'translation.realtime_running',
                        translated_lines: game.runtime_lines || 0
                    } : null;
                    updateCardPartial(card, card.dataset.state, pct, initialStatus);
                    
                    if (card.dataset.state === 'TRANSLATING') {
                        startPoller(game.id, card);
                    }
                }
            });

            // Update i18n
            if (window.ATM.i18n && window.ATM.i18n.updateDOM) window.ATM.i18n.updateDOM();

        } catch (e) {
            console.error("Failed to load games:", e);
            renderErrorState(container, e.message || 'Network Timeout');
        }
    }

    function buildOptions(select, opts, selected, excludeAuto = false) {
        select.textContent = ''; // Clear options
        opts.forEach(opt => {
            if (excludeAuto && opt.value === 'auto') return;
            const option = document.createElement('option');
            option.value = opt.value;
            option.textContent = opt.text;
            if (opt.value === selected) option.selected = true;
            select.appendChild(option);
        });
    }

    function renderEmptyState(container) {
        const div = document.createElement('div');
        div.className = 'empty-state';
        div.style.textAlign = 'center';
        div.style.padding = '40px';
        const h3 = document.createElement('h3');
        h3.dataset.i18n = 'dashboard.empty_title';
        h3.textContent = window.ATM.i18n.t('dashboard.empty_title');
        const p = document.createElement('p');
        p.dataset.i18n = 'dashboard.empty_desc';
        p.textContent = window.ATM.i18n.t('dashboard.empty_desc');
        div.appendChild(h3);
        div.appendChild(p);
        container.replaceChildren(div);
    }

    function renderErrorState(container, errorMsg = '') {
        const div = document.createElement('div');
        div.className = 'empty-state';
        div.style.textAlign = 'center';
        div.style.padding = '40px';
        const h3 = document.createElement('h3');
        h3.textContent = window.ATM.i18n.t('toast.connection_error');
        const p = document.createElement('p');
        p.textContent = errorMsg;
        p.style.color = 'var(--text-muted)';
        div.appendChild(h3);
        div.appendChild(p);
        container.replaceChildren(div);
    }

    // TASK 5: Partial UI update - Never recreate the card
    function updateCardPartial(card, state, percent = 0, statusObj = null) {
        card.dataset.state = state;
        
        const btnStart = card.querySelector('.btn-action-start');
        const progContainer = card.querySelector('.progress-container');
        const progBarFill = card.querySelector('.progress-bar-fill');
        const progPercent = card.querySelector('.progress-percent');
        const progStatus = card.querySelector('.progress-status');
        const statusBadge = card.querySelector('.status-badge');

        if (!btnStart) return;

        // Independent Play Button state management
        const btnPlay = card.querySelector('.btn-play');
        if (btnPlay) {
            if (state === 'TRANSLATING') {
                btnPlay.disabled = true;
                btnPlay.setAttribute('data-i18n-title', 'card.play_disabled_translating');
                btnPlay.title = t('card.play_disabled_translating');
            } else {
                btnPlay.disabled = false;
                btnPlay.setAttribute('data-i18n-title', 'card.play_tooltip');
                btnPlay.title = t('card.play_tooltip');
            }
            
            if (state === 'COMPLETE') {
                btnPlay.className = 'btn-success flex-1 btn-play';
                const playSvg = window.ATM.dom.svg(PLAY_ICON_SVG);
                const playSpan = document.createElement('span');
                playSpan.setAttribute('data-i18n', 'card.play_now');
                playSpan.textContent = t('card.play_now');
                btnPlay.replaceChildren(playSvg, playSpan);
            } else {
                btnPlay.className = 'btn-icon btn-play';
                btnPlay.replaceChildren(window.ATM.dom.svg(PLAY_ICON_SVG));
            }
        }

        // Toggle input select availability based on state
        const selects = card.querySelectorAll('.engine-select, .source-select, .target-select');
        if (state === 'TRANSLATING') {
            selects.forEach(s => s.disabled = true);
        } else {
            selects.forEach(s => s.disabled = false);
            updateCardEngineWarning(card);
        }

        // Independent Delete Button state management
        const btnDelete = card.querySelector('.btn-delete[data-action="delete"]');
        if (btnDelete) {
            if (state === 'TRANSLATING') {
                btnDelete.disabled = true;
                btnDelete.style.opacity = '0.5';
                btnDelete.style.cursor = 'not-allowed';
                btnDelete.setAttribute('data-i18n-title', 'card.delete_disabled_translating');
                btnDelete.title = t('card.delete_disabled_translating');
            } else {
                btnDelete.disabled = false;
                btnDelete.style.opacity = '';
                btnDelete.style.cursor = '';
                btnDelete.setAttribute('data-i18n-title', 'card.delete_tooltip');
                btnDelete.title = t('card.delete_tooltip');
            }
        }

        if (state === 'READY') {
            btnStart.setAttribute('data-i18n', 'card.start');
            btnStart.textContent = t('card.start');
            btnStart.className = "btn-start flex-1 btn-action-start";
            btnStart.style.color = "";
            btnStart.style.backgroundColor = "";
            btnStart.style.border = "";
            btnStart.dataset.action = "start";
            progContainer.style.display = 'none';
            progContainer.classList.add('hidden');
            if (statusBadge) {
                statusBadge.setAttribute('data-i18n', 'status.ready');
                statusBadge.textContent = t('status.ready');
                statusBadge.style.backgroundColor = "var(--bg-hover)";
                statusBadge.style.color = "var(--text-muted)";
            }
            
            const needsSync = localStorage.getItem('atm_needs_sync_' + card.dataset.gameId) === 'true';
            if (needsSync) {
                btnStart.classList.remove('btn-start');
                btnStart.classList.add('btn-delete', 'heartbeat-neon-red');
                btnStart.setAttribute('data-i18n', 'games.btn_sync');
                btnStart.textContent = t('games.btn_sync');
            }
        } 
        else if (state === 'TRANSLATING') {
            btnStart.setAttribute('data-i18n', 'card.stop');
            btnStart.textContent = t('card.stop');
            btnStart.className = "btn-delete flex-1 btn-action-start";
            btnStart.style.color = "";
            btnStart.style.backgroundColor = "";
            btnStart.style.border = "";
            btnStart.dataset.action = "start";

            const needsSync = localStorage.getItem('atm_needs_sync_' + card.dataset.gameId) === 'true';
            if (needsSync) {
                btnStart.classList.add('heartbeat-neon-red');
            }

            progContainer.style.display = 'block';
            progContainer.classList.remove('hidden');
            
            const isRealtime = card.dataset.isRealtime === 'true';
            if (isRealtime || (statusObj && statusObj.code === 'translation.realtime_running')) {
                if (progBarFill) {
                    progBarFill.style.width = '100%';
                    progBarFill.classList.add('progress-bar-animated');
                }
                const linesCount = (statusObj && statusObj.translated_lines !== undefined)
                    ? statusObj.translated_lines
                    : (card.dataset.lines ? parseInt(card.dataset.lines, 10) : 0);
                if (progPercent) {
                    progPercent.textContent = `${linesCount} ${t('common.lines')}`;
                }
                if (progStatus) {
                    progStatus.setAttribute('data-i18n', 'translation.realtime_running');
                    progStatus.textContent = t('translation.realtime_running');
                }
            } else {
                if (progBarFill) {
                    progBarFill.classList.remove('progress-bar-animated');
                    progBarFill.style.width = `${Math.min(100, Math.max(0, percent))}%`;
                }
                if (progPercent) progPercent.textContent = `${Math.round(percent)}%`;
                if (progStatus) {
                    const statusCode = (statusObj && (statusObj.code || statusObj.message_code)) || 'card.translating';
                    progStatus.setAttribute('data-i18n', statusCode);
                    progStatus.textContent = t(statusCode);
                }
            }
            
            if (statusBadge) {
                if (statusObj && statusObj.code === 'translation.waiting_for_game_close') {
                    statusBadge.setAttribute('data-i18n', 'status.waiting_for_game_close');
                    statusBadge.textContent = t('status.waiting_for_game_close');
                    statusBadge.style.backgroundColor = "rgba(245, 158, 11, 0.15)";
                    statusBadge.style.color = "var(--warning, #f59e0b)";
                } else {
                    statusBadge.setAttribute('data-i18n', 'status.running');
                    statusBadge.textContent = t('status.running');
                    statusBadge.style.backgroundColor = "rgba(59, 130, 246, 0.1)"; // accent tinted
                    statusBadge.style.color = "var(--accent)";
                }
            }
        }
        else if (state === 'COMPLETE') {
            btnStart.className = "btn-icon btn-warning btn-action-start";
            btnStart.removeAttribute('data-i18n');
            btnStart.replaceChildren(window.ATM.dom.svg('<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="23 4 23 10 17 10"></polyline><path d="M20.49 15a9 9 0 1 1-2.12-9.36L23 10"></path></svg>'));
            btnStart.setAttribute('data-i18n-title', 'card.retranslate');
            btnStart.title = t('card.retranslate');
            btnStart.style.color = "";
            btnStart.style.backgroundColor = "";
            btnStart.style.border = "";
            btnStart.dataset.action = "start";
            progContainer.style.display = 'none';
            progContainer.classList.add('hidden');
            
            if (statusBadge) {
                statusBadge.setAttribute('data-i18n', 'status.completed');
                statusBadge.textContent = t('status.completed');
                statusBadge.style.backgroundColor = "rgba(16, 185, 129, 0.1)"; // success tinted
                statusBadge.style.color = "var(--success)";
            }
            
            const needsSync = localStorage.getItem('atm_needs_sync_' + card.dataset.gameId) === 'true';
            if (needsSync) {
                btnStart.className = "btn-delete heartbeat-neon-red flex-1 btn-action-start";
                btnStart.setAttribute('data-i18n', 'games.btn_sync');
                btnStart.textContent = t('games.btn_sync');
                btnStart.removeAttribute('data-i18n-title');
                btnStart.removeAttribute('title');
                btnStart.dataset.action = "start";
                // Restore Play button to icon if Sync is needed to avoid width overflow
                if (btnPlay) {
                    btnPlay.className = 'btn-icon btn-play';
                    btnPlay.replaceChildren(window.ATM.dom.svg(PLAY_ICON_SVG));
                }
            }
        }
        else if (state === 'INTERRUPTED') {
            btnStart.setAttribute('data-i18n', 'card.resume');
            btnStart.textContent = t('card.resume');
            btnStart.className = "btn-warning flex-1 btn-action-start";
            btnStart.style.color = "";
            btnStart.style.backgroundColor = "";
            btnStart.style.border = "";
            btnStart.dataset.action = "start";
            progContainer.style.display = 'block';
            progContainer.classList.remove('hidden');
            if (progStatus) {
                const intCode = (statusObj && (statusObj.code || statusObj.message_code)) || 'status.paused';
                progStatus.setAttribute('data-i18n', intCode);
                progStatus.textContent = t(intCode);
            }
            
            if (statusBadge) {
                statusBadge.setAttribute('data-i18n', 'status.paused');
                statusBadge.textContent = t('status.paused');
                statusBadge.style.backgroundColor = "rgba(245, 158, 11, 0.1)"; // warning tinted
                statusBadge.style.color = "var(--warning)";
            }
            
            const needsSync = localStorage.getItem('atm_needs_sync_' + card.dataset.gameId) === 'true';
            if (needsSync) {
                btnStart.classList.remove('btn-warning');
                btnStart.classList.add('btn-delete', 'heartbeat-neon-red');
                btnStart.setAttribute('data-i18n', 'games.btn_sync');
                btnStart.textContent = t('games.btn_sync');
                btnStart.dataset.action = "start";
            }
        }
        else {
            // Fallback for unknown states
            btnStart.removeAttribute('data-i18n');
            btnStart.textContent = state;
            btnStart.className = "btn-secondary flex-1 btn-action-start";
            btnStart.style.color = "";
            btnStart.style.backgroundColor = "";
            btnStart.style.border = "";
            btnStart.dataset.action = "start";
            progContainer.style.display = 'none';
            progContainer.classList.add('hidden');
        }
    }

    // Reconnection Overlay & Polling when restarting ATM
    function showReconnectingOverlay() {
        let overlay = document.getElementById('reconnect-overlay');
        if (!overlay) {
            overlay = document.createElement('div');
            overlay.id = 'reconnect-overlay';
            overlay.style.cssText = 'position:fixed;top:0;left:0;width:100vw;height:100vh;background:rgba(15,23,42,0.85);backdrop-filter:blur(6px);z-index:999999;display:flex;flex-direction:column;align-items:center;justify-content:center;color:#fff;gap:16px;font-family:inherit;';

            const spinner = document.createElement('div');
            spinner.className = 'spinner';
            spinner.style.cssText = 'width:48px;height:48px;border:4px solid rgba(255,255,255,0.2);border-top-color:#6366f1;border-radius:50%;animation:spin 1s linear infinite;';

            const title = document.createElement('h3');
            title.id = 'reconnect-overlay-title';
            title.style.cssText = 'margin:0;font-size:18px;font-weight:600;';
            title.textContent = t('games.restarting_as_admin');

            const subtitle = document.createElement('p');
            subtitle.id = 'reconnect-overlay-desc';
            subtitle.style.cssText = 'margin:0;color:#94a3b8;font-size:14px;';
            subtitle.textContent = t('games.reconnecting_hint');

            overlay.appendChild(spinner);
            overlay.appendChild(title);
            overlay.appendChild(subtitle);
            document.body.appendChild(overlay);
        } else {
            const title = document.getElementById('reconnect-overlay-title');
            if (title) title.textContent = t('games.restarting_as_admin');
            const subtitle = document.getElementById('reconnect-overlay-desc');
            if (subtitle) subtitle.textContent = t('games.reconnecting_hint');
            overlay.style.display = 'flex';
        }
    }

    function hideReconnectingOverlay() {
        const overlay = document.getElementById('reconnect-overlay');
        if (overlay) {
            overlay.style.display = 'none';
        }
    }

    function pollAndReload() {
        const startTime = Date.now();
        setTimeout(() => {
            const interval = setInterval(async () => {
                try {
                    const res = await fetch(`/api/system/admin-status?t=${Date.now()}`, { cache: 'no-store' });
                    if (res.ok) {
                        const data = await res.json();
                        if (data && data.is_admin === true) {
                            clearInterval(interval);
                            setTimeout(() => {
                                window.location.reload();
                            }, 400);
                            return;
                        }
                    }
                } catch (e) {
                    // Server is restarting (temporary connection refused), continue polling
                }
                if (Date.now() - startTime > 60000) {
                    clearInterval(interval);
                    const overlay = document.getElementById('reconnect-overlay');
                    if (overlay) {
                        while (overlay.firstChild) {
                            overlay.removeChild(overlay.firstChild);
                        }
                        const title = document.createElement('h3');
                        title.style.cssText = 'margin:0;color:#ef4444;font-size:18px;';
                        title.textContent = t('games.reconnect_timeout');

                        const desc = document.createElement('p');
                        desc.style.cssText = 'margin:0;color:#94a3b8;font-size:14px;';
                        desc.textContent = t('games.reconnect_timeout_desc');

                        const btn = document.createElement('button');
                        btn.className = 'btn-primary';
                        btn.style.cssText = 'margin-top:12px;padding:8px 16px;';
                        btn.textContent = t('games.btn_reload');
                        btn.onclick = () => window.location.reload();

                        overlay.appendChild(title);
                        overlay.appendChild(desc);
                        overlay.appendChild(btn);
                    }
                }
            }, 800);
        }, 800);
    }

    async function promptAndRestartAsAdmin() {
        const msg = t('games.admin_required_msg');
        let agreed = false;
        if (window.ATM.Modals && typeof window.ATM.Modals.confirm === 'function') {
            const mRes = await window.ATM.Modals.confirm(msg);
            agreed = !!(mRes && (mRes === true || mRes.agreed === true));
        } else {
            agreed = window.confirm(msg);
        }

        if (!agreed) {
            if (window.ATM.Toast) {
                window.ATM.Toast.show(t('games.restart_admin_cancelled'), 'warning');
            }
            return false;
        }

        // Show overlay immediately so user knows Windows UAC is prompting
        showReconnectingOverlay();

        try {
            const res = await window.ATM.api.post('system/restart-as-admin');
            if (res && res.status === 'cancelled') {
                hideReconnectingOverlay();
                if (window.ATM.Toast) {
                    window.ATM.Toast.show(t('games.restart_admin_cancelled'), 'warning');
                }
                return false;
            }

            if (res && (res.status === 'restarting' || res.status === 'already_admin')) {
                if (res.status === 'already_admin') {
                    hideReconnectingOverlay();
                    window.location.reload();
                    return true;
                }
                pollAndReload();
                return true;
            }

            if (res && res.status === 'error') {
                hideReconnectingOverlay();
                if (window.ATM.Toast) {
                    window.ATM.Toast.show(res.error || t('games.restart_admin_failed'), 'error');
                }
                return false;
            }
        } catch (err) {
            console.error('Error restarting as admin:', err);
            // If the old server terminated very quickly before responding, keep polling
            pollAndReload();
            return true;
        }
        return false;
    }

    // Start / Stop Logic
    async function handleStartStop(gameId, card) {
        const currentState = card.dataset.state;
        const btnStart = card.querySelector('[data-action="start"]');

        if (currentState === 'TRANSLATING') {
            // Stop
            btnStart.disabled = true;
            updateCardPartial(card, 'READY');
            cleanupPoller(gameId); // Cleanup poller immediately
            await window.ATM.api.post('games/stop', { game_id: gameId }).catch(()=>{});
            btnStart.disabled = false;
        } else if (localStorage.getItem('atm_needs_sync_' + gameId) === 'true') {
            btnStart.disabled = true;
            try {
                const syncRes = await window.ATM.api.post('games/sync', { game_id: gameId });
                localStorage.removeItem('atm_needs_sync_' + gameId);
                const wsRefreshBtn = document.querySelector('.btn-refresh-workspace');
                if (wsRefreshBtn) wsRefreshBtn.classList.remove('heartbeat-neon-red', 'btn-needs-sync');
                if (window.ATM.events) window.ATM.events.publish('cache:synced', { gameId });
                updateCardPartial(card, currentState || 'READY', parseFloat(card.dataset.percent || '0'));
                if (window.ATM.Toast) {
                    if (syncRes && syncRes.status === 'warning') {
                        const warnMsg = (syncRes.code && window.ATM.i18n ? window.ATM.i18n.t(syncRes.code) : null) || syncRes.message || 'File locked.';
                        window.ATM.Toast.show(warnMsg, 'warning');
                    } else if (syncRes && syncRes.status === 'error') {
                        const errMsg = (syncRes.code && window.ATM.i18n ? window.ATM.i18n.t(syncRes.code) : null) || syncRes.error || t('error.sync_failed');
                        window.ATM.Toast.show(errMsg, 'error');
                    } else {
                        const now = new Date();
                        const timeStr = now.getHours().toString().padStart(2, '0') + ':' + now.getMinutes().toString().padStart(2, '0') + ':' + now.getSeconds().toString().padStart(2, '0');
                        window.ATM.Toast.show(t('workspace.sync_success', { time: timeStr }), 'success');
                    }
                }
            } catch (err) {
                if (window.ATM.Toast) {
                    window.ATM.Toast.show((err && (err.error || err.message)) || t('error.sync_failed'), 'error');
                }
            } finally {
                btnStart.disabled = false;
            }
            return;
        } else {
            // Check engine configuration before starting
            const engineSel = card.querySelector('.engine-select');
            const selectedEngine = engineSel ? engineSel.value : 'google';
            if (!isEngineConfigured(selectedEngine)) {
                if (window.ATM.Toast) {
                    const engineName = selectedEngine.toUpperCase();
                    const msg = t('toast.no_ai_key', { provider: engineName, engine: engineName });
                    window.ATM.Toast.show(msg, 'error');
                }
                updateCardEngineWarning(card);
                return;
            }

            // Start
            btnStart.disabled = true;
            
            try {
                localStorage.removeItem('atm_needs_sync_' + gameId);
                const wsRefreshBtn = document.querySelector('.btn-refresh-workspace');
                if (wsRefreshBtn) wsRefreshBtn.classList.remove('heartbeat-neon-red', 'btn-needs-sync');
                
                const isRealtime = card.dataset.isRealtime === 'true';
                const initialStatus = isRealtime ? {
                    code: 'translation.realtime_running',
                    translated_lines: card.dataset.lines ? parseInt(card.dataset.lines, 10) : 0
                } : null;
                updateCardPartial(card, 'TRANSLATING', 0, initialStatus);
                
                const res = await window.ATM.api.post('games/start', { game_id: gameId });

                if (res.status === 'admin_required') {
                    updateCardPartial(card, 'READY');
                    await promptAndRestartAsAdmin();
                    return;
                }

                // [PAYWALL HOOK] Open PRO License Modal from the 4th new game onwards
                if (res.status === 'payment_required') {
                    updateCardPartial(card, 'READY');
                    if (window.ATM.LicenseModal) {
                        window.ATM.LicenseModal.open(res);
                    }
                    return;
                }
                
                if (res.status === 'unicode_error') {
                    updateCardPartial(card, 'READY');
                    const msg = t('games.unicode_error_msg') || (res.message || 'Game path contains non-ASCII characters');
                    
                    let agreed = false;
                    if (window.ATM.Modals && typeof window.ATM.Modals.confirm === 'function') {
                        const mRes = await window.ATM.Modals.confirm(msg);
                        agreed = !!(mRes && (mRes === true || mRes.agreed === true));
                    } else {
                        agreed = window.confirm(msg);
                    }
                    
                    if (agreed) {
                        try {
                            const fixRes = await window.ATM.api.post('games/fix-unicode-path', { game_id: gameId });
                            if (fixRes && fixRes.status === 'success') {
                                if (window.ATM.Toast) {
                                    window.ATM.Toast.show(t('games.auto_fix_success'), 'success');
                                }
                                if (fixRes.new_exe_path) {
                                    const pathEl = card.querySelector('.game-path');
                                    if (pathEl) {
                                        pathEl.textContent = fixRes.new_exe_path;
                                        pathEl.title = fixRes.new_exe_path;
                                    }
                                }
                                await loadGames();
                                const updatedCard = document.getElementById(`card-${gameId}`);
                                setTimeout(() => {
                                    handleStartStop(gameId, updatedCard || card);
                                }, 300);
                            } else {
                                if (window.ATM.Toast) {
                                    const errMsg = (fixRes && fixRes.code ? t(fixRes.code) : null) || fixRes?.error || t('games.auto_fix_error');
                                    window.ATM.Toast.show(errMsg, 'error');
                                }
                            }
                        } catch(fe) {
                            if (window.ATM.Toast) window.ATM.Toast.show(fe.message || t('games.auto_fix_error'), 'error');
                        }
                    }
                    return;
                }

                if (res.status === 'busy' || res.status === 'error') {
                    updateCardPartial(card, 'READY');
                    if (window.ATM.Toast) {
                        const errMsg = (res.code && window.ATM.i18n ? window.ATM.i18n.t(res.code, res.params) : null)
                            || res.message
                            || res.error
                            || (window.ATM.i18n ? window.ATM.i18n.t('toast.start_failed') : 'Start failed');
                        window.ATM.Toast.show(errMsg, 'error');
                    }
                    return;
                }
                
                startPoller(gameId, card);
            } catch(e) {
                updateCardPartial(card, 'READY');
                if (window.ATM.Toast) {
                    const fallback = window.ATM.i18n ? window.ATM.i18n.t('toast.start_failed') : window.ATM.i18n.t('toast.start_failed');
                    window.ATM.Toast.show(e.message || fallback, "error");
                }
            } finally {
                btnStart.disabled = false;
            }
        }
    }

    // TASK 5: Polling Lifecycle (Stale-Response Protection, Cleanup)
    function startPoller(gameId, card) {
        if (!window.ATM.ProgressManager) return;
        
        window.ATM.ProgressManager.start(
            gameId + '_translate',
            `games/translation-status?game_id=${gameId}`,
            (status) => {
                // Ignore if card state was manually changed or if card was removed from DOM
                if (!document.contains(card) || card.dataset.state !== 'TRANSLATING') {
                    window.ATM.ProgressManager.stop(gameId + '_translate');
                    return;
                }

                if (status.status === 'admin_required') {
                    window.ATM.ProgressManager.stop(gameId + '_translate');
                    updateCardPartial(card, 'READY');
                    promptAndRestartAsAdmin();
                    return;
                }

                const isFinished = status.done || status.status === 'failed' || status.status === 'cancelled' || status.status === 'interrupted' || (Boolean(status.error) && !status.running);
                if (isFinished) {
                    const isRealtimeFinished = (status.code === 'translation.realtime_finished' || status.code === 'translation.ready');
                    const isInterrupted = status.status === 'interrupted' || status.code === 'status.interrupted';
                    const hasError = Boolean(status.error) || status.status === 'failed';
                    const nextState = isInterrupted ? 'INTERRUPTED' : ((hasError || isRealtimeFinished || status.status === 'cancelled') ? 'READY' : 'COMPLETE');
                    updateCardPartial(card, nextState);
                    
                    if (window.ATM.events) {
                        window.ATM.events.publish('translation_progress', { gameId, state: nextState, percent: 100, status });
                    }
                    
                    if ((hasError || status.details) && status.code !== 'translation.cancelled' && status.code !== 'status.cancelled' && window.ATM.Toast) {
                        const i18n = window.ATM.i18n;
                        const errMsg = (status.code && i18n ? i18n.t(status.code, status.params || {}) : null)
                            || status.error
                            || status.details
                            || (i18n ? i18n.t('status.failed') : null)
                            || 'Translation Failed';
                        window.ATM.Toast.show(errMsg, 'error');
                    }
                    window.ATM.ProgressManager.stop(gameId + '_translate');
                    return;
                }
                
                if (status.translated_lines !== undefined) {
                    card.dataset.lines = status.translated_lines;
                }
                const pct = (status.total > 0) ? (status.progress / status.total) * 100 : 0;
                updateCardPartial(card, 'TRANSLATING', pct, status);
                
                if (window.ATM.events) {
                    window.ATM.events.publish('translation_progress', { gameId, state: 'TRANSLATING', percent: pct, status });
                }
            }
        );
    }

    function cleanupPoller(gameId) {
        if (window.ATM.ProgressManager) {
            window.ATM.ProgressManager.stop(gameId + '_translate');
        }
    }

    async function handlePlay(gameId) {
        const card = document.getElementById(`card-${gameId}`);
        if (card && card.dataset.state === 'TRANSLATING') {
            const warnMsg = window.ATM.i18n ? window.ATM.i18n.t('toast.game_translating') : 'Game is currently translating!';
            if (window.ATM.Toast) window.ATM.Toast.show(warnMsg, "warning");
            return;
        }
        const btnPlay = card ? card.querySelector('[data-action="play"]') : null;
        if (btnPlay) btnPlay.disabled = true;
        try {
            if (localStorage.getItem('atm_needs_sync_' + gameId) === 'true') {
                try {
                    await window.ATM.api.post('games/sync', { game_id: gameId });
                    localStorage.removeItem('atm_needs_sync_' + gameId);
                    if (window.ATM.events) window.ATM.events.publish('cache:synced', { gameId });
                    if (card) updateCardPartial(card, card.dataset.state || 'READY', parseFloat(card.dataset.percent || '0'));
                } catch (syncErr) {
                    console.warn('Auto-sync before play failed:', syncErr);
                }
            }
            const initMsg = window.ATM.i18n ? window.ATM.i18n.t('toast.initializing') : 'Initializing...';
            if (window.ATM.Toast) window.ATM.Toast.show(initMsg, "info");
            const res = await window.ATM.api.post('games/play', { game_id: gameId });
            if (res && res.status === 'admin_required') {
                await promptAndRestartAsAdmin();
                return;
            }
            if (res && res.status === 'error') {
                const fallback = window.ATM.i18n ? window.ATM.i18n.t('toast.play_failed') : 'Play failed';
                const code = res.code;
                const msg = (window.ATM.i18n && code && window.ATM.i18n.t(code)) ? window.ATM.i18n.t(code) : (res.error || fallback);
                if (window.ATM.Toast) window.ATM.Toast.show(msg, "error");
            }
        } catch(e) {
            if (window.ATM.Toast) {
                const fallback = window.ATM.i18n ? window.ATM.i18n.t('toast.play_failed') : 'Play failed';
                const code = e.code || (e.data && e.data.code);
                const msg = (window.ATM.i18n && code && window.ATM.i18n.t(code)) ? window.ATM.i18n.t(code) : (e.error || e.message || fallback);
                window.ATM.Toast.show(msg, "error");
            }
        } finally {
            if (btnPlay && (!card || card.dataset.state !== 'TRANSLATING')) {
                btnPlay.disabled = false;
            }
        }
    }

    async function handleSelfHeal(gameId, card) {
        const btn = card ? card.querySelector('[data-action="self-heal"]') : null;
        if (btn) btn.disabled = true;
        try {
            const res = await window.ATM.api.post('games/self-heal', { game_id: gameId });
            if (res && res.status === 'success') {
                if (window.ATM.Toast) window.ATM.Toast.show(t('games.self_heal_success'), 'success');
            } else {
                const errMsg = res ? (res.error || 'Failed') : 'Failed';
                if (window.ATM.Toast) window.ATM.Toast.show(t('games.self_heal_failed', { error: errMsg }), 'error');
            }
        } catch (e) {
            console.error('Self heal failed', e);
            if (window.ATM.Toast) window.ATM.Toast.show(e.message || 'Error', 'error');
        } finally {
            if (btn) btn.disabled = false;
        }
    }

    async function handleInstallMod(gameId, card) {
        const btn = card ? card.querySelector('[data-action="install-mod"]') : null;
        if (btn) btn.disabled = true;
        try {
            const res = await window.ATM.api.post('games/install-mod', { game_id: gameId });
            if (res && res.status === 'success') {
                if (window.ATM.Toast) window.ATM.Toast.show(t('games.install_mod_success'), 'success');
                await loadGames();
            } else {
                const errMsg = res ? (res.error || 'Failed') : 'Failed';
                if (window.ATM.Toast) window.ATM.Toast.show(t('games.install_mod_failed', { error: errMsg }), 'error');
                if (btn) btn.disabled = false;
            }
        } catch (e) {
            console.error('Install mod failed', e);
            if (window.ATM.Toast) window.ATM.Toast.show(e.message || 'Error', 'error');
            if (btn) btn.disabled = false;
        }
    }

    async function handleRevertMod(gameId, card) {
        const confirmMsg = t('games.revert_mod_confirm');
        const confirmed = await window.ATM.Modals.confirm(confirmMsg);
        if (!confirmed) return;

        const btn = card ? card.querySelector('[data-action="revert-mod"]') : null;
        if (btn) btn.disabled = true;
        try {
            const res = await window.ATM.api.post('games/revert-mod', { game_id: gameId });
            if (res && res.status === 'success') {
                if (window.ATM.Toast) window.ATM.Toast.show(t('games.revert_mod_success'), 'success');
                await loadGames();
            } else {
                const errMsg = res ? (res.error || 'Failed') : 'Failed';
                if (window.ATM.Toast) window.ATM.Toast.show(t('games.revert_mod_failed', { error: errMsg }), 'error');
                if (btn) btn.disabled = false;
            }
        } catch (e) {
            console.error('Revert mod failed', e);
            if (window.ATM.Toast) window.ATM.Toast.show(e.message || 'Error', 'error');
            if (btn) btn.disabled = false;
        }
    }

    // TASK 4: Local Mutation
    async function handleDelete(gameId, card) {
        const btnDel = card.querySelector('[data-action="delete"]');
        if (btnDel) btnDel.disabled = true;

        let sizeMb = 0;
        try {
            const sizeRes = await window.ATM.api.get(`games/delete-info?game_id=${gameId}`);
            if (sizeRes.status === 'success' && sizeRes.size_mb) {
                sizeMb = sizeRes.size_mb;
            }
        } catch (e) {
            console.warn("Failed to get game delete info", e);
        }

        const msg = t('card.delete_confirm');
        const cbLabel = t('card.delete_purge_data', { size: sizeMb });

        const result = await window.ATM.Modals.confirm(msg, { checkboxLabel: cbLabel });
        if (!result || !result.agreed) {
            if (btnDel) btnDel.disabled = false;
            return;
        }

        try {
            await window.ATM.api.post('games/delete', { game_id: gameId, purge_data: result.checked });
            
            // Clean up poller to avoid zombie requests
            cleanupPoller(gameId);
            
            // Clean up sync state in localStorage
            localStorage.removeItem('atm_needs_sync_' + gameId);
            
            // Local mutation: Remove from DOM
            card.remove();
            
            if (window.ATM.events) {
                window.ATM.events.publish('game:deleted', { gameId, purgeData: result.checked });
            }
            
            if (window.ATM.Toast) window.ATM.Toast.show(window.ATM.i18n.t('toast.delete_success'));
            
            // Check if empty
            const container = getContainer();
            if (container && container.querySelectorAll('.game-card').length === 0) {
                renderEmptyState(container);
                const btnMode = document.getElementById('games-select-mode-btn');
                if (btnMode) btnMode.style.display = 'none';
            }
        } catch(e) {
            if (btnDel) btnDel.disabled = false;
            if (window.ATM.Toast) window.ATM.Toast.show(window.ATM.i18n.t('toast.delete_error'), true);
        }
    }
    
    // Refresh function for Add Game
    async function refreshLibrary() {
        await loadGames();
    }
    
    if (window.ATM.events) {
        window.ATM.events.subscribe('force_poller_restart', (data) => {
            const card = document.getElementById(`card-${data.gameId}`);
            if (card) {
                updateCardPartial(card, 'TRANSLATING', 0);
                startPoller(data.gameId, card);
            }
        });
        window.ATM.events.subscribe('lang:changed', () => {
            refreshAllEngineSelects();
            loadGames();
            updateSelectionUI();
        });
    }

    return {
        init,
        loadGames,
        load: loadGames, // Alias for app.js
        refreshLibrary,
        updateCardSyncState,
        refreshAllCardsSyncState
    };
})();

