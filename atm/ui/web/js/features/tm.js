window.ATM = window.ATM || {};

window.ATM.TM = (function() {
    let searchDebounceTimer = null;
    let searchAbortController = null;

    const performSearch = async (query) => {
        const suggContainer = document.getElementById('tm-suggestions');
        if (!suggContainer) return;
        
        if (searchAbortController) {
            searchAbortController.abort();
            searchAbortController = null;
        }

        if (!query || query.trim().length < 2) {
            suggContainer.replaceChildren();
            return;
        }

        const controller = new AbortController();
        searchAbortController = controller;

        try {
            const res = await window.ATM.api.get(`cache/search?q=${encodeURIComponent(query)}&limit=20&page=1`, { signal: controller.signal });
            if (controller.signal.aborted) return;
            suggContainer.replaceChildren();
            
            if (res.status === 'success' && res.data && res.data.items && res.data.items.length > 0) {
                res.data.items.forEach(item => {
                    const box = document.createElement('div');
                    box.style.background = 'var(--bg-hover)';
                    box.style.padding = '10px';
                    box.style.borderRadius = '8px';
                    box.style.borderLeft = '3px solid var(--accent)';
                    
                    const origP = document.createElement('p');
                    origP.textContent = item.original;
                    origP.style.margin = '0 0 4px 0';
                    origP.style.color = 'var(--text-secondary)';
                    origP.style.fontSize = '12px';
                    
                    const transP = document.createElement('p');
                    transP.textContent = item.translated;
                    transP.style.margin = '0';
                    transP.style.color = 'var(--text-primary)';
                    
                    box.appendChild(origP);
                    box.appendChild(transP);
                    suggContainer.appendChild(box);
                });
            } else {
                const noRes = document.createElement('p');
                noRes.textContent = window.ATM.i18n ? window.ATM.i18n.t('tm.no_results') || 'No results found.' : 'No results found.';
                noRes.style.color = 'var(--text-muted)';
                suggContainer.appendChild(noRes);
            }
        } catch (e) {
            if (e.name === 'AbortError') return;
            console.error("TM search error", e);
        } finally {
            if (searchAbortController === controller) {
                searchAbortController = null;
            }
        }
    };

    return {
        init: () => {
            document.body.addEventListener('click', (e) => {
                if (e.target.closest('#tm-find-btn')) {
                    const searchInput = document.getElementById('tm-source-text');
                    if (searchInput) performSearch(searchInput.value);
                }
            });

            document.body.addEventListener('input', (e) => {
                if (e.target && e.target.id === 'tm-source-text') {
                    const query = e.target.value;
                    if (searchDebounceTimer) clearTimeout(searchDebounceTimer);
                    searchDebounceTimer = setTimeout(() => {
                        performSearch(query);
                    }, 400);
                }
            });
        },
        open: (gameId) => {
            const suggContainer = document.getElementById('tm-suggestions');
            if (suggContainer) suggContainer.replaceChildren();
            const searchInput = document.getElementById('tm-source-text');
            if (searchInput) searchInput.value = '';
        },
        close: () => {
            if (searchDebounceTimer) {
                clearTimeout(searchDebounceTimer);
                searchDebounceTimer = null;
            }
            if (searchAbortController) {
                searchAbortController.abort();
                searchAbortController = null;
            }
        },
        mount: (gameId) => {
            window.ATM.TM.open(gameId);
        }
    };
})();

