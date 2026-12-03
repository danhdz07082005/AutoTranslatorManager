/**
 * Isolated PRO License Modal & Quota Badge Controller.
 * Easy to remove later alongside atm/services/license_service.py.
 */
window.ATM = window.ATM || {};

window.ATM.LicenseModal = (function () {
    let latestStatus = { is_pro: false, used_games: 0, free_limit: 3, license_key_masked: '' };
    let isActivating = false;

    function t(key, params) {
        return (window.ATM.i18n && typeof window.ATM.i18n.t === 'function')
            ? window.ATM.i18n.t(key, params || {})
            : key;
    }

    function renderBadge() {
        const badgeBtn = document.getElementById('license-status-btn');
        const badgeText = document.getElementById('license-status-text');
        if (!badgeBtn || !badgeText) return;

        if (latestStatus.is_pro) {
            badgeText.textContent = t('license.badge_pro');
            badgeBtn.style.borderColor = 'rgba(16, 185, 129, 0.45)';
            badgeBtn.style.color = '#10b981';
            badgeBtn.style.background = 'rgba(16, 185, 129, 0.1)';
        } else {
            badgeText.textContent = t('license.badge_free', {
                used: latestStatus.used_games || 0,
                limit: latestStatus.free_limit || 3
            });
            badgeBtn.style.borderColor = '';
            badgeBtn.style.color = '';
            badgeBtn.style.background = '';
        }
    }

    function renderModalContent() {
        const descEl = document.getElementById('license-modal-desc');
        const formWrap = document.getElementById('license-form-wrap');
        const activeWrap = document.getElementById('license-pro-active-wrap');
        const activeText = document.getElementById('license-pro-active-text');
        const errEl = document.getElementById('license-error-msg');
        const activateBtn = document.getElementById('license-activate-btn');

        if (errEl) {
            errEl.style.display = 'none';
            errEl.textContent = '';
        }

        if (latestStatus.is_pro) {
            if (formWrap) formWrap.style.display = 'none';
            if (activateBtn) activateBtn.style.display = 'none';
            if (activeWrap) activeWrap.style.display = 'block';
            if (activeText) {
                activeText.textContent = t('license.pro_active_msg', {
                    key: latestStatus.license_key_masked || 'PRO'
                });
            }
        } else {
            if (formWrap) formWrap.style.display = 'block';
            if (activateBtn) activateBtn.style.display = 'inline-flex';
            if (activeWrap) activeWrap.style.display = 'none';
            if (descEl) {
                descEl.textContent = t('license.freemium_desc', {
                    used: latestStatus.used_games || 0,
                    limit: latestStatus.free_limit || 3
                });
            }
        }
    }

    async function refreshStatus() {
        try {
            const res = await window.ATM.api.get('license/status');
            if (res && typeof res.is_pro === 'boolean') {
                latestStatus = res;
                renderBadge();
            }
        } catch (err) {
            console.warn('[LicenseModal] Could not load license status:', err);
        }
    }

    async function handleActivate() {
        if (isActivating) return;
        const input = document.getElementById('license-key-input');
        const errEl = document.getElementById('license-error-msg');
        const btn = document.getElementById('license-activate-btn');
        const btnSpan = document.getElementById('license-activate-btn-text');

        const rawKey = input ? input.value.trim() : '';
        if (!rawKey) {
            if (errEl) {
                errEl.textContent = t('license.invalid_key');
                errEl.style.display = 'block';
            }
            return;
        }

        isActivating = true;
        if (btn) btn.disabled = true;
        if (btnSpan) btnSpan.textContent = t('license.activating');
        if (errEl) errEl.style.display = 'none';

        try {
            const res = await window.ATM.api.post('license/activate', { key: rawKey });
            if (res && res.status === 'success' && res.is_pro) {
                latestStatus = res;
                renderBadge();
                renderModalContent();
                if (input) input.value = '';
                if (window.ATM.Modals) window.ATM.Modals.close('license-modal');
                if (window.ATM.Toast) window.ATM.Toast.show(t('license.activate_success'), 'success');
            } else {
                const msg = (res && res.code ? t(res.code) : null) || (res && res.error) || t('license.activation_failed');
                if (errEl) {
                    errEl.textContent = msg;
                    errEl.style.display = 'block';
                }
            }
        } catch (err) {
            const msg = (err && err.code ? t(err.code) : null) || (err && err.error) || t('license.network_error');
            if (errEl) {
                errEl.textContent = msg;
                errEl.style.display = 'block';
            }
        } finally {
            isActivating = false;
            if (btn) btn.disabled = false;
            if (btnSpan) btnSpan.textContent = t('license.btn_activate');
        }
    }

    function open(paywallPayload) {
        if (paywallPayload && typeof paywallPayload.used_games === 'number') {
            latestStatus.used_games = paywallPayload.used_games;
            latestStatus.free_limit = paywallPayload.free_limit || 3;
            renderBadge();
        }
        renderModalContent();
        if (window.ATM.Modals) {
            window.ATM.Modals.open('license-modal');
        }
        const input = document.getElementById('license-key-input');
        if (input && !latestStatus.is_pro) {
            setTimeout(() => input.focus(), 50);
        }
    }

    function init() {
        const badgeBtn = document.getElementById('license-status-btn');
        if (badgeBtn) {
            badgeBtn.addEventListener('click', () => {
                refreshStatus().finally(() => open());
            });
        }

        const activateBtn = document.getElementById('license-activate-btn');
        if (activateBtn) {
            activateBtn.addEventListener('click', handleActivate);
        }

        const closeBtn = document.getElementById('license-close-btn');
        if (closeBtn) {
            closeBtn.addEventListener('click', () => {
                if (window.ATM.Modals) window.ATM.Modals.close('license-modal');
            });
        }

        const keyInput = document.getElementById('license-key-input');
        if (keyInput) {
            keyInput.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    handleActivate();
                }
            });
        }

        if (window.ATM.events && typeof window.ATM.events.subscribe === 'function') {
            window.ATM.events.subscribe('lang:changed', () => {
                renderBadge();
                renderModalContent();
            });
            window.ATM.events.subscribe('translation_progress', (ev) => {
                if (ev && ev.percent === 100) refreshStatus();
            });
        }

        refreshStatus();
    }

    return { init, open, refreshStatus };
})();
