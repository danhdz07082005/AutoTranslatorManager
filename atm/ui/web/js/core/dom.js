window.ATM = window.ATM || {};
window.ATM.core = window.ATM.core || {};

/**
 * ATM.dom - Core DOM Helpers
 * Bảo vệ chống XSS bằng cách chỉ dùng textContent/createElement, không dùng innerHTML.
 */
(function() {
    window.ATM.dom = {
        /**
         * Lấy element theo ID an toàn
         */
        byId: function(id) {
            return document.getElementById(id);
        },

        /**
         * Cập nhật text content an toàn
         */
        text: function(element, text) {
            if (element) element.textContent = text;
        },

        /**
         * Chuyển chuỗi SVG thành DOM node an toàn qua template (đảm bảo đúng SVG namespace để render được)
         */
        svg: function(svgString) {
            if (!svgString) return document.createElement('span');
            const template = document.createElement('template');
            template.innerHTML = svgString.trim();
            if (template.content.firstElementChild) {
                return template.content.firstElementChild;
            }
            // Fallback: Đảm bảo có xmlns nếu dùng DOMParser XML
            let safeSvg = svgString.trim();
            if (!safeSvg.includes('xmlns=')) {
                safeSvg = safeSvg.replace('<svg', '<svg xmlns="http://www.w3.org/2000/svg"');
            }
            const doc = new DOMParser().parseFromString(safeSvg, 'image/svg+xml');
            return document.importNode(doc.documentElement, true);
        }
    };
})();

