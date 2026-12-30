// ===== TOAST УВЕДОМЛЕНИЯ =====
function showToast(text, type = 'success') {
    let container = document.querySelector('.toast-container');
    if (!container) {
        container = document.createElement('div');
        container.className = 'toast-container';
        document.body.appendChild(container);
    }

    const icons = {
        success: '✅',
        error: '❌',
        warning: '⚠️',
        info: 'ℹ️'
    };

    const toast = document.createElement('div');
    toast.className = `toast ${type}`;
    toast.innerHTML = `
        <span class="toast-icon">${icons[type] || icons.info}</span>
        <span class="toast-text">${text}</span>
    `;

    container.appendChild(toast);

    setTimeout(() => {
        toast.classList.add('hiding');
        setTimeout(() => toast.remove(), 300);
    }, 3000);
}

// ===== ОСНОВНАЯ ЛОГИКА =====
document.addEventListener('DOMContentLoaded', () => {
    const path = window.location.pathname;

    // Авто-обновление
    if (path === '/logs' || path === '/incoming') {
        setTimeout(() => window.location.reload(), 10000);
    }

    // Показ уведомлений из URL
    const urlParams = new URLSearchParams(window.location.search);

    const success = urlParams.get('success');
    if (success) {
        showToast(decodeURIComponent(success), 'success');
        urlParams.delete('success');
        const newUrl = window.location.pathname + (urlParams.toString() ? '?' + urlParams.toString() : '');
        window.history.replaceState({}, '', newUrl);
    }

    const error = urlParams.get('error');
    if (error) {
        showToast(decodeURIComponent(error), 'error');
        urlParams.delete('error');
        const newUrl = window.location.pathname + (urlParams.toString() ? '?' + urlParams.toString() : '');
        window.history.replaceState({}, '', newUrl);
    }

    const warning = urlParams.get('warning');
    if (warning) {
        showToast(decodeURIComponent(warning), 'warning');
        urlParams.delete('warning');
        const newUrl = window.location.pathname + (urlParams.toString() ? '?' + urlParams.toString() : '');
        window.history.replaceState({}, '', newUrl);
    }

    // Блокировка кнопки при отправке
    document.querySelectorAll('form[method="post"]').forEach(form => {
        form.addEventListener('submit', () => {
            const btn = form.querySelector('button[type="submit"]');
            if (btn) {
                btn.disabled = true;
                btn.dataset.original = btn.textContent;
                btn.textContent = '⏳ Сохраняю...';
            }
        });
    });
});