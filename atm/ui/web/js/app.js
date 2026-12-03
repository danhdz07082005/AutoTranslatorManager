window.ATM = window.ATM || {};
window.ATM.state = window.ATM.state || {};
window.ATM.features = window.ATM.features || {};
window.ATM.ui = window.ATM.ui || {};
window.ATM.core = window.ATM.core || {};

let isInitialized = false;
function initWorkspace() {
    if (isInitialized) return;
    isInitialized = true;
    
    console.log('[ATM Workspace] System Initializing...');
    
    const helloScreen = document.getElementById('hello-screen');
    const loadingBar = document.getElementById('hello-loading-bar');
    const helloPolygon = helloScreen ? helloScreen.querySelector('.intro-logo-svg polygon') : null;
    const helloLetters = helloScreen ? helloScreen.querySelector('.hello-letters') : null;
    
    if (helloScreen && loadingBar) {
        if (helloPolygon) {
            helloPolygon.style.animation = 'none';
            helloPolygon.style.strokeDasharray = '65';
            helloPolygon.style.strokeDashoffset = '65';
            helloPolygon.style.transition = 'stroke-dashoffset 0.1s linear';
        }
        if (helloLetters) {
            requestAnimationFrame(() => {
                helloLetters.classList.add('assembled');
            });
        }
        let pct = 0;
        const interval = setInterval(() => {
            pct += (100 / 25);
            const currentPct = Math.min(pct, 100);
            loadingBar.style.width = currentPct + '%';
            if (helloPolygon) {
                const offset = Math.max(0, 65 * (1 - currentPct / 100));
                helloPolygon.style.strokeDashoffset = offset.toFixed(1);
            }
            if (pct >= 100) {
                clearInterval(interval);
                if (helloPolygon) {
                    helloPolygon.style.strokeDashoffset = '0';
                    helloPolygon.style.filter = 'drop-shadow(0 0 12px var(--accent))';
                }
                helloScreen.style.opacity = '0';
                helloScreen.style.transition = 'opacity 0.5s ease';
                setTimeout(() => helloScreen.style.display = 'none', 500);
            }
        }, 100);
    }
    
    // --- Nơi khởi tạo các module ---
    try {
        if (window.ATM.Theme) window.ATM.Theme.init();
        if (window.ATM.Modals) window.ATM.Modals.init();
        if (window.ATM.LicenseModal) window.ATM.LicenseModal.init();
        if (window.ATM.Games) window.ATM.Games.init();
        if (window.ATM.Settings) window.ATM.Settings.init();
        if (window.ATM.Data) window.ATM.Data.init();
        if (window.ATM.Glossary) window.ATM.Glossary.init();
        if (window.ATM.Editor) window.ATM.Editor.init();
        if (window.ATM.TM) window.ATM.TM.init();
    } catch (e) {
        console.error("Initialization Error: ", e);
    }
    
    // Initial i18n render: single deterministic entry point (do not rely on setLang/game-list side effects)
    if (window.ATM.i18n) window.ATM.i18n.updateDOM();
    document.documentElement.classList.remove('fouc-guard');
    
    // Tải dữ liệu ban đầu và dọn màn hình chờ khi thực sự xong
    Promise.all([
        window.ATM.Settings ? window.ATM.Settings.load() : Promise.resolve(),
        window.ATM.Data ? window.ATM.Data.refresh(true) : Promise.resolve()
    ]).catch(e => {
        console.error("Data Load Error: ", e);
    });
    
    async function syncAllPendingGames() {
        const pendingGameIds = [];
        for (let i = 0; i < localStorage.length; i++) {
            const key = localStorage.key(i);
            if (key && key.startsWith('atm_needs_sync_') && localStorage.getItem(key) === 'true') {
                pendingGameIds.push(key.replace('atm_needs_sync_', ''));
            }
        }
        for (const gId of pendingGameIds) {
            try {
                if (window.ATM.api) {
                    await window.ATM.api.post('games/sync', { game_id: gId });
                }
                localStorage.removeItem('atm_needs_sync_' + gId);
            } catch (e) {
                console.warn('Auto-sync on exit failed for', gId, e);
            }
        }
    }

    // --- Shutdown Logic ---
    const exitBtn = document.getElementById('exit-btn');
    if (exitBtn) {
        exitBtn.addEventListener('click', async () => {
            if (window.ATM.Editor && typeof window.ATM.Editor.confirmDiscard === 'function') {
                if (!(await window.ATM.Editor.confirmDiscard())) return;
            }
            if (window.ATM.Glossary && typeof window.ATM.Glossary.confirmDiscard === 'function') {
                if (!(await window.ATM.Glossary.confirmDiscard())) return;
            }

            const msg = window.ATM.i18n ? (window.ATM.i18n.t('confirm.exit') || '') : '';
            const confirmed = await window.ATM.Modals.confirm(msg);
            if (confirmed) {
                await syncAllPendingGames();
                const goodbye = document.getElementById('goodbye-screen');
                if (goodbye) {
                    goodbye.style.display = 'flex';
                    if (window.ATM.i18n && window.ATM.i18n.updateDOM) {
                        window.ATM.i18n.updateDOM();
                    }
                    const goodbyeBar = document.getElementById('goodbye-loading-bar');
                    const goodbyePolygon = goodbye.querySelector('.intro-logo-svg polygon');
                    const goodbyeLetters = goodbye.querySelector('.goodbye-letters');
                    
                    if (goodbyePolygon) {
                        goodbyePolygon.style.animation = 'none';
                        goodbyePolygon.style.strokeDasharray = '65';
                        goodbyePolygon.style.strokeDashoffset = '0';
                        goodbyePolygon.style.transition = 'stroke-dashoffset 0.1s linear, opacity 0.3s ease';
                        goodbyePolygon.style.opacity = '1';
                    }
                    if (goodbyeBar) {
                        goodbyeBar.style.width = '0%';
                    }
                    if (goodbyeLetters) {
                        goodbyeLetters.classList.remove('falling');
                        void goodbyeLetters.offsetWidth;
                        requestAnimationFrame(() => {
                            goodbyeLetters.classList.add('falling');
                        });
                    }

                    let pct = 0;
                    const totalTicks = 25; // 25 * 80ms = 2000ms = 2s
                    const goodbyeInterval = setInterval(() => {
                        pct += (100 / totalTicks);
                        const currentPct = Math.min(pct, 100);
                        if (goodbyeBar) {
                            goodbyeBar.style.width = currentPct + '%';
                        }
                        if (goodbyePolygon) {
                            const offset = Math.min(65, 65 * (currentPct / 100));
                            goodbyePolygon.style.strokeDashoffset = offset.toFixed(1);
                        }
                        if (pct >= 100) {
                            clearInterval(goodbyeInterval);
                            if (goodbyePolygon) {
                                goodbyePolygon.style.strokeDashoffset = '65';
                                goodbyePolygon.style.opacity = '0';
                            }
                            if (window.ATM.api) window.ATM.api.post('shutdown').catch(() => {});
                            setTimeout(() => window.close(), 300);
                        }
                    }, 80);
                } else {
                    if (window.ATM.api) window.ATM.api.post('shutdown').catch(() => {});
                    setTimeout(() => window.close(), 500);
                }
            }
        });
    }

    // --- Heartbeat System ---
    const clientId = 'c_' + Math.random().toString(36).substr(2, 9);
    function sendHeartbeat() {
        if (window.ATM && window.ATM.api && window.ATM.api.get) {
            window.ATM.api.get(`ping?client_id=${clientId}`).catch(() => {
                console.warn('[ATM Heartbeat] Connection lost or Backend sleeping.');
            });
        }
    }
    sendHeartbeat();
    setInterval(sendHeartbeat, 5000);

    window.addEventListener('pagehide', () => {
        if (navigator.sendBeacon) {
            navigator.sendBeacon(`/api/ping/disconnect?client_id=${clientId}`);
        }
    });

    // --- Navigation Logic ---
    const navLinks = document.querySelectorAll('.nav-links li');
    const viewSections = document.querySelectorAll('.view-section');
    const sidebar = document.getElementById('sidebar');
    const sidebarPinBtn = document.getElementById('sidebar-pin-btn');
    const sidebarBrand = document.getElementById('sidebar-brand');
    
    // Sidebar toggle (Pinned state)
    if (sidebarPinBtn && sidebar) {
        // Load pinned state from settings
        const settings = window.ATM.store.get('atm_settings', {});
        let isPinned = settings.sidebar_pinned === true;
        
        const updatePinState = (pinned) => {
            isPinned = pinned;
            sidebar.classList.toggle('expanded', isPinned);
            sidebarPinBtn.classList.toggle('active', isPinned);
            
            const i18n = window.ATM.i18n;
            const title = isPinned 
                ? (i18n ? i18n.t('sidebar.unpin_tooltip') : 'Unpin sidebar')
                : (i18n ? i18n.t('sidebar.pin_tooltip') : 'Pin sidebar');
            sidebarPinBtn.setAttribute('title', title);
        };
        
        updatePinState(isPinned);
        
        const togglePin = (e) => {
            if (e) e.stopPropagation();
            const nextState = !isPinned;
            updatePinState(nextState);
            
            // Save state
            const currentSettings = window.ATM.store.get('atm_settings', {});
            currentSettings.sidebar_pinned = nextState;
            localStorage.setItem('atm_settings', JSON.stringify(currentSettings));
        };
        
        sidebarPinBtn.addEventListener('click', togglePin);
        
        // Clicking logo when collapsed can also expand/pin
        if (sidebarBrand) {
            sidebarBrand.addEventListener('click', () => {
                if (!sidebar.classList.contains('expanded')) {
                    togglePin();
                }
            });
        }
        
        if (window.ATM.events) {
            window.ATM.events.subscribe('lang:changed', () => {
                updatePinState(isPinned);
            });
        }
        
        const sidebarOverlay = document.getElementById('sidebar-overlay');
        if (sidebarOverlay) {
            sidebarOverlay.addEventListener('click', () => {
                sidebar.classList.remove('expanded');
            });
        }
    }

    navLinks.forEach(link => {
        link.addEventListener('click', async () => {
            const targetId = link.getAttribute('data-target');
            if (!targetId) return;
            
            if (window.ATM.Editor && typeof window.ATM.Editor.confirmDiscard === 'function') {
                const canProceed = await window.ATM.Editor.confirmDiscard();
                if (!canProceed) return;
            }
            if (window.ATM.Glossary && typeof window.ATM.Glossary.confirmDiscard === 'function') {
                const canProceed = await window.ATM.Glossary.confirmDiscard();
                if (!canProceed) return;
            }

            if (targetId === 'library-view') window.ATM.navigation.showLibrary();
            else if (targetId === 'settings-view') window.ATM.navigation.showSettings();
            else if (targetId === 'marketplace-view') window.ATM.navigation.showMarketplace();
            else if (targetId === 'data-view') {
                window.ATM.navigation.showData();
                if (window.ATM.Data) window.ATM.Data.refresh(true);
            }
            
            // Close sidebar on mobile after clicking a link
            if (window.innerWidth <= 768 && sidebar) {
                sidebar.classList.remove('expanded');
            }
        });
    });

    // Hydrate Workspace State (Task 2.5)
    setTimeout(() => {
        const savedGameId = sessionStorage.getItem('atm_current_workspace');
        if (savedGameId && window.ATM.Workspace) {
            window.ATM.Workspace.open(savedGameId);
        }
    }, 200);
}

if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initWorkspace);
} else {
    initWorkspace();
}




