(function() {
    function getLangPrefix(container) {
        // Legge la lingua da data-lang o <html lang>
        const raw = (container?.dataset.lang || document.documentElement.lang || 'it').toLowerCase().trim();
        // Normalizza (es. 'en-US' -> 'en')
        const code = raw.split(/[-_]/)[0];
        // Nessun prefisso per italiano, altrimenti usa /<codice>
        return code === 'it' ? '' : `/${code}`;
    }

    function getLangCode(container) {
        // Legge la lingua da data-lang o <html lang>
        const raw = (container?.dataset.lang || document.documentElement.lang || 'it').toLowerCase().trim();
        return raw;
    }

    function escapeHtml(value) {
        return String(value ?? '').replace(/[&<>"']/g, c => ({
            '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
        })[c]);
    }

    // Only http(s) URLs, with the characters that could leave CSS url('...') percent-encoded
    function cssUrl(value) {
        const url = String(value || '');
        if (!/^https?:\/\//i.test(url)) return '';
        return url.replace(/['"()\\\s]/g, c => '%' + c.charCodeAt(0).toString(16).padStart(2, '0'));
    }

    function cleanBase(url) {
        return (url || '').replace(/\/+$/, '');
    }

    function joinUrl() {
        const parts = Array.from(arguments)
            .filter(Boolean)
            .map((p, i) => i === 0 ? p.replace(/\/+$/,'') : p.replace(/^\/+|\/+$/g,''));
        if (!parts.length) return '';
        const [first, ...rest] = parts;
        return [first, ...rest].join('/').replace(/^(https?:)\/+/, '$1//');
    }

    async function fetchTables(locationSlug) {
        const container = document.getElementById('board-gamers-tables');
        const apiBase = cleanBase(container?.dataset.apiBase || 'https://board-gamers.com');
        const apiUrl  = joinUrl(apiBase, 'api', 'tables', 'by-location', locationSlug) + '/';

        try {
            const response = await fetch(apiUrl);
            if (!response.ok) throw new Error(`HTTP error! Status: ${response.status}`);
            const tables = await response.json();
            renderTables(tables);
        } catch (error) {
            console.error("Error fetching tables:", error);
        }
    }

    function renderTables(tables) {
        const container = document.getElementById('board-gamers-tables');
        if (!container) return;

        const apiBase  = cleanBase(container?.dataset.apiBase || 'https://board-gamers.com');
        const langPref = getLangPrefix(container); // '' per IT, '/xx' per altre lingue
        const langCode = getLangCode(container);
        const siteRoot = joinUrl(apiBase, langPref); // es. https://board-gamers.com/en

        container.innerHTML = "";

        if (!Array.isArray(tables) || tables.length === 0) {
            container.innerHTML = "<p class='bg-no-tables'>No tables available.</p>";
            return;
        }

        tables.forEach(table => {
            const tableCard = document.createElement("a");
            tableCard.classList.add("bg-card");
            tableCard.href = joinUrl(siteRoot, 'tables', encodeURIComponent(table.slug || '')) + '/';
            tableCard.target = "_blank";
            tableCard.rel = "noopener noreferrer";

            const rawTitle = table.title || '';
            const shortTitle = rawTitle.length > 65 ? rawTitle.slice(0, 65).trim() + "…" : rawTitle;
            const description = table.description || '';
            const shortDescription = description.length > 75 ? description.slice(0, 75).trim() + "…" : description;
            const coverGameName = table.game?.name && table.game.name !== rawTitle ? table.game.name : '';

            const date = new Date(`${table.date}T${table.time}`);
            const day = date.toLocaleDateString(`${langCode}`, { day: '2-digit', month: 'short' });
            const time = date.toLocaleTimeString(`${langCode}`, { hour: '2-digit', minute: '2-digit' });

            tableCard.innerHTML = `
            <div style="position: relative;
                        background-image: linear-gradient(to top,
                            rgba(0,0,0,0.8) 0%,
                            rgba(0,0,0,0.3) 40%,
                            rgba(0,0,0,0) 100%),
                            url('${escapeHtml(cssUrl(table.cover_url))}');
                        background-position: center;
                        background-size: cover;
                        height: 150px;">
                <span class="bg-card-status bg-card-status-${escapeHtml(table.status)}"
                      style="position: absolute; top: 8px; right: 12px; color: white; font-size: 0.75rem; font-family: sans-serif; padding: 4px 8px; border-radius: 8px;">
                    ${escapeHtml(table.status)}
                </span>
                <div style="position: absolute; bottom: 8px; left: 12px; color: white; font-weight: bold; text-shadow: 1px 1px 2px rgba(0,0,0,0.6); font-size: 20px;">
                    ${escapeHtml(coverGameName)}
                </div>
            </div>

            <div class="bg-card-body">
                <p class="bg-title">${escapeHtml(shortTitle)}</p>
                <p class="bg-description">${escapeHtml(shortDescription)}</p>
            </div>

            <div class="bg-card-footer">
                <small>${escapeHtml(table.location_name)}</small>
            </div>

            <div class="bg-card-footer" style="display: flex; justify-content: space-between; align-items: center;">
                <div>📅 ${escapeHtml(day)}</div>
                <div>⏰ ${escapeHtml(time)}</div>
                <div>👾 ${escapeHtml(table.current_players)}/${table.unlimited_seats ? '∞' : escapeHtml(table.max_players)}</div>
            </div>
            `;

            container.appendChild(tableCard);
        });
    }

    document.addEventListener("DOMContentLoaded", function() {
        const container = document.getElementById("board-gamers-tables");
        if (container && container.dataset.location) {
            fetchTables(container.dataset.location);
        }
    });
})();
