// Sử dụng biến toàn cục an toàn để tránh xung đột SyntaxError khi project vệ tinh cũng khai báo socket
if (typeof window.socket === 'undefined') {
    window.socket = typeof io !== 'undefined' ? io() : null;
}
const socket = window.socket;

// Store for chart and data
let violationChart = null;
let healthInterval = null;
let statsInterval = null;
let statsRequestVersion = 0;
let statsRealtimeTimer = null;
const statsLastEventByCamera = new Map();
const productLoadVersions = new WeakMap();
let pieChart = null;
let lineChart = null;
let hourlyChart = null;

document.addEventListener('DOMContentLoaded', () => {
    if (typeof initSpaNavigation === 'function') initSpaNavigation();
    updateSidebarActiveState(window.location.pathname);
    initDashboard(); // Khởi tạo trang đầu tiên
});

/**
 * Hàm khởi tạo chính cho mọi trang
 * Được gọi mỗi khi load trang lần đầu hoặc chuyển tab qua SPA
 */
async function initDashboard() {
    console.log("Detecting page context...");

    // Dọn dẹp các interval cũ để tránh rác bộ nhớ
    if (healthInterval) {
        clearInterval(healthInterval);
        healthInterval = null;
    }
    if (statsInterval) {
        clearInterval(statsInterval);
        statsInterval = null;
    }

    // Reset chart instances khi chuyển trang hoặc re-init
    if (pieChart) { try { pieChart.destroy(); } catch (e) { } pieChart = null; }
    if (lineChart) { try { lineChart.destroy(); } catch (e) { } lineChart = null; }
    if (hourlyChart) { try { hourlyChart.destroy(); } catch (e) { } hourlyChart = null; }

    const grid = document.getElementById('camera-grid');
    const stationContainer = document.getElementById('station-container');
    const historyList = document.getElementById('history-list');
    const statsContainer = document.getElementById('violationPieChart');

    // Dọn dẹp Live Grid nếu đang mở khi chuyển trang SPA
    if (typeof isLiveGridActive !== 'undefined' && isLiveGridActive && !document.getElementById('live-grid-view')) {
        closeLiveGrid(true);
    }

    // 1. Nếu là trang Dashboard (Overview)
    if (grid) {
        try {
            const response = await fetch('/api/cameras');
            const cameras = await response.json();
            window._cachedCameras = cameras;
            renderOverviewGrid(cameras);
            if (typeof renderLiveGridCells === 'function' && document.getElementById('live-grid-container')) {
                renderLiveGridCells(cameras);
                initLiveGridPagination();
            }
        } catch (err) { console.error("Failed to load cameras:", err); }
    }

    // 2. Nếu là trang Chi tiết trạm
    else if (stationContainer) {
        try {
            const response = await fetch('/api/cameras');
            const cameras = await response.json();
            const cameraId = stationContainer.getAttribute('data-camera-id');
            const camera = cameras.find(c => c.id === cameraId);
            if (camera) renderStationDetail(camera);
            loadRecentEvents(cameraId); // Nạp 10 event gần nhất của trạm này
        } catch (err) { console.error("Failed to load station:", err); }
    }

    // 3. Nếu là trang Lịch sử
    if (historyList || document.getElementById('tab-btn-violations')) {
        const urlParams = new URLSearchParams(window.location.search);
        const cameraId = urlParams.get('camera_id') || "";
        initHistoryPage(cameraId);
    }

    // 4. Nếu là trang Thống kê
    if (statsContainer) {
        const urlParams = new URLSearchParams(window.location.search);
        const cameraId = urlParams.get('camera_id') || "";
        initStatsPage(cameraId);
    }

    // 4b. Nếu là trang Cài đặt lịch chạy máy
    if (document.getElementById('settings-container')) {
        initSettingsPage();
    }

    // 5. Cập nhật System Health (CPU/RAM/Disk) - Luôn chạy nếu có các thẻ hiển thị
    if (document.getElementById('cpu-val')) {
        updateSystemHealth();
        healthInterval = setInterval(updateSystemHealth, 15000);
    }
}

/* --- LOGIC TRANG LỊCH SỬ --- */
/* --- LOGIC TRANG LỊCH SỬ --- */
async function loadProducts(stationId = '', selectElementId = 'filter-product') {
    console.log("[DEBUG_UI] loadProducts called with stationId:", stationId, "select:", selectElementId);
    const select = document.getElementById(selectElementId);
    if (!select) return;
    const loadVersion = (productLoadVersions.get(select) || 0) + 1;
    productLoadVersions.set(select, loadVersion);
    select.innerHTML = '<option value="">Tất cả mã</option>';

    const target = stationId || 'all';
    const url = `/api/station/${target}/products`;
    console.log("[DEBUG_UI] Fetching products from URL:", url);
    try {
        const response = await fetch(url);
        console.log("[DEBUG_UI] Response status:", response.status);
        const products = await response.json();
        if (productLoadVersions.get(select) !== loadVersion) return;
        console.log("[DEBUG_UI] Products received:", products);
        products.forEach(prod => {
            const opt = document.createElement('option');
            const cleanName = prod.name.replace(' (Auto)', '');
            opt.value = prod.id || cleanName;
            opt.textContent = cleanName;
            select.appendChild(opt);
        });
    } catch (err) {
        console.error("[DEBUG_UI] Error loading products:", err);
    }
}

let currentHistoryTab = 'violations';
let currentHistoryPage = 1;
let currentDowntimePage = 1;
const historyItemsPerPage = 50;
const downtimeItemsPerPage = 50;

/**
 * Chuyển đổi tab giữa Lịch sử vi phạm và Lịch sử dừng máy
 */
function switchHistoryTab(tabName) {
    currentHistoryTab = tabName;
    const btnViolations = document.getElementById('tab-btn-violations');
    const btnDowntime = document.getElementById('tab-btn-downtime');
    const paneViolations = document.getElementById('tab-content-violations');
    const paneDowntime = document.getElementById('tab-content-downtime');

    if (btnViolations && btnDowntime && paneViolations && paneDowntime) {
        if (tabName === 'downtime') {
            btnViolations.classList.remove('active');
            btnViolations.style.background = 'transparent';
            btnViolations.style.color = '#64748b';

            btnDowntime.classList.add('active');
            btnDowntime.style.background = '#ffffff';
            btnDowntime.style.color = '#ea580c';

            paneViolations.style.display = 'none';
            paneDowntime.style.display = 'block';

            // Tải dữ liệu dừng máy nếu chưa tải
            applyDowntimeFilters();
        } else {
            btnDowntime.classList.remove('active');
            btnDowntime.style.background = 'transparent';
            btnDowntime.style.color = '#64748b';

            btnViolations.classList.add('active');
            btnViolations.style.background = '#ffffff';
            btnViolations.style.color = 'var(--primary)';

            paneDowntime.style.display = 'none';
            paneViolations.style.display = 'block';

            // Tải dữ liệu vi phạm
            applyFilters();
        }
    }

    // Cập nhật URL parameter mà không load lại trang
    try {
        const url = new URL(window.location);
        url.searchParams.set('tab', tabName);
        window.history.replaceState({}, '', url);
    } catch (e) { }
}

async function initHistoryPage(selectedId = "") {
    // 1. Khởi tạo bộ lọc cho Lịch sử vi phạm
    const stationSelect = document.getElementById('filter-station');
    const productSelect = document.getElementById('filter-product');
    const hourSelect = document.getElementById('filter-hour');
    const dateInput = document.getElementById('filter-date');

    if (stationSelect && stationSelect.options.length <= 1) {
        const response = await fetch('/api/cameras');
        const cameras = await response.json();
        cameras.forEach(cam => {
            const opt = document.createElement('option');
            const camId = cam.id || cam.station_id;
            opt.value = camId;
            opt.textContent = cam.name;
            if (camId === selectedId) opt.selected = true;
            stationSelect.appendChild(opt);
        });
    }

    await loadProducts(selectedId, 'filter-product');

    if (stationSelect) {
        stationSelect.onchange = async () => {
            await loadProducts(stationSelect.value, 'filter-product');
            loadHistory(stationSelect.value, productSelect ? productSelect.value : "", dateInput ? dateInput.value : "", hourSelect ? hourSelect.value : "", 1);
        };
    }

    if (productSelect) {
        productSelect.onchange = () => {
            loadHistory(stationSelect ? stationSelect.value : "", productSelect.value, dateInput ? dateInput.value : "", hourSelect ? hourSelect.value : "", 1);
        };
    }

    if (hourSelect) {
        hourSelect.onchange = () => {
            loadHistory(stationSelect ? stationSelect.value : "", productSelect ? productSelect.value : "", dateInput ? dateInput.value : "", hourSelect.value, 1);
        };
    }

    // 2. Khởi tạo bộ lọc cho Lịch sử dừng máy
    await initDowntimeHistory(selectedId);

    // 3. Kiểm tra tab mặc định từ URL query param
    const urlParams = new URLSearchParams(window.location.search);
    const initialTab = urlParams.get('tab') || 'violations';
    switchHistoryTab(initialTab);
}

async function initDowntimeHistory(selectedId = "") {
    const dtStationSelect = document.getElementById('filter-downtime-station');
    const dtProductSelect = document.getElementById('filter-downtime-product');
    const dtHourSelect = document.getElementById('filter-downtime-hour');
    const dtDateInput = document.getElementById('filter-downtime-date');

    if (dtStationSelect && dtStationSelect.options.length <= 1) {
        const response = await fetch('/api/cameras');
        const cameras = await response.json();
        cameras.forEach(cam => {
            const opt = document.createElement('option');
            const camId = cam.id || cam.station_id;
            opt.value = camId;
            opt.textContent = cam.name;
            if (camId === selectedId) opt.selected = true;
            dtStationSelect.appendChild(opt);
        });
    }

    await loadProducts(selectedId, 'filter-downtime-product');

    if (dtStationSelect) {
        dtStationSelect.onchange = async () => {
            await loadProducts(dtStationSelect.value, 'filter-downtime-product');
            applyDowntimeFilters();
        };
    }

    if (dtProductSelect) {
        dtProductSelect.onchange = () => {
            applyDowntimeFilters();
        };
    }

    if (dtHourSelect) {
        dtHourSelect.onchange = () => {
            applyDowntimeFilters();
        };
    }

    if (dtDateInput) {
        dtDateInput.onchange = () => {
            applyDowntimeFilters();
        };
    }
}

function applyFilters() {
    const stationSelect = document.getElementById('filter-station');
    const productSelect = document.getElementById('filter-product');
    const hourSelect = document.getElementById('filter-hour');
    const dateInput = document.getElementById('filter-date');
    if (stationSelect && productSelect && dateInput) {
        loadHistory(stationSelect.value, productSelect.value, dateInput.value, hourSelect ? hourSelect.value : "", 1);
    }
}

function applyDowntimeFilters() {
    const stationSelect = document.getElementById('filter-downtime-station');
    const productSelect = document.getElementById('filter-downtime-product');
    const hourSelect = document.getElementById('filter-downtime-hour');
    const dateInput = document.getElementById('filter-downtime-date');

    const stationVal = stationSelect ? stationSelect.value : "";
    const productVal = productSelect ? productSelect.value : "";
    const dateVal = dateInput ? dateInput.value : "";
    const hourVal = hourSelect ? hourSelect.value : "";

    loadDowntimeHistory(stationVal, productVal, dateVal, hourVal, 1);
}

async function loadHistory(stationId = '', productId = '', date = '', hour = '', page = 1) {
    currentHistoryPage = page;
    const list = document.getElementById('history-list');
    const paginationContainer = document.getElementById('pagination');
    if (!list) return;
    list.innerHTML = '<tr><td colspan="8" style="text-align: center; padding: 40px; color: #888;">Đang tải dữ liệu vi phạm...</td></tr>';

    let url = `/api/events?event_type=violation&page=${page}&limit=${historyItemsPerPage}&days=15`;
    if (stationId) url += `&camera_id=${stationId}`;
    if (productId) url += `&product_id=${productId}`;
    if (date) url += `&date=${date}`;
    if (hour !== "" && hour !== null && hour !== undefined) url += `&hour=${hour}`;

    try {
        const response = await fetch(url);
        const data = await response.json();
        const events = Array.isArray(data) ? data : (data.events || []);
        const total = data.total !== undefined ? data.total : events.length;
        const totalPages = data.total_pages !== undefined ? data.total_pages : 1;

        list.innerHTML = '';

        if (events.length === 0) {
            list.innerHTML = '<tr><td colspan="8" style="text-align: center; padding: 40px; color: #888;">Không tìm thấy bản ghi vi phạm nào (15 ngày qua)</td></tr>';
            if (paginationContainer) paginationContainer.innerHTML = '';
            return;
        }

        events.forEach(ev => {
            let vTypeVN = "";
            const isMachineStop = (ev.violation_type === 'machine_stop' || ev.sop_status === 'machine_stop');
            if (ev.violation_type === 'success' || ev.sop_status === 'completed') {
                vTypeVN = 'Hoàn thành';
            } else if (isMachineStop) {
                vTypeVN = 'Dừng máy';
            } else if (ev.violation_type === 'timeout' || ev.violation_type === 'idle_timeout') {
                vTypeVN = 'Quá giờ';
            } else {
                vTypeVN = 'Sai thao tác';
            }

            let dateStr = ev.timestamp || '';
            let timeStr = '-';
            if (dateStr.includes(' ')) {
                const parts = dateStr.split(' ');
                dateStr = parts[0];
                timeStr = parts.slice(1).join(' ');
            } else if (dateStr.includes('T')) {
                const parts = dateStr.split('T');
                dateStr = parts[0];
                timeStr = parts[1] ? parts[1].split('.')[0] : '';
            }

            let durationStr = '-';
            if (ev.duration !== null && ev.duration !== undefined && ev.duration !== '') {
                const durNum = parseFloat(ev.duration);
                durationStr = isNaN(durNum) ? ev.duration + 's' : (Number.isInteger(durNum) ? durNum + 's' : durNum.toFixed(1) + 's');
            } else if (ev.clip_duration !== null && ev.clip_duration !== undefined && ev.clip_duration !== '') {
                durationStr = ev.clip_duration + 's';
            }

            const isViolation = ev.sop_status === 'violation';
            let typeColorClass = isViolation ? 'text-danger' : 'text-secondary';

            const prodName = ev.definition_name ? ev.definition_name.replace(' (Auto)', '') : '-';

            const row = document.createElement('tr');
            row.className = 'event-row';
            if (!isViolation) row.style.opacity = '0.8';
            row.innerHTML = `
                <td>${dateStr}</td>
                <td><span class="font-mono font-semibold text-slate-700">${timeStr}</span></td>
                <td><span class="badge-station">${ev.station_id || 'Trạm ' + ev.camera_id}</span></td>
                <td><span class="font-semibold text-slate-600">${prodName}</span></td>
                <td><span class="event-type ${typeColorClass}">${vTypeVN}</span></td>
                <td>${ev.expected_step || '-'}</td>
                <td><span class="font-mono text-slate-700 font-semibold">${durationStr}</span></td>
                <td>
                    ${isViolation && ev.clip_path ? `<button class="btn-action" onclick="openVideo('${ev.id}', '${ev.station_id || ev.camera_id}', '${vTypeVN}')">▶ XEM LẠI</button>` : '<span class="text-xs text-slate-400">Không có video</span>'}
                </td>
            `;
            list.appendChild(row);
        });

        renderPagination(paginationContainer, page, totalPages, total);

    } catch (err) {
        console.error(err);
        list.innerHTML = '<tr><td colspan="8" style="text-align: center; padding: 40px; color: #888;">Lỗi nạp dữ liệu</td></tr>';
    }
}

function renderPagination(container, currentPage, totalPages, totalCount) {
    if (!container) return;
    if (totalPages <= 1 && totalCount <= historyItemsPerPage) {
        container.innerHTML = `
            <div class="pagination-container">
                <div class="pagination-info">Hiển thị <strong>${totalCount}</strong> bản ghi (15 ngày qua)</div>
                <div></div>
            </div>
        `;
        return;
    }

    const startItem = (currentPage - 1) * historyItemsPerPage + 1;
    const endItem = Math.min(currentPage * historyItemsPerPage, totalCount);

    let pageButtonsHtml = '';

    pageButtonsHtml += `<button class="page-btn" ${currentPage === 1 ? 'disabled' : ''} onclick="changeHistoryPage(${currentPage - 1})">❮ Trang trước</button>`;

    const maxVisiblePages = 5;
    let startPage = Math.max(1, currentPage - 2);
    let endPage = Math.min(totalPages, startPage + maxVisiblePages - 1);

    if (endPage - startPage < maxVisiblePages - 1) {
        startPage = Math.max(1, endPage - maxVisiblePages + 1);
    }

    if (startPage > 1) {
        pageButtonsHtml += `<button class="page-btn" onclick="changeHistoryPage(1)">1</button>`;
        if (startPage > 2) pageButtonsHtml += `<span style="padding: 0 6px; color: #94a3b8; font-weight: bold;">...</span>`;
    }

    for (let p = startPage; p <= endPage; p++) {
        pageButtonsHtml += `<button class="page-btn ${p === currentPage ? 'active' : ''}" onclick="changeHistoryPage(${p})">${p}</button>`;
    }

    if (endPage < totalPages) {
        if (endPage < totalPages - 1) pageButtonsHtml += `<span style="padding: 0 6px; color: #94a3b8; font-weight: bold;">...</span>`;
        pageButtonsHtml += `<button class="page-btn" onclick="changeHistoryPage(${totalPages})">${totalPages}</button>`;
    }

    pageButtonsHtml += `<button class="page-btn" ${currentPage === totalPages ? 'disabled' : ''} onclick="changeHistoryPage(${currentPage + 1})">Trang sau ❯</button>`;

    container.innerHTML = `
        <div class="pagination-container">
            <div class="pagination-info">Hiển thị <strong>${startItem}-${endItem}</strong> trong tổng số <strong>${totalCount}</strong> bản ghi (15 ngày qua)</div>
            <div class="pagination-controls">${pageButtonsHtml}</div>
        </div>
    `;
}

function changeHistoryPage(newPage) {
    const stationSelect = document.getElementById('filter-station');
    const productSelect = document.getElementById('filter-product');
    const hourSelect = document.getElementById('filter-hour');
    const dateInput = document.getElementById('filter-date');

    const stationId = stationSelect ? stationSelect.value : "";
    const productId = productSelect ? productSelect.value : "";
    const date = dateInput ? dateInput.value : "";
    const hour = hourSelect ? hourSelect.value : "";

    loadHistory(stationId, productId, date, hour, newPage);
    window.scrollTo({ top: 0, behavior: 'smooth' });
}

/**
 * Tải danh sách và thống kê lịch sử dừng máy
 */
async function loadDowntimeHistory(stationId = '', productId = '', date = '', hour = '', page = 1) {
    currentDowntimePage = page;
    const list = document.getElementById('downtime-history-list');
    const paginationContainer = document.getElementById('downtime-pagination');
    if (!list) return;

    list.innerHTML = '<tr><td colspan="8" style="text-align: center; padding: 40px; color: #888;">Đang tải dữ liệu dừng máy...</td></tr>';

    let url = `/api/events?event_type=downtime&page=${page}&limit=${downtimeItemsPerPage}&days=15`;
    if (stationId) url += `&camera_id=${stationId}`;
    if (productId) url += `&product_id=${productId}`;
    if (date) url += `&date=${date}`;
    if (hour !== "" && hour !== null && hour !== undefined) url += `&hour=${hour}`;

    try {
        const response = await fetch(url);
        const data = await response.json();
        const events = Array.isArray(data) ? data : (data.events || []);
        const total = data.total !== undefined ? data.total : events.length;
        const totalPages = data.total_pages !== undefined ? data.total_pages : 1;
        const totalDurationSec = data.total_duration_sec || 0.0;
        const avgDurationSec = data.avg_duration_sec || 0.0;

        // Cập nhật các thẻ KPI
        const countEl = document.getElementById('downtime-kpi-count');
        const totalTimeEl = document.getElementById('downtime-kpi-total-time');
        const avgTimeEl = document.getElementById('downtime-kpi-avg-time');

        if (countEl) countEl.innerText = `${total} lần`;
        if (totalTimeEl) totalTimeEl.innerText = formatDowntimeDisplay(totalDurationSec);
        if (avgTimeEl) avgTimeEl.innerText = formatDowntimeDisplay(avgDurationSec);

        list.innerHTML = '';

        if (events.length === 0) {
            list.innerHTML = '<tr><td colspan="8" style="text-align: center; padding: 40px; color: #888;">Không tìm thấy bản ghi dừng máy nào</td></tr>';
            if (paginationContainer) paginationContainer.innerHTML = '';
            return;
        }

        events.forEach(ev => {
            let dateStr = ev.timestamp || '';
            let timeStr = '-';
            if (dateStr.includes(' ')) {
                const parts = dateStr.split(' ');
                dateStr = parts[0];
                timeStr = parts.slice(1).join(' ');
            } else if (dateStr.includes('T')) {
                const parts = dateStr.split('T');
                dateStr = parts[0];
                timeStr = parts[1] ? parts[1].split('.')[0] : '';
            }

            const durNum = parseFloat(ev.duration || 0);
            const durationFormatted = formatDowntimeDisplay(durNum);
            const durSecOnly = Number.isInteger(durNum) ? `${durNum}s` : `${durNum.toFixed(1)}s`;

            const prodName = ev.definition_name ? ev.definition_name.replace(' (Auto)', '') : '-';
            const reasonText = ev.step_detected || 'Robot chưa lấy SP (> 5p)';

            const row = document.createElement('tr');
            row.className = 'event-row';
            row.innerHTML = `
                <td>${dateStr}</td>
                <td><span class="font-mono font-semibold text-slate-700">${timeStr}</span></td>
                <td><span class="badge-station" style="background:#fff7ed;color:#ea580c;border:1px solid #fed7aa;font-weight:700;">${ev.station_id || 'Trạm ' + ev.camera_id}</span></td>
                <td><span class="font-semibold text-slate-700">${prodName}</span></td>
                <td><span class="text-slate-600">${reasonText}</span></td>
                <td>
                    <span class="badge-downtime-duration">
                        ⏱️ ${durationFormatted} <small class="text-slate-500 font-normal">(${durSecOnly})</small>
                    </span>
                </td>
                <td>
                    <span class="badge-downtime-recovered">
                        <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3"><polyline points="20 6 9 17 4 12"></polyline></svg>
                        Đã kết thúc
                    </span>
                </td>
                <td>
                    ${ev.clip_path ? `<button class="btn-action" style="background:#ea580c;" onclick="openVideo('${ev.id}', '${ev.station_id || ev.camera_id}', 'Dừng máy (${durationFormatted})')">▶ XEM LẠI</button>` : '<span class="text-xs text-slate-400">Không có video</span>'}
                </td>
            `;
            list.appendChild(row);
        });

        renderDowntimePagination(paginationContainer, page, totalPages, total);

    } catch (err) {
        console.error("Error loading downtime history:", err);
        list.innerHTML = '<tr><td colspan="8" style="text-align: center; padding: 40px; color: #888;">Lỗi nạp dữ liệu dừng máy</td></tr>';
    }
}

function renderDowntimePagination(container, currentPage, totalPages, totalCount) {
    if (!container) return;
    if (totalPages <= 1 && totalCount <= downtimeItemsPerPage) {
        container.innerHTML = `
            <div class="pagination-container">
                <div class="pagination-info">Hiển thị <strong>${totalCount}</strong> lần dừng máy</div>
                <div></div>
            </div>
        `;
        return;
    }

    const startItem = (currentPage - 1) * downtimeItemsPerPage + 1;
    const endItem = Math.min(currentPage * downtimeItemsPerPage, totalCount);

    let pageButtonsHtml = '';

    pageButtonsHtml += `<button class="page-btn" ${currentPage === 1 ? 'disabled' : ''} onclick="changeDowntimePage(${currentPage - 1})">❮ Trang trước</button>`;

    const maxVisiblePages = 5;
    let startPage = Math.max(1, currentPage - 2);
    let endPage = Math.min(totalPages, startPage + maxVisiblePages - 1);

    if (endPage - startPage < maxVisiblePages - 1) {
        startPage = Math.max(1, endPage - maxVisiblePages + 1);
    }

    if (startPage > 1) {
        pageButtonsHtml += `<button class="page-btn" onclick="changeDowntimePage(1)">1</button>`;
        if (startPage > 2) pageButtonsHtml += `<span style="padding: 0 6px; color: #94a3b8; font-weight: bold;">...</span>`;
    }

    for (let p = startPage; p <= endPage; p++) {
        pageButtonsHtml += `<button class="page-btn ${p === currentPage ? 'active' : ''}" style="${p === currentPage ? 'background:#ea580c;border-color:#ea580c;' : ''}" onclick="changeDowntimePage(${p})">${p}</button>`;
    }

    if (endPage < totalPages) {
        if (endPage < totalPages - 1) pageButtonsHtml += `<span style="padding: 0 6px; color: #94a3b8; font-weight: bold;">...</span>`;
        pageButtonsHtml += `<button class="page-btn" onclick="changeDowntimePage(${totalPages})">${totalPages}</button>`;
    }

    pageButtonsHtml += `<button class="page-btn" ${currentPage === totalPages ? 'disabled' : ''} onclick="changeDowntimePage(${currentPage + 1})">Trang sau ❯</button>`;

    container.innerHTML = `
        <div class="pagination-container">
            <div class="pagination-info">Hiển thị <strong>${startItem}-${endItem}</strong> trong tổng số <strong>${totalCount}</strong> lần dừng máy</div>
            <div class="pagination-controls">${pageButtonsHtml}</div>
        </div>
    `;
}

function changeDowntimePage(newPage) {
    const stationSelect = document.getElementById('filter-downtime-station');
    const productSelect = document.getElementById('filter-downtime-product');
    const hourSelect = document.getElementById('filter-downtime-hour');
    const dateInput = document.getElementById('filter-downtime-date');

    const stationVal = stationSelect ? stationSelect.value : "";
    const productVal = productSelect ? productSelect.value : "";
    const dateVal = dateInput ? dateInput.value : "";
    const hourVal = hourSelect ? hourSelect.value : "";

    loadDowntimeHistory(stationVal, productVal, dateVal, hourVal, newPage);
    window.scrollTo({ top: 0, behavior: 'smooth' });
}

function exportDowntimeExcel() {
    const stationSelect = document.getElementById('filter-downtime-station');
    const productSelect = document.getElementById('filter-downtime-product');
    const hourSelect = document.getElementById('filter-downtime-hour');
    const dateInput = document.getElementById('filter-downtime-date');

    const stationVal = stationSelect ? stationSelect.value : "";
    const productVal = productSelect ? productSelect.value : "";
    const dateVal = dateInput ? dateInput.value : "";
    const hourVal = hourSelect ? hourSelect.value : "";

    let url = `/api/events/export_downtime_excel?camera_id=${stationVal}&product_id=${productVal}`;
    if (dateVal) url += `&date=${dateVal}`;
    if (hourVal !== "" && hourVal !== null && hourVal !== undefined) url += `&start_hour=${hourVal}&end_hour=${hourVal}`;

    window.location.href = url;
}

/* --- LOGIC TRANG THỐNG KÊ --- */
async function initStatsPage(selectedId = "") {
    const stationSelect = document.getElementById('filter-station');
    const productSelect = document.getElementById('filter-product');
    const dateInput = document.getElementById('target-date');
    const startHourSelect = document.getElementById('filter-start-hour');
    const endHourSelect = document.getElementById('filter-end-hour');
    if (!dateInput) return;

    const d = new Date();
    const today = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    dateInput.value = today;

    // Load filter options if empty
    if (stationSelect && stationSelect.options.length <= 1) {
        const response = await fetch('/api/cameras');
        const cameras = await response.json();
        cameras.forEach(cam => {
            const opt = document.createElement('option');
            const camId = cam.id || cam.station_id;
            opt.value = camId;
            opt.textContent = cam.name;
            if (camId === selectedId) opt.selected = true;
            stationSelect.appendChild(opt);
        });
    }

    // Load products dropdown on init
    await loadProducts(selectedId, 'filter-product');

    const triggerRefresh = () => {
        const dateVal = dateInput.value;
        const stationVal = stationSelect ? stationSelect.value : "";
        const productVal = productSelect ? productSelect.value : "";
        const statsGrid = document.querySelector('.stats-grid');
        if (statsGrid) statsGrid.classList.toggle('show-downtime', stationVal === 'machine_07' && productVal === 'TFF4040');
        const startH = startHourSelect ? startHourSelect.value : "";
        const endH = endHourSelect ? endHourSelect.value : "";
        loadStats(dateVal, stationVal, productVal, startH, endH);
    };

    triggerRefresh();

    // 5 phút cập nhật biểu đồ 1 lần (300,000 ms) để tránh giật/nháy màn hình
    if (statsInterval) clearInterval(statsInterval);
    statsInterval = setInterval(triggerRefresh, 300000);

    dateInput.onchange = triggerRefresh;
    if (stationSelect) {
        stationSelect.onchange = async () => {
            const selectedStation = stationSelect.value;
            const productsLoading = loadProducts(selectedStation, 'filter-product');
            triggerRefresh();
            await productsLoading;
        };
    }
    if (productSelect) productSelect.onchange = triggerRefresh;
    if (startHourSelect) startHourSelect.onchange = triggerRefresh;
    if (endHourSelect) endHourSelect.onchange = triggerRefresh;
}

function exportStatsExcel() {
    const stationSelect = document.getElementById('filter-station');
    const productSelect = document.getElementById('filter-product');
    const dateInput = document.getElementById('target-date');
    const startHourSelect = document.getElementById('filter-start-hour');
    const endHourSelect = document.getElementById('filter-end-hour');

    const dateVal = dateInput ? dateInput.value : "";
    const stationVal = stationSelect ? stationSelect.value : "";
    const productVal = productSelect ? productSelect.value : "";
    const startH = startHourSelect ? startHourSelect.value : "";
    const endH = endHourSelect ? endHourSelect.value : "";

    let url = `/api/stats/export_excel?date=${dateVal}`;
    if (stationVal) url += `&camera_id=${stationVal}`;
    if (productVal) url += `&product_id=${productVal}`;
    if (startH !== "" && startH !== null && startH !== undefined) url += `&start_hour=${startH}`;
    if (endH !== "" && endH !== null && endH !== undefined) url += `&end_hour=${endH}`;

    window.location.href = url;
}

/**
 * Định dạng thời gian dừng máy chi tiết (Giờ, Phút, Giây)
 */
function formatDowntimeDisplay(secTotal) {
    const total = parseFloat(secTotal) || 0;
    if (total <= 0) return '0s';
    if (total < 60) {
        return `${Math.round(total)}s`;
    }
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = Math.round(total % 60);
    if (h > 0) {
        return `${h}h ${m}p ${s.toString().padStart(2, '0')}s`;
    }
    return `${m}p ${s.toString().padStart(2, '0')}s`;
}

async function loadStats(date, cameraId = "", productId = "", startHour = "", endHour = "") {
    const requestVersion = ++statsRequestVersion;
    try {
        // Clean up inputs
        if (cameraId === "undefined" || cameraId === "null") cameraId = "";
        if (productId === "undefined" || productId === "null") productId = "";

        let filter = `date=${date}`;
        if (cameraId) filter += `&camera_id=${cameraId}`;
        if (productId) filter += `&product_id=${productId}`;
        if (startHour !== "" && startHour !== null && startHour !== undefined) filter += `&start_hour=${startHour}`;
        if (endHour !== "" && endHour !== null && endHour !== undefined) filter += `&end_hour=${endHour}`;

        // Apply all panels together, and ignore results from older filter selections.
        const endpoints = ['summary', 'distribution', 'trend', 'hourly'];
        const responses = await Promise.all(endpoints.map(endpoint => fetch(`/api/stats/${endpoint}?${filter}`)));
        if (responses.some(response => !response.ok)) throw new Error('Không tải được thống kê');
        const [summary, distData, trendData, hourlyData] = await Promise.all(responses.map(response => response.json()));
        if (requestVersion !== statsRequestVersion) return;
        const violEl = document.getElementById('total-violations');
        if (violEl) violEl.innerText = summary.total_violations;

        const correctCycles = summary.correct_cycles !== undefined ? summary.correct_cycles : summary.total_completions;
        const correctCyclesEl = document.getElementById('correct-cycles');
        if (correctCyclesEl) correctCyclesEl.innerText = correctCycles;

        const totalProds = summary.total_products ?? 0;
        const totalProdsEl = document.getElementById('total-products');
        if (totalProdsEl) totalProdsEl.innerText = `${totalProds}/4540`;

        const totalCompEl = document.getElementById('total-completions');
        if (totalCompEl) totalCompEl.innerText = `${totalProds}/4540`;

        const compRateEl = document.getElementById('compliance-rate');
        if (compRateEl) compRateEl.innerText = `${summary.compliance_rate}%`;

        const downtimeEl = document.getElementById('total-downtime');
        if (downtimeEl) {
            downtimeEl.innerText = `${summary.total_downtime_count || 0} lần (${formatDowntimeDisplay(summary.total_downtime_sec)})`;
        }

        // 2. Pie Chart (Biểu đồ tròn chi tiết loại lỗi)
        renderPieChart(distData);

        // 3. Line/Area Chart (Biểu đồ miền xu hướng tuần)
        renderLineChart(trendData);

        // 4. Hourly Area Chart (Biểu đồ miền diễn biến theo thời gian)
        renderHourlyChart(hourlyData);
    } catch (err) { console.error(err); }
}

function renderPieChart(data) {
    const canvas = document.getElementById('violationPieChart');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');

    if (pieChart) { try { pieChart.destroy(); } catch (e) { } pieChart = null; }

    const catMap = {
        'timeout': { name: 'Lỗi quá giờ', color: '#f59e0b' },
        'idle_timeout': { name: 'Lỗi quá giờ chờ', color: '#fbbf24' },
        'skip_step': { name: 'Lỗi bỏ bước', color: '#ef4444' },
        'wrong_sequence': { name: 'Lỗi sai thứ tự', color: '#dc2626' },
        'wrong_hand': { name: 'Lỗi sai tay thao tác', color: '#8b5cf6' },
        'wrong_position': { name: 'Lỗi vị trí linh kiện', color: '#ec4899' },
        'machine_stop': { name: 'Dừng máy (> 5p)', color: '#ea580c' },
    };

    const labels = [];
    const values = [];
    const colors = [];
    let otherCount = 0;

    Object.keys(data).forEach(key => {
        const val = data[key];
        if (key === 'success' || val <= 0) return;

        if (catMap[key]) {
            labels.push(catMap[key].name);
            values.push(val);
            colors.push(catMap[key].color);
        } else {
            otherCount += val;
        }
    });

    if (otherCount > 0) {
        labels.push('Sai thao tác khác');
        values.push(otherCount);
        colors.push('#3b82f6');
    }

    if (labels.length === 0) {
        labels.push('Không có lỗi');
        values.push(1);
        colors.push('#e2e8f0');
    }

    pieChart = new Chart(ctx, {
        type: 'doughnut',
        data: {
            labels: labels,
            datasets: [{
                data: values,
                backgroundColor: colors,
                borderWidth: 2,
                borderColor: '#ffffff'
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            plugins: {
                legend: {
                    position: 'bottom',
                    labels: { boxWidth: 12, padding: 15, font: { size: 12, weight: '600' } }
                }
            },
            cutout: '68%'
        }
    });
}

function renderLineChart(data) {
    const canvas = document.getElementById('violationLineChart');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');

    if (lineChart) { try { lineChart.destroy(); } catch (e) { } lineChart = null; }

    const labels = data.map(d => d.day);
    const values = data.map(d => d.count);

    // Dynamic gradient fill for Area Chart (Biểu đồ miền)
    const gradient = ctx.createLinearGradient(0, 0, 0, 300);
    gradient.addColorStop(0, 'rgba(45, 92, 247, 0.35)');
    gradient.addColorStop(1, 'rgba(45, 92, 247, 0.01)');

    lineChart = new Chart(ctx, {
        type: 'line',
        data: {
            labels: labels,
            datasets: [{
                label: 'Số lỗi vi phạm',
                data: values,
                borderColor: '#2d5cf7',
                borderWidth: 3,
                backgroundColor: gradient,
                fill: 'start',
                tension: 0.4,
                pointRadius: 5,
                pointHoverRadius: 7,
                pointBackgroundColor: '#2d5cf7',
                pointBorderColor: '#ffffff',
                pointBorderWidth: 2
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            plugins: {
                legend: { display: false },
                tooltip: {
                    backgroundColor: '#1e293b',
                    padding: 10,
                    cornerRadius: 8
                }
            },
            scales: {
                y: {
                    beginAtZero: true,
                    ticks: {
                        stepSize: 200,
                        precision: 0
                    }
                },
                x: { grid: { display: false } }
            }
        }
    });
    if (data && data.length > 0) {
        const trendTitle = document.getElementById('trend-title');
        if (trendTitle) {
            trendTitle.innerText = `Xu hướng vi phạm (Biểu đồ miền: ${data[0].date} đến ${data[data.length - 1].date})`;
        }
    }
}

function renderHourlyChart(data) {
    const canvas = document.getElementById('hourlyStatsChart');
    if (!canvas) return;
    const ctx = canvas.getContext('2d');

    if (hourlyChart) { try { hourlyChart.destroy(); } catch (e) { } hourlyChart = null; }

    const labels = data.map(d => d.hour);
    const completions = data.map(d => (d.products !== undefined && d.products !== null) ? d.products : (d.completions * 2));
    const violations = data.map(d => d.violations);

    // Area chart gradient fills for completion & violation
    const compGradient = ctx.createLinearGradient(0, 0, 0, 300);
    compGradient.addColorStop(0, 'rgba(16, 185, 129, 0.35)');
    compGradient.addColorStop(1, 'rgba(16, 185, 129, 0.01)');

    const violGradient = ctx.createLinearGradient(0, 0, 0, 300);
    violGradient.addColorStop(0, 'rgba(239, 68, 68, 0.35)');
    violGradient.addColorStop(1, 'rgba(239, 68, 68, 0.01)');

    hourlyChart = new Chart(ctx, {
        type: 'line',
        data: {
            labels: labels,
            datasets: [
                {
                    label: 'Sản phẩm hoàn thành',
                    data: completions,
                    borderColor: '#10b981',
                    borderWidth: 2.5,
                    backgroundColor: compGradient,
                    fill: 'start',
                    tension: 0.4,
                    pointRadius: 4,
                    pointBackgroundColor: '#10b981',
                    pointBorderColor: '#ffffff',
                    pointBorderWidth: 2
                },
                {
                    label: 'Lỗi vi phạm',
                    data: violations,
                    borderColor: '#ef4444',
                    borderWidth: 2.5,
                    backgroundColor: violGradient,
                    fill: 'start',
                    tension: 0.4,
                    pointRadius: 4,
                    pointBackgroundColor: '#ef4444',
                    pointBorderColor: '#ffffff',
                    pointBorderWidth: 2
                }
            ]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            animation: false,
            plugins: {
                legend: {
                    position: 'top',
                    labels: {
                        boxWidth: 14,
                        padding: 15,
                        font: { size: 12, weight: '600' }
                    }
                },
                tooltip: {
                    backgroundColor: '#1e293b',
                    padding: 10,
                    cornerRadius: 8
                }
            },
            scales: {
                y: {
                    beginAtZero: true,
                    ticks: {
                        stepSize: 200,
                        precision: 0
                    }
                },
                x: {
                    grid: { display: false }
                }
            }
        }
    });
}

/* --- LOGIC DASHBOARD & CAMERA --- */
function renderOverviewGrid(cameras) {
    const grid = document.getElementById('camera-grid');
    if (!grid) return;
    grid.innerHTML = '';
    cameras.forEach(cam => {
        const illustrationHtml = cam.illustration
            ? `<img src="${cam.illustration}" class="station-illustration" alt="${cam.name}">`
            : `<div class="station-icon">📸</div>`;
        const card = document.createElement('a');
        card.className = 'overview-card';
        card.href = cam.redirect_url || `/station/${cam.id}`;
        card.id = `overview-${cam.id}`;
        card.innerHTML = `
            <div class="overview-header-icon">${illustrationHtml}<div class="status-badge" id="status-badge-${cam.id}">${cam.monitoring_enabled === false ? 'ĐÃ TẮT' : 'INIT'}</div></div>
            <div class="overview-info">
                <div class="overview-header">
                    <span class="overview-name">${cam.name}</span>
                    <span id="station-product-count-${cam.id}" class="badge-tag bg-emerald-100 text-emerald-800 font-bold px-2 py-0.5 rounded text-xs">${cam.current_product || 'SP'}: ${cam.total_products || 0} SP</span>
                </div>
                <div id="step-name-${cam.id}" class="overview-step">${cam.monitoring_enabled === false ? 'Đã tắt giám sát' : 'Ready'}</div>
                <div class="progress-bar-container"><div class="progress-bar"><div id="progress-${cam.id}" class="progress-fill" style="width: 0%"></div></div></div>
                ${monitoringButton(cam)}
                <div id="zone-draw-container-${cam.id}" class="hidden mt-2 mb-3">
                    <button id="btn-zone-draw-${cam.id}" onclick="openZoneEditorModal('${cam.id}')" style="border: 1px solid rgba(59, 130, 246, 0.45); border-radius: 10px; background: rgba(59, 130, 246, 0.12); color: #93c5fd;" class="w-full py-2 px-3 hover:bg-blue-500/25 font-semibold text-sm transition flex items-center justify-center gap-2">
                        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/></svg>
                        <span>Thiết lập vùng ROI</span>
                    </button>
                </div>
            </div>
        `;
        grid.appendChild(card);
    });
}

function renderStationDetail(cam) {
    const container = document.getElementById('station-container');
    if (!container) return;

    container.innerHTML = `
        <div class="station-card" id="station-${cam.id}" style="height: calc(100vh - 140px); min-height: 500px;">
            <div class="video-section">
                <div class="video-wrapper">
                    <img id="video-feed-${cam.id}" class="video-feed" src="/video_feed/${cam.id}" alt="Stream">
                    <div class="bimanual-status">LH<div id="lh-${cam.id}" class="dot"></div> RH<div id="rh-${cam.id}" class="dot"></div></div>
                </div>
            </div>
            <div class="info-panel">
                <div class="station-header flex-wrap gap-2">
                    <div class="station-name whitespace-nowrap">${cam.name}</div>
                    <div class="flex items-center gap-2 flex-wrap">
                        <span id="station-product-count-${cam.id}" class="badge-tag bg-emerald-100 text-emerald-800 font-bold px-2.5 py-1 rounded text-xs whitespace-nowrap">0 SP</span>
                        <div id="status-${cam.id}" class="status-indicator whitespace-nowrap">${cam.monitoring_enabled === false ? 'ĐÃ TẮT GIÁM SÁT' : 'READY'}</div>
                    </div>
                </div>

                <div class="product-selector-box mb-4">
                    <label class="panel-title">Mã sản phẩm</label>
                    <select id="product-select-${cam.id}" class="modern-select" onchange="switchProduct('${cam.id}', this.value)">
                        <option value="">Đang tải mã hàng...</option>
                    </select>
                </div>
                ${monitoringButton(cam)}
                <div id="zone-draw-container-${cam.id}" class="hidden mt-2 mb-3">
                    <button id="btn-zone-draw-${cam.id}" onclick="openZoneEditorModal('${cam.id}')" style="border: 1px solid rgba(59, 130, 246, 0.45); border-radius: 10px; background: rgba(59, 130, 246, 0.12); color: #93c5fd;" class="w-full py-2 px-3 hover:bg-blue-500/25 font-semibold text-sm transition flex items-center justify-center gap-2">
                        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 2 7 12 12 22 7 12 2"/><polyline points="2 17 12 22 22 17"/><polyline points="2 12 12 17 22 12"/></svg>
                        <span>Thiết lập vùng ROI</span>
                    </button>
                </div>

                <!-- Countdown Banner replacing status-banner -->
                <div class="countdown-banner state-normal" id="countdown-banner-${cam.id}">
                    <div class="countdown-timer-icon" id="countdown-icon-${cam.id}">⏱️</div>
                    <div class="countdown-progress-container">
                        <div class="countdown-text-row">
                            <span class="countdown-label">
                                <span id="countdown-label-${cam.id}">Chu kỳ:</span> 
                                <span id="status-msg-${cam.id}" class="status-text font-bold ml-2">Hệ thống sẵn sàng</span>
                            </span>
                            <span id="countdown-val-${cam.id}" class="countdown-value">38.0s</span>
                        </div>
                        <div class="countdown-bar-bg">
                            <div id="countdown-bar-fill-${cam.id}" class="countdown-bar-fill" style="width: 100%"></div>
                        </div>
                    </div>
                </div>

                <div class="progress-section">
                    <div id="step-name-${cam.id}" class="current-step-title">${cam.monitoring_enabled === false ? 'Đã tắt giám sát' : 'Đang chờ bắt đầu...'}</div>
                    <div class="progress-bar"><div id="progress-${cam.id}" class="progress-fill" style="width: 0%"></div></div>
                </div>

                ${cam.id === 'machine_07' ? `
                <div class="downtime-info-box" id="downtime-box-${cam.id}">
                    <div class="flex items-center gap-2">
                        <span class="badge-tag">MÁY 7 - TFF4040</span>
                        <span class="font-medium text-slate-700" id="downtime-status-text-${cam.id}">Trạng thái: Đang hoạt động</span>
                    </div>
                    <div class="text-xs text-slate-500 font-semibold" id="downtime-stats-${cam.id}">
                        Dừng: 0 lần (0 phút)
                    </div>
                </div>
                ` : ''}

                <div class="sop-section" style="flex: 1; overflow: hidden; display: flex; flex-direction: column;">
                    <div class="panel-title">Quy trình thực hiện (SOP)</div>
                    <div id="sop-list-${cam.id}" class="sop-steps-checklist" style="flex: 1;"></div>
                </div>
            </div>
        </div>
    `;

    // Khởi tạo các thành phần
    initProductSelector(cam.id, cam.active_product || cam.engine_id);
    renderSopChecklist(cam.id);
    checkZoneStreamReady(cam.id);
    if (cam.id === 'machine_07') {
        loadStationDowntime(cam.id);
    }
}

function monitoringButton(cam) {
    if (cam.monitoring_enabled === null || cam.monitoring_enabled === undefined) {
        return '<div class="monitoring-unavailable">Không thể điều khiển giám sát</div>';
    }
    const enabled = cam.monitoring_enabled;
    return `<button type="button" class="monitoring-toggle ${enabled ? 'is-on' : 'is-off'}" data-camera-id="${cam.id}" data-enabled="${enabled}" onclick="toggleMonitoring(event, this)">${enabled ? 'Tắt giám sát' : 'Bật giám sát'}</button>`;
}

function updateMonitoringUI(cameraId, enabled) {
    const buttons = document.querySelectorAll(`.monitoring-toggle[data-camera-id="${cameraId}"]`);
    buttons.forEach(btn => {
        btn.dataset.enabled = String(enabled);
        btn.textContent = enabled ? 'Tắt giám sát' : 'Bật giám sát';
        btn.classList.toggle('is-on', enabled);
        btn.classList.toggle('is-off', !enabled);
    });
    const status = document.getElementById(`status-${cameraId}`);
    const step = document.getElementById(`step-name-${cameraId}`);
    const badge = document.getElementById(`status-badge-${cameraId}`);
    const statusFooter = document.getElementById(`status-msg-${cameraId}`);

    if (status) {
        status.textContent = enabled ? 'SẴN SÀNG' : 'ĐÃ TẮT GIÁM SÁT';
        status.style.background = enabled ? '#dcfce7' : '#f1f5f9';
        status.style.color = enabled ? '#15803d' : '#64748b';
    }
    if (step) {
        step.textContent = enabled ? 'Đang chờ bắt đầu...' : 'Đã tắt giám sát';
    }
    if (badge) {
        badge.textContent = enabled ? 'SẴN SÀNG' : 'ĐÃ TẮT';
        badge.style.background = enabled ? '#10b981' : '#64748b';
    }
    if (statusFooter && !enabled) {
        statusFooter.textContent = 'Đã tắt giám sát';
    }
}

async function toggleMonitoring(event, button) {
    event.preventDefault();
    event.stopPropagation();
    const cameraId = button.dataset.cameraId;
    const enabled = button.dataset.enabled !== 'true';
    button.disabled = true;
    try {
        const response = await fetch(`/api/station/${encodeURIComponent(cameraId)}/monitoring`, {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled })
        });
        const result = await response.json();
        if (!response.ok || !result.success) throw new Error(result.error || 'Không đổi được trạng thái');
        updateMonitoringUI(cameraId, result.monitoring_enabled);
    } catch (error) {
        if (typeof showToast === 'function') showToast('Lỗi', error.message, 'danger');
    } finally {
        button.disabled = false;
    }
}

/**
 * Tải số liệu dừng máy trong ngày từ API cho trạm
 */
async function loadStationDowntime(cameraId) {
    if (cameraId !== 'machine_07') return;
    try {
        const today = new Date().toISOString().split('T')[0];
        const res = await fetch(`/api/stats/summary?camera_id=${cameraId}&date=${today}`);
        const data = await res.json();
        const downtimeStats = document.getElementById(`downtime-stats-${cameraId}`);
        if (downtimeStats) {
            downtimeStats.innerText = `Số lần dừng: ${data.total_downtime_count || 0} | Tổng dừng: ${formatDowntimeDisplay(data.total_downtime_sec)}`;
        }
    } catch (e) {
        console.error("Error loading station downtime:", e);
    }
}

/**
 * Vẽ danh sách các bước SOP (Checklist)
 */
async function renderSopChecklist(cameraId) {
    const list = document.getElementById('sop-list-' + cameraId);
    if (!list) return;

    try {
        const response = await fetch(`/api/station/${cameraId}/sop`);
        const steps = await response.json();

        if (steps && Array.isArray(steps)) {
            list.innerHTML = '';
            steps.forEach((step, index) => {
                const item = document.createElement('div');
                item.className = 'sop-step-item';
                item.id = `step-item-${cameraId}-${index}`;
                item.innerHTML = `
                    <div class="step-number">${index + 1}</div>
                    <div class="step-info">
                        <div class="step-name">${step.step_name || step.name}</div>
                        <div class="step-desc">${step.logic || 'Yêu cầu thao tác tay'}</div>
                    </div>
                    <div class="step-status" id="step-status-${cameraId}-${index}">○</div>
                `;
                list.appendChild(item);
            });
        }
    } catch (err) { console.error("Failed to render SOP checklist:", err); }
}

/**
 * Khởi tạo bộ chọn mã sản phẩm
 */
async function initProductSelector(cameraId, currentProductId) {
    const select = document.getElementById(`product-select-${cameraId}`);
    if (!select) return;

    try {
        const response = await fetch(`/api/station/${cameraId}/products`);
        const products = await response.json();

        select.innerHTML = '';
        let foundCurrent = false;
        products.forEach(p => {
            const opt = document.createElement('option');
            opt.value = p.id;
            opt.textContent = p.name;
            if (p.id === currentProductId) {
                opt.selected = true;
                foundCurrent = true;
            }
            select.appendChild(opt);
        });
        if (currentProductId && !foundCurrent) {
            const opt = document.createElement('option');
            opt.value = currentProductId;
            opt.textContent = currentProductId;
            opt.selected = true;
            select.insertBefore(opt, select.firstChild);
        }

        // Cập nhật sản lượng ban đầu theo mã sản phẩm đang chọn
        const initialProd = select.value || currentProductId;
        if (initialProd) {
            updateStationProductCount(cameraId, initialProd);
        }
    } catch (err) { console.error("Failed to load products:", err); }
}

/**
 * Cập nhật sản lượng theo mã hàng cho trạm
 */
async function updateStationProductCount(cameraId, productId) {
    if (!cameraId || !productId) return;
    try {
        const response = await fetch(`/api/stats/summary?camera_id=${encodeURIComponent(cameraId)}&product_id=${encodeURIComponent(productId)}`);
        if (!response.ok) return;
        const data = await response.json();
        const badge = document.getElementById(`station-product-count-${cameraId}`);
        if (badge && data && data.total_products !== undefined) {
            badge.innerText = `${productId}: ${data.total_products} SP`;
        }
    } catch (err) {
        console.error("Failed to update product count for station:", err);
    }
}

/**
 * Chuyển đổi mã sản phẩm
 */
async function switchProduct(cameraId, productId) {
    if (!productId) return;

    const statusMsg = document.getElementById(`status-msg-${cameraId}`);
    if (statusMsg) statusMsg.innerText = "Đang chuyển đổi mã hàng...";

    try {
        const response = await fetch(`/api/station/${cameraId}/switch_product`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ product_id: productId })
        });
        const result = await response.json();

        if (result.success) {
            if (statusMsg) statusMsg.innerText = `Đã chuyển sang ${productId}`;
            // Cập nhật ngay badge sản lượng cho mã hàng mới
            const stationProdBadge = document.getElementById(`station-product-count-${cameraId}`);
            if (stationProdBadge && result.total_products !== undefined) {
                stationProdBadge.innerText = `${productId}: ${result.total_products} SP`;
            } else {
                updateStationProductCount(cameraId, productId);
            }
            // Nạp lại checklist mới
            renderSopChecklist(cameraId);
            // Hiển thị toast thông báo
            if (typeof showToast === 'function') showToast("Thành công", `Đã chuyển đổi sang mã hàng: ${productId}`, "success");
        } else {
            if (typeof showToast === 'function') showToast('Lỗi', result.error, 'danger');
        }
    } catch (err) {
        console.error("Switch product failed:", err);
    }
}

/**
 * Nạp danh sách 10 sự kiện gần nhất của một trạm cụ thể
 */
async function loadRecentEvents(cameraId) {
    const list = document.getElementById('recent-list-' + cameraId);
    if (!list) return;

    try {
        const response = await fetch(`/api/events?camera_id=${cameraId}&limit=10&format=list`);
        const data = await response.json();
        const events = Array.isArray(data) ? data : (data.events || []);

        list.innerHTML = '';
        if (events.length === 0) {
            list.innerHTML = '<div class="text-muted p-2 text-center text-sm">Chưa có dữ liệu</div>';
            return;
        }

        events.forEach(ev => {
            const isViolation = ev.sop_status === 'violation';
            const item = document.createElement('div');
            item.className = `recent-event-item ${isViolation ? 'border-l-red-500' : 'border-l-green-500'}`;
            item.innerHTML = `
                <div class="flex justify-between text-xs">
                    <span class="font-bold ${isViolation ? 'text-red-600' : 'text-green-600'}">
                        ${isViolation ? 'VI PHẠM' : 'HOÀN THÀNH'}
                    </span>
                    <span class="text-slate-400">${ev.timestamp.split(' ')[1]}</span>
                </div>
                <div class="text-sm text-slate-700">${ev.step_detected || 'Chu kỳ SOP'}</div>
            `;
            list.appendChild(item);
        });
    } catch (err) {
        console.error("Failed to load recent events:", err);
    }
}

/**
 * Hiển thị thông báo Toast
 */
function showToast(title, message, type = 'info') {
    let container = document.getElementById('toast-container');
    if (!container) {
        container = document.createElement('div');
        container.id = 'toast-container';
        container.className = 'toast-container';
        document.body.appendChild(container);
    }
    container.style.cssText = 'position:fixed;top:20px;right:20px;z-index:99999;display:flex;flex-direction:column;gap:10px;pointer-events:none;';

    const toast = document.createElement('div');
    const normType = type === 'error' ? 'danger' : type;
    toast.className = `toast ${normType}`;
    const borderColor = normType === 'success' ? '#10b981' : (normType === 'danger' ? '#ef4444' : (normType === 'warning' ? '#f59e0b' : '#3b82f6'));
    const titleColor = borderColor;
    toast.style.cssText = `background:#ffffff;border:1px solid #e2e8f0;border-left:5px solid ${borderColor};padding:12px 16px;border-radius:8px;box-shadow:0 10px 25px rgba(0,0,0,0.12);pointer-events:auto;min-width:280px;max-width:420px;display:flex;flex-direction:column;gap:4px;opacity:1;transition:all 0.3s ease;`;

    const now = new Date();
    const timeStr = now.getHours().toString().padStart(2, '0') + ':' +
        now.getMinutes().toString().padStart(2, '0') + ':' +
        now.getSeconds().toString().padStart(2, '0');

    toast.innerHTML = `
        <div class="toast-header" style="display:flex;align-items:center;justify-content:space-between;gap:12px;">
            <span class="toast-title" style="font-weight:700;font-size:13px;color:${titleColor};">${title}</span>
            <div style="display:flex;align-items:center;gap:8px;">
                <span class="toast-time" style="font-size:11px;color:#94a3b8;">${timeStr}</span>
                <button class="toast-close" type="button" style="background:none;border:none;color:#64748b;font-size:16px;line-height:1;cursor:pointer;">&times;</button>
            </div>
        </div>
        <div class="toast-body" style="font-size:13px;color:#334155;">${message}</div>
    `;

    container.appendChild(toast);

    // Xử lý nút đóng nhanh
    const closeBtn = toast.querySelector('.toast-close');
    let autoRemoveTimeout = null;

    const dismissToast = () => {
        if (autoRemoveTimeout) clearTimeout(autoRemoveTimeout);
        toast.style.opacity = '0';
        toast.style.transform = 'translateX(100%)';
        setTimeout(() => toast.remove(), 300);
    };

    if (closeBtn) {
        closeBtn.onclick = dismissToast;
    }

    // Tự động xóa sau 5 giây
    autoRemoveTimeout = setTimeout(dismissToast, 5000);
}

// Socket IO logic giữ nguyên
socket.on('step_update', (data) => {
    const {
        camera_id, cycle_count, current_step, status_msg,
        progress_percent, step_index, cycle_time_left,
        is_machine_stopped, machine_stopped_duration, stop_count, total_downtime_sec, machine_status
    } = data;

    // --- CẬP NHẬT TRANG THỐNG KÊ & SỰ KIỆN GẦN NHẤT REALTIME ---
    const statsEventKey = `${cycle_count}:${data.sop_status}:${data.total_products}`;
    const statsEventChanged = statsLastEventByCamera.get(camera_id) !== statsEventKey;
    statsLastEventByCamera.set(camera_id, statsEventKey);
    if ((data.sop_status === 'completed' || data.sop_status === 'violation' || data.new_product_event || (data.total_products !== undefined && statsEventChanged)) && statsEventChanged) {
        const statsDateInput = document.getElementById('target-date');
        if (statsDateInput && !statsRealtimeTimer) {
            statsRealtimeTimer = setTimeout(() => {
                statsRealtimeTimer = null;
                const date = document.getElementById('target-date');
                if (!date) return;
                const value = id => document.getElementById(id)?.value || "";
                loadStats(date.value, value('filter-station'), value('filter-product'), value('filter-start-hour'), value('filter-end-hour'));
            }, 1000);
        }
        // Tự động tải lại lịch sử 10 sự kiện gần nhất nếu đang xem trạm này
        const stationContainer = document.getElementById('station-container');
        if (stationContainer && stationContainer.getAttribute('data-camera-id') === camera_id) {
            loadRecentEvents(camera_id);
        }
    }

    // Cập nhật Live Grid nếu đang mở chế độ Xem tất cả
    if (typeof isLiveGridActive !== 'undefined' && isLiveGridActive && typeof updateLiveGridCellStatus === 'function') {
        updateLiveGridCellStatus(camera_id, data);
    }

    // Cập nhật Progress Bar & Tiêu đề
    const fill = document.getElementById(`progress-${camera_id}`);
    const label = document.getElementById(`step-name-${camera_id}`);
    const cycle = document.getElementById(`cycle-count-${camera_id}`);
    const statusFooter = document.getElementById(`status-msg-${camera_id}`);
    const statusIndicator = document.getElementById(`status-${camera_id}`);
    const overviewCard = document.getElementById(`overview-${camera_id}`);
    const statusBadge = document.getElementById(`status-badge-${camera_id}`);
    const countdownVal = document.getElementById(`countdown-val-${camera_id}`);
    const countdownFill = document.getElementById(`countdown-bar-fill-${camera_id}`);
    const countdownBanner = document.getElementById(`countdown-banner-${camera_id}`);
    const countdownLabel = document.getElementById(`countdown-label-${camera_id}`);
    const countdownIcon = document.getElementById(`countdown-icon-${camera_id}`);
    const downtimeStatusText = document.getElementById(`downtime-status-text-${camera_id}`);
    const downtimeStats = document.getElementById(`downtime-stats-${camera_id}`);

    if (fill) fill.style.width = `${progress_percent}%`;
    if (label) label.innerText = current_step;
    if (cycle) cycle.innerText = cycle_count;
    const stationProdBadge = document.getElementById(`station-product-count-${camera_id}`);
    if (stationProdBadge && data.total_products !== undefined) {
        const prodCode = data.product_id || (document.getElementById(`product-select-${camera_id}`)?.value) || 'SP';
        stationProdBadge.innerText = `${prodCode}: ${data.total_products} SP`;
    }
    if (statusFooter) statusFooter.innerText = status_msg;

    // Đổi màu indicator nếu đang chạy
    if (statusIndicator) {
        const toggleBtn = document.querySelector(`.monitoring-toggle[data-camera-id="${camera_id}"]`);
        const isOff = (toggleBtn && toggleBtn.dataset.enabled === 'false') || status_msg === 'Đã tắt giám sát';
        if (isOff) {
            statusIndicator.innerText = "ĐÃ TẮT GIÁM SÁT";
            statusIndicator.style.background = "#f1f5f9";
            statusIndicator.style.color = "#64748b";
        } else {
            statusIndicator.innerText = "STREAMING";
            statusIndicator.style.background = "#dcfce7";
            statusIndicator.style.color = "#15803d";
        }
    }

    // --- XỬ LÝ TRẠNG THÁI DỪNG MÁY (MÁY 7 - TFF4040) ---
    if (is_machine_stopped) {
        const dur = machine_stopped_duration || 0;
        const mins = Math.floor(dur / 60).toString().padStart(2, '0');
        const secs = Math.floor(dur % 60).toString().padStart(2, '0');
        const stopTimeStr = `${mins}:${secs}`;

        // 1. Thẻ tổng quan (Overview Card)
        if (overviewCard) {
            overviewCard.classList.add('machine-stopped-card');
        }
        if (statusBadge) {
            statusBadge.innerText = `DỪNG MÁY (${stopTimeStr})`;
            statusBadge.classList.add('badge-stopped');
        }
        if (label) {
            label.innerText = `⚠️ Dừng máy: Robot chưa lấy SP (${stopTimeStr})`;
            label.style.color = '#c2410c';
        }

        // 2. Chi tiết trạm (Station Detail)
        if (statusIndicator) {
            statusIndicator.innerText = "DỪNG MÁY";
            statusIndicator.style.background = "#ffedd5";
            statusIndicator.style.color = "#c2410c";
        }

        if (countdownBanner) {
            countdownBanner.classList.remove('state-normal', 'state-warning', 'state-danger');
            countdownBanner.classList.add('state-machine-stopped');
        }
        if (countdownIcon) countdownIcon.innerText = `🛑`;
        if (countdownLabel) countdownLabel.innerText = `MÁY TẠM DỪNG: `;
        if (statusFooter) statusFooter.innerText = `Robot chưa lấy SP (> 5 phút)`;
        if (countdownVal) countdownVal.innerText = `Dừng ${stopTimeStr}`;
        if (countdownFill) {
            countdownFill.style.width = '100%';
            countdownFill.style.background = '#ea580c';
            countdownFill.classList.remove('warning', 'danger');
        }

        // 3. Widget Dừng máy
        if (downtimeStatusText) {
            downtimeStatusText.innerHTML = `<span class="text-orange-600 font-bold">⚠️ DỪNG MÁY (${stopTimeStr})</span>`;
        }
        if (downtimeStats) {
            downtimeStats.innerText = `Số lần dừng: ${stop_count || 0} | Tổng dừng: ${formatDowntimeDisplay(total_downtime_sec)}`;
        }
    } else {
        // Trạng thái bình thường
        if (overviewCard) {
            overviewCard.classList.remove('machine-stopped-card');
        }
        if (statusBadge) {
            statusBadge.classList.remove('badge-stopped');
        }
        if (label) {
            label.style.color = '';
        }
        if (countdownBanner) {
            countdownBanner.classList.remove('state-machine-stopped');
        }
        if (countdownFill) {
            countdownFill.style.background = '';
        }
        if (downtimeStatusText) {
            downtimeStatusText.innerHTML = `<span class="text-emerald-600 font-medium">Trạng thái: Đang hoạt động</span>`;
        }
        if (downtimeStats) {
            downtimeStats.innerText = `Số lần dừng: ${stop_count || 0} | Tổng dừng: ${formatDowntimeDisplay(total_downtime_sec)}`;
        }

        // Cập nhật Countdown Timer khi máy hoạt động bình thường
        if (cycle_time_left !== undefined) {
            if (countdownVal) countdownVal.innerText = `${cycle_time_left.toFixed(1)}s`;
            if (countdownFill) {
                const maxCycleTime = data.max_cycle_time || 38.0;
                const percentage = (cycle_time_left / maxCycleTime) * 100;
                countdownFill.style.width = `${percentage}%`;

                // Remove previous classes
                countdownFill.classList.remove('warning', 'danger');
                if (countdownBanner) {
                    countdownBanner.classList.remove('state-normal', 'state-warning', 'state-danger');
                }

                if (data.sop_status === 'violation') {
                    countdownFill.classList.add('danger');
                    if (countdownBanner) countdownBanner.classList.add('state-danger');
                    if (countdownVal) countdownVal.innerText = `TIMEOUT`;
                    if (countdownLabel) countdownLabel.innerText = `Lỗi quá giờ: `;
                    if (countdownIcon) countdownIcon.innerText = `🚨`;
                } else if (cycle_time_left <= 5.0) {
                    countdownFill.classList.add('danger');
                    if (countdownBanner) countdownBanner.classList.add('state-danger');
                    if (countdownLabel) countdownLabel.innerText = `Thời gian còn lại: `;
                    if (countdownIcon) countdownIcon.innerText = `⚠️`;
                } else if (cycle_time_left <= 15.0) {
                    countdownFill.classList.add('warning');
                    if (countdownBanner) countdownBanner.classList.add('state-warning');
                    if (countdownLabel) countdownLabel.innerText = `Thời gian còn lại: `;
                    if (countdownIcon) countdownIcon.innerText = `⏱️`;
                } else {
                    if (countdownBanner) countdownBanner.classList.add('state-normal');
                    if (countdownLabel) {
                        if (data.sop_status === 'idle') {
                            countdownLabel.innerText = `Chu kỳ tiếp theo: `;
                            if (countdownIcon) countdownIcon.innerText = `⏱️`;
                        } else if (data.sop_status === 'completed') {
                            countdownLabel.innerText = `Hoàn thành chu kỳ! `;
                            if (countdownIcon) countdownIcon.innerText = `✅`;
                        } else {
                            countdownLabel.innerText = `Chu kỳ: `;
                            if (countdownIcon) countdownIcon.innerText = `⏱️`;
                        }
                    }
                }
            }
        }
    }

    // --- LOGIC TÍCH CHỌN CHECKLIST ---
    if (step_index !== undefined) {
        // Lấy tất cả các item trong checklist của trạm này
        const steps = document.querySelectorAll(`[id^="step-item-${camera_id}-"]`);

        steps.forEach((el, idx) => {
            const statusIcon = document.getElementById(`step-status-${camera_id}-${idx}`);

            // Xóa hết trạng thái cũ
            el.classList.remove('active', 'completed');

            const isCompleted = (data.step_states && Array.isArray(data.step_states))
                ? !!data.step_states[idx]
                : (idx < step_index);

            if (isCompleted) {
                // Các bước đã hoàn thành
                el.classList.add('completed');
                if (statusIcon) {
                    statusIcon.innerHTML = '✓';
                    statusIcon.style.color = '#10b981'; // Màu xanh lá
                }
            } else if (idx === step_index) {
                // Bước đang thực hiện
                el.classList.add('active');
                if (statusIcon) {
                    statusIcon.innerHTML = '▶';
                    statusIcon.style.color = '#3b82f6'; // Màu xanh dương
                }

                // TỰ ĐỘNG CUỘN ĐẾN BƯỚC NÀY
                el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            } else {
                // Các bước chưa tới
                if (statusIcon) {
                    statusIcon.innerHTML = '○';
                    statusIcon.style.color = '#cbd5e1';
                }
            }
        });
    }
});

/* --- SPA NAVIGATION LOGIC --- */
function initSpaNavigation() {
    document.querySelectorAll('aside a, .nav-link').forEach(link => {
        // Sử dụng addEventListener để không ghi đè thuộc tính onclick="..." có sẵn trong HTML
        link.addEventListener('click', async (e) => {
            // Nếu sự kiện đã bị ngăn chặn (ví dụ bởi showTab() trả về false), thì dừng lại
            if (e.defaultPrevented) return;

            const href = link.getAttribute('href');
            if (href && href.startsWith('/') && !href.includes('/station/')) {
                e.preventDefault();
                await loadPage(href);
            }
        });
    });
}

async function loadPage(path, push = true) {
    const mainArea = document.getElementById('main-content-area');
    if (!mainArea) return;

    mainArea.style.opacity = '0.5'; // Làm mờ nhẹ khi đang tải

    try {
        const response = await fetch(path);
        const text = await response.text();
        const parser = new DOMParser();
        const doc = parser.parseFromString(text, 'text/html');
        const newContent = doc.getElementById('main-content-area');

        if (newContent) {
            if (push) history.pushState({ path }, '', path);
            mainArea.innerHTML = newContent.innerHTML;

            // Cập nhật trạng thái Active trên Sidebar
            updateSidebarActiveState(path);

            await initDashboard(); // Nạp lại dữ liệu cho trang mới
            initSpaNavigation();
            mainArea.style.opacity = '1';
        }
    } catch (err) {
        console.error("SPA Load failed, falling back to normal navigation:", err);
        window.location.href = path;
    }
}

/**
 * Cập nhật CSS class active cho các link sidebar dựa trên path hiện tại
 */
function updateSidebarActiveState(path) {
    document.querySelectorAll('aside a').forEach(link => {
        if (!link) return;
        const href = link.getAttribute('href');
        // Logic nhận diện path linh hoạt (hỗ trợ cả tab-id hoặc url path)
        const isActive = (href === path) ||
            (path === '/' && href === '/sop') ||
            (path.includes(href) && href !== '/');

        if (isActive) {
            link.classList.add('bg-primary/10', 'text-primary');
            link.classList.remove('text-slate-600', 'hover:bg-slate-50');
        } else if (href && href !== '#') {
            link.classList.remove('bg-primary/10', 'text-primary');
            link.classList.add('text-slate-600', 'hover:bg-slate-50');
        }
    });
}

async function updateSystemHealth() {
    try {
        const response = await fetch('/api/system/health');
        const data = await response.json();
        const appStats = data.app || {};
        const srvStats = data.server || {};

        const appCpuEl = document.getElementById('app-cpu-val');
        const appRamEl = document.getElementById('app-ram-val');
        const srvCpuEl = document.getElementById('cpu-val');
        const srvRamEl = document.getElementById('ram-val');
        const srvDiskEl = document.getElementById('disk-val');

        if (appCpuEl && appStats.cpu_percent !== undefined) {
            appCpuEl.innerText = `${appStats.cpu_percent}%`;
        }
        if (appRamEl && appStats.ram_mb !== undefined) {
            appRamEl.innerText = appStats.ram_mb >= 1024
                ? `${appStats.ram_gb} GB`
                : `${Math.round(appStats.ram_mb)} MB`;
        }
        if (srvCpuEl) {
            const cpu = srvStats.cpu_percent !== undefined ? srvStats.cpu_percent : data.cpu_usage_percent;
            srvCpuEl.innerText = `${cpu}%`;
        }
        if (srvRamEl) {
            if (srvStats.ram_used_gb !== undefined && srvStats.ram_total_gb !== undefined) {
                srvRamEl.innerText = `${srvStats.ram_used_gb} / ${srvStats.ram_total_gb} GB`;
            } else {
                srvRamEl.innerText = `${data.ram_used_mb} MB`;
            }
        }
        if (srvDiskEl) {
            const disk = srvStats.disk_free_gb !== undefined ? srvStats.disk_free_gb : data.disk_free_gb;
            srvDiskEl.innerText = `${disk} GB Free`;
        }
    } catch (err) { }
}

// --- LẮNG NGHE THÔNG BÁO VI PHẠM (DẠNG TOAST) ---
socket.on('violation', (data) => {
    const { camera_id, violation_type, expected_step, detected_step, timestamp, clip_path } = data;

    // Nếu đang ở trang Chi tiết trạm cụ thể, chỉ hiện thông báo vi phạm của chính trạm đó
    const stationContainer = document.getElementById('station-container');
    if (stationContainer) {
        const currentCamId = stationContainer.getAttribute('data-camera-id');
        if (currentCamId && currentCamId !== camera_id) {
            return; // Bỏ qua vi phạm của máy khác theo yêu cầu người dùng
        }
    }

    // 2. Hiệu ứng rung đỏ khung hình video
    const card = document.getElementById(`station-${camera_id}`);
    if (card) {
        card.classList.add('violation-active');
        setTimeout(() => card.classList.remove('violation-active'), 3000);
    }

    // 3. Cập nhật trạng thái VI PHẠM + xếp hạng lỗi trên Live Grid
    if (typeof isLiveGridActive !== 'undefined' && isLiveGridActive && typeof flashLiveGridViolation === 'function') {
        flashLiveGridViolation(camera_id);
    }
});

// --- LẮNG NGHE THAY ĐỔI TRẠNG THÁI BẬT/TẮT GIÁM SÁT REALTIME ---
socket.on('monitoring_status_changed', (data) => {
    if (data && data.camera_id !== undefined && data.monitoring_enabled !== undefined) {
        updateMonitoringUI(data.camera_id, data.monitoring_enabled);
        if (typeof isLiveGridActive !== 'undefined' && isLiveGridActive && typeof updateLiveGridMonitoringBadge === 'function') {
            updateLiveGridMonitoringBadge(data.camera_id, data.monitoring_enabled);
        }
    }
});

// --- TRÌNH VẼ VÙNG ROI ĐỘNG TRONG DIALOG (LƯU THEO CAM + MÃ) ---
const zoneModalState = {
    camId: null,
    productId: 'ALL',
    zones: {},
    activeZone: ''
};

async function checkZoneStreamReady(camId) {
    const container = document.getElementById(`zone-draw-container-${camId}`);
    const img = document.getElementById(`video-feed-${camId}`);
    if (!container) return;

    const showIfReady = async () => {
        if (img && img.complete && img.naturalWidth > 0) {
            container.classList.remove('hidden');
            return true;
        }
        try {
            const res = await fetch(`/api/station/${camId}/zones`);
            const data = await res.json();
            if (data.stream_ready) {
                container.classList.remove('hidden');
                return true;
            }
        } catch (e) { }
        return false;
    };

    if (img) {
        img.addEventListener('load', () => container.classList.remove('hidden'));
    }
    if (!(await showIfReady())) {
        const timer = setInterval(async () => {
            if (!document.getElementById(`zone-draw-container-${camId}`)) {
                clearInterval(timer);
                return;
            }
            if (await showIfReady()) {
                clearInterval(timer);
            }
        }, 2000);
    }
}

function ensureZoneModal() {
    let modal = document.getElementById('zone-editor-modal');
    if (modal) return modal;

    modal = document.createElement('div');
    modal.id = 'zone-editor-modal';
    modal.className = 'hidden fixed inset-0 z-50 bg-black/75 flex items-center justify-center p-4';
    modal.innerHTML = `
        <div class="bg-slate-900 border border-slate-700 rounded shadow-2xl max-w-5xl w-full flex flex-col overflow-hidden text-slate-100">
            <div class="px-5 py-3 bg-slate-800 border-b border-slate-700 flex items-center justify-between">
                <div class="font-bold text-base flex items-center gap-2">
                    <span>Thiết lập vùng ROI</span>
                    <span class="text-slate-500">/</span>
                    <span id="zone-modal-cam-label" class="text-emerald-400 text-sm"></span>
                    <span class="text-slate-500">·</span>
                    <span id="zone-modal-product-label" class="text-blue-300 text-sm"></span>
                </div>
                <button onclick="closeZoneEditorModal()" title="Đóng (Esc)" class="text-slate-400 hover:text-white bg-slate-700/60 hover:bg-slate-700 px-2.5 py-1 rounded text-xs font-semibold transition">Esc</button>
            </div>
            <div class="p-3 bg-slate-800/70 flex flex-wrap items-center gap-3 border-b border-slate-700">
                <label class="font-semibold text-slate-300 text-sm">Vùng:</label>
                <select id="zone-modal-select" onchange="onZoneModalSelectChange()" class="bg-slate-900 border border-slate-600 text-slate-100 rounded text-sm py-1.5 px-3 min-w-[180px]"></select>
                <span id="zone-modal-pt-count" class="text-xs font-semibold text-slate-300 bg-slate-900 border border-slate-700 px-2.5 py-1 rounded">0 điểm</span>
                <span class="text-xs text-slate-400 hidden sm:inline">Chuột trái: Chấm điểm · Chuột phải: Hoàn tác</span>
                <div class="flex items-center gap-2 ml-auto">
                    <button onclick="refreshZoneSnapshot()" class="px-3 py-1.5 bg-slate-700 hover:bg-slate-600 text-slate-100 rounded text-xs font-semibold transition">Chụp lại</button>
                    <button onclick="clearCurrentModalZone()" class="px-3 py-1.5 bg-amber-500/20 hover:bg-amber-500/30 text-amber-300 border border-amber-500/30 rounded text-xs font-semibold transition">Vẽ lại</button>
                    <button onclick="deleteModalZoneFromDB()" class="px-3 py-1.5 bg-rose-500/20 hover:bg-rose-500/30 text-rose-300 border border-rose-500/30 rounded text-xs font-semibold transition">Xóa DB</button>
                    <button onclick="saveModalZonesToDB()" class="px-4 py-1.5 bg-emerald-600 hover:bg-emerald-500 text-white rounded text-xs font-bold transition">Lưu vùng</button>
                </div>
            </div>
            <div class="p-4 bg-slate-950 flex items-center justify-center overflow-auto" style="min-height: 360px;">
                <div style="position: relative; display: inline-block; line-height: 0; border: 1px solid #334155; border-radius: 8px; overflow: hidden;">
                    <img id="zone-modal-img" alt="Snapshot" style="max-width: 100%; max-height: 70vh; display: block; user-select: none;" draggable="false" />
                    <canvas id="zone-modal-canvas" style="position: absolute; top: 0; left: 0; width: 100%; height: 100%; cursor: crosshair;"></canvas>
                </div>
            </div>
        </div>
    `;
    document.body.appendChild(modal);

    const canvas = document.getElementById('zone-modal-canvas');
    const img = document.getElementById('zone-modal-img');
    canvas.addEventListener('click', onZoneModalCanvasClick);
    canvas.addEventListener('contextmenu', onZoneModalRightClick);
    img.addEventListener('load', renderZoneModalCanvas);
    window.addEventListener('resize', () => {
        if (!modal.classList.contains('hidden')) renderZoneModalCanvas();
    });
    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape' && !modal.classList.contains('hidden')) {
            closeZoneEditorModal();
        }
    });

    return modal;
}

async function openZoneEditorModal(camId) {
    try {
        const prodSelect = document.getElementById(`product-select-${camId}`);
        const activeProd = prodSelect && prodSelect.value ? prodSelect.value : '';
        const res = await fetch(`/api/station/${camId}/zones?product_id=${encodeURIComponent(activeProd)}`);
        const data = await res.json();
        const imgFeed = document.getElementById(`video-feed-${camId}`);
        const hasImgFrame = imgFeed && imgFeed.complete && imgFeed.naturalWidth > 0;
        if (!data.stream_ready && !hasImgFrame) {
            showZoneToast('Chưa bắt được luồng camera hoặc video! Vui lòng đợi luồng hiển thị rồi mới vẽ vùng.', 'error');
            return;
        }

        const modal = ensureZoneModal();
        const select = document.getElementById('zone-modal-select');
        const label = document.getElementById('zone-modal-cam-label');
        const prodLabel = document.getElementById('zone-modal-product-label');

        if (label) label.textContent = camId;
        const resolvedProd = activeProd || data.product_id || 'ALL';
        if (prodLabel) prodLabel.textContent = resolvedProd;

        const zoneNames = data.zone_names || Object.keys(data.zones || {});
        select.innerHTML = '';
        zoneNames.forEach((zName) => {
            const opt = document.createElement('option');
            opt.value = zName;
            opt.textContent = zName;
            select.appendChild(opt);
        });

        zoneModalState.camId = camId;
        zoneModalState.productId = resolvedProd;
        zoneModalState.zones = {};
        zoneModalState.activeZone = select.value || zoneNames[0] || '';

        modal.classList.remove('hidden');
        refreshZoneSnapshot();
    } catch (err) {
        console.error('Error opening zone modal:', err);
        showZoneToast('Không thể mở trình vẽ vùng.', 'error');
    }
}

function closeZoneEditorModal() {
    const modal = document.getElementById('zone-editor-modal');
    if (modal) modal.classList.add('hidden');
}

function refreshZoneSnapshot() {
    if (!zoneModalState.camId) return;
    const img = document.getElementById('zone-modal-img');
    if (img) {
        img.src = `/api/station/${zoneModalState.camId}/snapshot?t=${Date.now()}`;
    }
}

function onZoneModalSelectChange() {
    const select = document.getElementById('zone-modal-select');
    if (!select) return;
    zoneModalState.activeZone = select.value;
    renderZoneModalCanvas();
}

function onZoneModalCanvasClick(e) {
    const canvas = document.getElementById('zone-modal-canvas');
    if (!canvas || !zoneModalState.activeZone) return;

    const rect = canvas.getBoundingClientRect();
    const xNorm = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
    const yNorm = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));

    const zName = zoneModalState.activeZone;
    if (!zoneModalState.zones[zName]) zoneModalState.zones[zName] = [];
    zoneModalState.zones[zName].push([Number(xNorm.toFixed(4)), Number(yNorm.toFixed(4))]);
    renderZoneModalCanvas();
}

function onZoneModalRightClick(e) {
    e.preventDefault();
    if (!zoneModalState.activeZone) return;
    const pts = zoneModalState.zones[zoneModalState.activeZone];
    if (pts && pts.length > 0) {
        pts.pop();
        renderZoneModalCanvas();
    }
}

function clearCurrentModalZone() {
    if (!zoneModalState.activeZone) return;
    zoneModalState.zones[zoneModalState.activeZone] = [];
    renderZoneModalCanvas();
}

function showZoneToast(message, type = 'success') {
    let toast = document.getElementById('zone-toast-banner');
    if (!toast) {
        toast = document.createElement('div');
        toast.id = 'zone-toast-banner';
        toast.style.cssText = 'position: fixed; top: 20px; right: 20px; z-index: 9999; background: #1e293b; border: 1px solid #334155; border-radius: 10px; padding: 13px 18px; font-size: 14px; font-weight: 600; color: #f8fafc; box-shadow: 0 10px 25px rgba(0,0,0,0.35); display: flex; align-items: center; gap: 10px; transition: opacity 0.2s ease;';
        document.body.appendChild(toast);
    }
    const isErr = type === 'error';
    const iconColor = isErr ? '#B91C1C' : '#047857';
    const iconSvg = isErr
        ? `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="${iconColor}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>`
        : `<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="${iconColor}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>`;

    toast.innerHTML = `${iconSvg}<span>${message}</span>`;
    toast.style.opacity = '1';
    toast.style.display = 'flex';
    clearTimeout(toast._hideTimer);
    toast._hideTimer = setTimeout(() => {
        toast.style.opacity = '0';
        setTimeout(() => { toast.style.display = 'none'; }, 200);
    }, 3200);
}

function showZoneConfirm(message, onConfirm) {
    let overlay = document.getElementById('zone-confirm-modal');
    if (!overlay) {
        overlay = document.createElement('div');
        overlay.id = 'zone-confirm-modal';
        overlay.style.cssText = 'position: fixed; inset: 0; z-index: 10000; background: rgba(0, 0, 0, 0.65); display: flex; align-items: center; justify-content: center; padding: 16px;';
        overlay.innerHTML = `
            <div class="bg-slate-900 border border-slate-700 rounded shadow-2xl max-w-sm w-full overflow-hidden text-slate-100">
                <div class="p-5 border-b border-slate-700">
                    <div class="text-base font-bold text-white mb-1.5">Xác nhận thao tác</div>
                    <div id="zone-confirm-msg" class="text-sm text-slate-300 leading-relaxed"></div>
                </div>
                <div class="px-5 py-3 bg-slate-800/80 flex justify-end gap-2">
                    <button id="zone-confirm-cancel" class="px-4 py-1.5 rounded bg-slate-700 hover:bg-slate-600 text-slate-200 text-xs font-semibold transition">Hủy</button>
                    <button id="zone-confirm-ok" class="px-4 py-1.5 rounded bg-rose-600 hover:bg-rose-500 text-white text-xs font-semibold transition">Xác nhận</button>
                </div>
            </div>
        `;
        document.body.appendChild(overlay);
    }
    document.getElementById('zone-confirm-msg').textContent = message;
    overlay.style.display = 'flex';

    const close = () => { overlay.style.display = 'none'; };
    document.getElementById('zone-confirm-cancel').onclick = close;
    document.getElementById('zone-confirm-ok').onclick = () => {
        close();
        if (onConfirm) onConfirm();
    };
}

function _getTargetProductScope() {
    return zoneModalState.productId || 'ALL';
}

async function saveModalZonesToDB() {
    const camId = zoneModalState.camId;
    if (!camId) return;

    const validZones = {};
    for (const [k, pts] of Object.entries(zoneModalState.zones)) {
        if (Array.isArray(pts) && pts.length >= 3) {
            validZones[k] = pts;
        }
    }
    if (Object.keys(validZones).length === 0) {
        showZoneToast('Cần ít nhất 1 vùng có từ 3 điểm trở lên để lưu.', 'error');
        return;
    }

    const targetProductId = _getTargetProductScope();
    try {
        const res = await fetch(`/api/station/${camId}/zones`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ zones: validZones, product_id: targetProductId })
        });
        const data = await res.json();
        if (!res.ok) {
            showZoneToast(data.error || 'Lỗi khi lưu vùng.', 'error');
            return;
        }
        const scopeLabel = targetProductId === 'ALL' ? `cam ${camId}` : `mã ${targetProductId}`;
        showZoneToast(`Đã lưu ${data.saved_zones.length} vùng (${scopeLabel}) vào Database.`);
        closeZoneEditorModal();
    } catch (err) {
        console.error('Save zones error:', err);
        showZoneToast('Lỗi kết nối khi lưu vùng vào DB.', 'error');
    }
}

async function deleteModalZoneFromDB() {
    const camId = zoneModalState.camId;
    const zName = zoneModalState.activeZone;
    if (!camId || !zName) return;
    const targetProductId = _getTargetProductScope();
    showZoneConfirm(`Xóa vùng "${zName}" (${targetProductId}) khỏi Database của máy ${camId}?`, async () => {
        try {
            const res = await fetch(`/api/station/${camId}/zones/${encodeURIComponent(zName)}?product_id=${encodeURIComponent(targetProductId)}`, {
                method: 'DELETE'
            });
            if (res.ok) {
                delete zoneModalState.zones[zName];
                renderZoneModalCanvas();
                showZoneToast(`Đã xóa vùng "${zName}" khỏi Database.`);
            } else {
                showZoneToast('Không thể xóa vùng khỏi DB.', 'error');
            }
        } catch (err) {
            console.error('Delete zone error:', err);
            showZoneToast('Lỗi kết nối khi xóa vùng khỏi DB.', 'error');
        }
    });
}

function renderZoneModalCanvas() {
    const canvas = document.getElementById('zone-modal-canvas');
    const img = document.getElementById('zone-modal-img');
    if (!canvas || !img) return;

    const rect = img.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
        canvas.width = rect.width;
        canvas.height = rect.height;
    }
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, canvas.width, canvas.height);

    const ptCountEl = document.getElementById('zone-modal-pt-count');
    if (ptCountEl) {
        const activePts = zoneModalState.zones[zoneModalState.activeZone] || [];
        ptCountEl.textContent = `${activePts.length} điểm`;
    }

    for (const [zName, pts] of Object.entries(zoneModalState.zones)) {
        if (!Array.isArray(pts) || pts.length === 0) continue;
        const isActive = zName === zoneModalState.activeZone;
        const color = isActive ? '#10b981' : '#38bdf8';

        ctx.beginPath();
        pts.forEach((p, idx) => {
            const px = p[0] * canvas.width;
            const py = p[1] * canvas.height;
            if (idx === 0) ctx.moveTo(px, py);
            else ctx.lineTo(px, py);
        });
        if (pts.length >= 3) ctx.closePath();

        ctx.strokeStyle = color;
        ctx.lineWidth = isActive ? 2.5 : 1.5;
        ctx.stroke();

        if (pts.length >= 3) {
            ctx.fillStyle = isActive ? 'rgba(16, 185, 129, 0.25)' : 'rgba(56, 189, 248, 0.12)';
            ctx.fill();
        }

        pts.forEach((p) => {
            ctx.beginPath();
            ctx.arc(p[0] * canvas.width, p[1] * canvas.height, isActive ? 4 : 3, 0, Math.PI * 2);
            ctx.fillStyle = color;
            ctx.fill();
        });

        const labelX = pts[0][0] * canvas.width;
        const labelY = Math.max(14, pts[0][1] * canvas.height - 6);
        ctx.font = 'bold 12px sans-serif';
        ctx.fillStyle = color;
        ctx.fillText(zName, labelX, labelY);
    }
}

/* --- LOGIC TRANG CÀI ĐẶT LỊCH CHẠY MÁY (/settings) --- */
let settingsCameras = [];
let settingsSelectedDates = new Set();
let settingsCalYear = new Date().getFullYear();
let settingsCalMonth = new Date().getMonth();
let settingsRefreshTimer = null;

function _fmtDateStr(d) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
}

function _fmtDisplayDate(isoStr) {
    const [y, m, d] = isoStr.split('-');
    return `${d}/${m}/${y}`;
}

function renderCalendar() {
    const monthNames = [
        'Tháng 1', 'Tháng 2', 'Tháng 3', 'Tháng 4', 'Tháng 5', 'Tháng 6',
        'Tháng 7', 'Tháng 8', 'Tháng 9', 'Tháng 10', 'Tháng 11', 'Tháng 12'
    ];
    const labelEl = document.getElementById('calendar-month-label');
    const grid = document.getElementById('calendar-grid');
    if (!labelEl || !grid) return;

    labelEl.textContent = `${monthNames[settingsCalMonth]} / ${settingsCalYear}`;
    grid.innerHTML = '';

    const firstDay = new Date(settingsCalYear, settingsCalMonth, 1);
    const startOffset = (firstDay.getDay() + 6) % 7;
    const daysInMonth = new Date(settingsCalYear, settingsCalMonth + 1, 0).getDate();
    const todayStr = _fmtDateStr(new Date());

    for (let i = 0; i < startOffset; i++) {
        grid.appendChild(document.createElement('div'));
    }

    for (let day = 1; day <= daysInMonth; day++) {
        const dStr = `${settingsCalYear}-${String(settingsCalMonth + 1).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
        const isSelected = settingsSelectedDates.has(dStr);
        const isToday = dStr === todayStr;

        const btn = document.createElement('button');
        btn.type = 'button';
        btn.textContent = day;
        btn.className = `py-1.5 rounded text-xs font-medium transition-colors ${isSelected
            ? 'bg-blue-600 text-white font-bold shadow-sm'
            : isToday
                ? 'bg-blue-50 text-blue-700 border border-blue-300 hover:bg-blue-100'
                : 'text-slate-700 hover:bg-slate-200'
            }`;
        btn.onclick = () => toggleDate(dStr);
        grid.appendChild(btn);
    }

    renderSelectedChips();
}

function renderSelectedChips() {
    const container = document.getElementById('selected-dates-chips');
    if (!container) return;
    const sorted = Array.from(settingsSelectedDates).sort();
    if (sorted.length === 0) {
        container.innerHTML = '<span class="text-xs text-slate-400 italic">Chưa chọn ngày nào (nhấn vào ngày trên lịch để chọn)</span>';
        return;
    }
    container.innerHTML = sorted.map(d => `
        <span class="inline-flex items-center gap-1 px-2.5 py-1 rounded bg-blue-50 text-blue-700 border border-blue-200 text-xs font-medium">
            ${_fmtDisplayDate(d)}
            <button type="button" onclick="toggleDate('${d}')" class="hover:text-rose-600 font-bold ml-0.5">&times;</button>
        </span>
    `).join('');
}

function toggleDate(dStr) {
    if (settingsSelectedDates.has(dStr)) {
        settingsSelectedDates.delete(dStr);
    } else {
        settingsSelectedDates.add(dStr);
    }
    renderCalendar();
}

function quickSelectDate(offsetDays) {
    const d = new Date();
    d.setDate(d.getDate() + offsetDays);
    settingsSelectedDates.add(_fmtDateStr(d));
    settingsCalYear = d.getFullYear();
    settingsCalMonth = d.getMonth();
    renderCalendar();
}

function clearSelectedDates() {
    settingsSelectedDates.clear();
    renderCalendar();
}

function changeCalendarMonth(delta) {
    settingsCalMonth += delta;
    if (settingsCalMonth < 0) {
        settingsCalMonth = 11;
        settingsCalYear -= 1;
    } else if (settingsCalMonth > 11) {
        settingsCalMonth = 0;
        settingsCalYear += 1;
    }
    renderCalendar();
}

async function loadSettingsCameras() {
    const res = await fetch('/api/schedules/cameras');
    settingsCameras = await res.json();

    if (settingsCameras.length > 0) {
        selectCameraComboItem('select-camera', settingsCameras[0].id, _camLabel(settingsCameras[0]), false);
        await onCameraChanged();
    }
    selectCameraComboItem('filter-camera', '', 'Tất cả các máy', false);
}

function _camLabel(c) {
    return `${c.name || c.id}${c.is_active ? '' : ' (Chưa kích hoạt)'}`;
}

function openCameraCombo(targetId) {
    const dd = document.getElementById(`dropdown-${targetId}`);
    if (!dd) return;
    _renderCameraComboOptions(targetId, '');
    dd.classList.remove('hidden');
}

function toggleCameraCombo(targetId) {
    const dd = document.getElementById(`dropdown-${targetId}`);
    if (!dd) return;
    if (dd.classList.contains('hidden')) {
        openCameraCombo(targetId);
    } else {
        dd.classList.add('hidden');
    }
}

function filterCameraCombo(targetId) {
    const inputEl = document.getElementById(`input-${targetId}`);
    const dd = document.getElementById(`dropdown-${targetId}`);
    if (!inputEl || !dd) return;
    _renderCameraComboOptions(targetId, inputEl.value.trim().toLowerCase());
    dd.classList.remove('hidden');
}

function _renderCameraComboOptions(targetId, query) {
    const dd = document.getElementById(`dropdown-${targetId}`);
    if (!dd) return;
    const includeAll = targetId === 'filter-camera';
    const matched = settingsCameras.filter(c => {
        const text = `${c.name || ''} ${c.id || ''}`.toLowerCase();
        return !query || text.includes(query);
    });

    let html = '';
    if (includeAll && (!query || 'tất cả các máy'.includes(query))) {
        html += `<div onmousedown="selectCameraComboItem('${targetId}', '', 'Tất cả các máy', true)"
            class="px-3 py-1.5 cursor-pointer hover:bg-blue-50 text-slate-700 font-medium">Tất cả các máy</div>`;
    }
    html += matched.map(c => {
        const label = _camLabel(c).replace(/'/g, "\\'");
        return `<div onmousedown="selectCameraComboItem('${targetId}', '${c.id}', '${label}', true)"
            class="px-3 py-1.5 cursor-pointer hover:bg-blue-50 text-slate-700">${_camLabel(c)}</div>`;
    }).join('');

    dd.innerHTML = html || '<div class="px-3 py-2 text-slate-400">Không tìm thấy máy</div>';
}

function selectCameraComboItem(targetId, value, label, triggerChange = true) {
    const hiddenEl = document.getElementById(targetId);
    const inputEl = document.getElementById(`input-${targetId}`);
    const dd = document.getElementById(`dropdown-${targetId}`);
    if (hiddenEl) hiddenEl.value = value;
    if (inputEl) inputEl.value = label;
    if (dd) dd.classList.add('hidden');

    if (triggerChange) {
        if (targetId === 'select-camera') onCameraChanged();
        if (targetId === 'filter-camera') loadSchedules(true);
    }
}

document.addEventListener('click', (e) => {
    ['select-camera', 'filter-camera'].forEach(id => {
        const wrap = document.getElementById(`combo-${id}`);
        const dd = document.getElementById(`dropdown-${id}`);
        if (wrap && dd && !wrap.contains(e.target)) {
            dd.classList.add('hidden');
        }
    });
});

async function onCameraChanged(presetProductId = null) {
    const selCam = document.getElementById('select-camera');
    const selProd = document.getElementById('select-product');
    if (!selCam || !selProd) return;

    const camId = selCam.value;
    if (!camId) {
        selProd.innerHTML = '<option value="">-- Chọn máy trước --</option>';
        return;
    }

    selProd.innerHTML = '<option value="">Đang tải mã sản phẩm...</option>';
    const res = await fetch(`/api/station/${encodeURIComponent(camId)}/products`);
    const products = await res.json();

    if (!products || products.length === 0) {
        selProd.innerHTML = '<option value="">Máy này chưa có mã sản phẩm</option>';
        return;
    }
    selProd.innerHTML = products.map(p => `<option value="${p.id}">${p.name || p.id}</option>`).join('');
    if (presetProductId) {
        selProd.value = presetProductId;
    }
}

function _showSettingsFeedback(msg, isError = true) {
    const box = document.getElementById('form-feedback');
    if (!box) return;
    box.textContent = msg;
    box.className = `rounded px-3.5 py-2.5 text-sm font-medium ${isError ? 'bg-rose-50 text-rose-700 border border-rose-200' : 'bg-emerald-50 text-emerald-700 border border-emerald-200'
        }`;
    box.classList.remove('hidden');
}

function _hideSettingsFeedback() {
    const box = document.getElementById('form-feedback');
    if (box) box.classList.add('hidden');
}

function _expandDateRange(startDateStr, endDateStr, startTime, endTime) {
    if (!startDateStr) return [];
    const endStr = endDateStr;
    const dStart = new Date(startDateStr + 'T00:00:00');
    const dEnd = new Date(endStr + 'T00:00:00');
    if (isNaN(dStart.getTime()) || isNaN(dEnd.getTime()) || dEnd < dStart) return [];

    // Overnight 1-day shift (e.g. 16:00 -> 00:00 next day)
    if (startTime && endTime && startTime > endTime) {
        const diffDays = Math.round((dEnd - dStart) / 86400000);
        if (diffDays === 1) return [startDateStr];
    }

    const dates = [];
    const cur = new Date(dStart);
    while (cur <= dEnd && dates.length < 366) {
        dates.push(_fmtDateStr(cur));
        cur.setDate(cur.getDate() + 1);
    }
    return dates;
}

async function saveSchedule() {
    _hideSettingsFeedback();
    const startDate = document.getElementById('input-start-date').value;
    const endDate = document.getElementById('input-end-date').value;
    const startTime = document.getElementById('input-start-time').value;
    const endTime = document.getElementById('input-end-time').value;

    if (!startDate) {
        _showSettingsFeedback('Vui lòng chọn ngày bắt đầu.', true);
        return;
    }
    if (endDate < startDate) {
        _showSettingsFeedback('Ngày kết thúc không được nhỏ hơn ngày bắt đầu.', true);
        return;
    }

    const dates = _expandDateRange(startDate, endDate, startTime, endTime);
    const payload = {
        camera_id: document.getElementById('select-camera').value,
        product_id: document.getElementById('select-product').value,
        dates: dates,
        start_time: startTime,
        end_time: endTime,
        auto_stop_on_end: document.getElementById('checkbox-auto-stop').checked,
        enabled: true
    };

    const res = await fetch('/api/schedules', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
        const errMsg = data.error || 'Không thể lưu lịch.';
        _showSettingsFeedback(errMsg, true);
        if (typeof showToast === 'function') showToast('Lỗi', errMsg, 'danger');
        return;
    }

    _showSettingsFeedback('Đã thêm lịch chạy mới!', false);
    if (typeof showToast === 'function') showToast('Thành công', 'Đã thêm lịch chạy mới.', 'success');
    resetForm(false);
    await loadSchedules();
}

function resetForm(clearMsg = true) {
    const todayStr = _fmtDateStr(new Date());
    const sdEl = document.getElementById('input-start-date');
    const edEl = document.getElementById('input-end-date');
    if (sdEl) sdEl.value = todayStr;
    if (edEl) edEl.value = todayStr;
    const stEl = document.getElementById('input-start-time');
    const etEl = document.getElementById('input-end-time');
    if (stEl) stEl.value = '08:00';
    if (etEl) etEl.value = '17:00';
    const cbEl = document.getElementById('checkbox-auto-stop');
    if (cbEl) cbEl.checked = true;
    if (clearMsg) _hideSettingsFeedback();
}

async function onEditModalCameraChanged(presetProductId = null) {
    const camId = document.getElementById('edit-modal-camera').value;
    const selProd = document.getElementById('edit-modal-product');
    if (!camId || !selProd) return;
    selProd.innerHTML = '<option value="">Đang tải...</option>';
    const res = await fetch(`/api/station/${encodeURIComponent(camId)}/products`);
    const products = await res.json();
    selProd.innerHTML = (products || []).map(p => `<option value="${p.id}">${p.name || p.id}</option>`).join('');
    if (presetProductId) selProd.value = presetProductId;
}

async function editSchedule(sched) {
    const modal = document.getElementById('edit-schedule-modal');
    if (!modal) return;
    const fb = document.getElementById('edit-modal-feedback');
    if (fb) fb.classList.add('hidden');

    document.getElementById('edit-modal-id').value = sched.id;
    const camSel = document.getElementById('edit-modal-camera');
    camSel.innerHTML = settingsCameras.map(c => {
        const tag = c.is_active ? '' : ' (Chưa kích hoạt)';
        return `<option value="${c.id}">${c.name || c.id}${tag}</option>`;
    }).join('');
    camSel.value = sched.camera_id;
    await onEditModalCameraChanged(sched.product_id);

    const sortedDates = (sched.dates || []).slice().sort();
    const sDate = sortedDates[0] || _fmtDateStr(new Date());
    let eDate = sortedDates[sortedDates.length - 1] || sDate;
    if (sched.start_time && sched.end_time && sched.start_time > sched.end_time && sortedDates.length === 1) {
        const dObj = new Date(sDate + 'T00:00:00');
        dObj.setDate(dObj.getDate() + 1);
        eDate = _fmtDateStr(dObj);
    }
    document.getElementById('edit-modal-start-date').value = sDate;
    document.getElementById('edit-modal-end-date').value = eDate;
    document.getElementById('edit-modal-start-time').value = sched.start_time;
    document.getElementById('edit-modal-end-time').value = sched.end_time;
    document.getElementById('edit-modal-auto-stop').checked = sched.auto_stop_on_end !== false;

    modal.classList.remove('hidden');
}

function closeEditScheduleModal() {
    const modal = document.getElementById('edit-schedule-modal');
    if (modal) modal.classList.add('hidden');
}

async function submitEditScheduleModal() {
    const id = document.getElementById('edit-modal-id').value;
    const startDate = document.getElementById('edit-modal-start-date').value;
    const endDate = document.getElementById('edit-modal-end-date').value;
    const startTime = document.getElementById('edit-modal-start-time').value;
    const endTime = document.getElementById('edit-modal-end-time').value;
    const fb = document.getElementById('edit-modal-feedback');

    if (!startDate || endDate < startDate) {
        fb.textContent = 'Ngày kết thúc không hợp lệ.';
        fb.classList.remove('hidden');
        return;
    }

    const dates = _expandDateRange(startDate, endDate, startTime, endTime);
    const res = await fetch(`/api/schedules/${encodeURIComponent(id)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            camera_id: document.getElementById('edit-modal-camera').value,
            product_id: document.getElementById('edit-modal-product').value,
            dates,
            start_time: startTime,
            end_time: endTime,
            auto_stop_on_end: document.getElementById('edit-modal-auto-stop').checked
        })
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
        const errMsg = data.error || 'Không thể cập nhật lịch.';
        fb.textContent = errMsg;
        fb.classList.remove('hidden');
        if (typeof showToast === 'function') showToast('Lỗi', errMsg, 'danger');
        return;
    }

    closeEditScheduleModal();
    _showSettingsFeedback('Đã cập nhật lịch chạy!', false);
    showToast('Thành công', 'Đã cập nhật lịch chạy.', 'success');
    await loadSchedules();
}

async function toggleScheduleEnabled(sched) {
    const res = await fetch(`/api/schedules/${encodeURIComponent(sched.id)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ enabled: !sched.enabled })
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
        const errMsg = data.error || 'Không thể bật lịch do trùng khung giờ với lịch khác.';
        _showSettingsFeedback(errMsg, true);
        showToast('Lỗi', errMsg, 'danger');
        return;
    }
    showToast('Thành công', sched.enabled ? 'Đã tạm tắt lịch chạy.' : 'Đã bật lại lịch chạy.', 'success');
    await loadSchedules();
}

function removeSchedule(id) {
    const modal = document.getElementById('delete-schedule-modal');
    if (!modal) return;
    document.getElementById('delete-modal-id').value = id;
    modal.classList.remove('hidden');
}

function closeDeleteScheduleModal() {
    const modal = document.getElementById('delete-schedule-modal');
    if (modal) modal.classList.add('hidden');
}

async function confirmDeleteSchedule() {
    const id = document.getElementById('delete-modal-id').value;
    if (!id) return;
    const res = await fetch(`/api/schedules/${encodeURIComponent(id)}`, { method: 'DELETE' });
    closeDeleteScheduleModal();
    if (res.ok) {
        _showSettingsFeedback('Đã xóa lịch chạy.', false);
        showToast('Thành công', 'Đã xóa lịch chạy.', 'success');
        await loadSchedules();
    } else {
        showToast('Lỗi', 'Không thể xóa lịch chạy.', 'danger');
    }
}

let settingsSchedulesAll = [];
let settingsCurrentPage = 1;
const SETTINGS_PAGE_SIZE = 6;

async function loadSchedules(resetPage = false) {
    const filterEl = document.getElementById('filter-camera');
    const container = document.getElementById('schedules-list');
    if (!filterEl || !container) return;

    if (resetPage) settingsCurrentPage = 1;

    const camFilter = filterEl.value;
    const url = camFilter ? `/api/schedules?camera_id=${encodeURIComponent(camFilter)}` : '/api/schedules';
    const res = await fetch(url);
    settingsSchedulesAll = await res.json();
    renderSchedulesPage();
}

function changeSchedulesPage(delta) {
    const totalPages = Math.max(1, Math.ceil(settingsSchedulesAll.length / SETTINGS_PAGE_SIZE));
    settingsCurrentPage = Math.min(totalPages, Math.max(1, settingsCurrentPage + delta));
    renderSchedulesPage();
}

function renderSchedulesPage() {
    const container = document.getElementById('schedules-list');
    const pagEl = document.getElementById('schedules-pagination');
    if (!container) return;

    const items = settingsSchedulesAll || [];
    if (items.length === 0) {
        container.innerHTML = '<div class="text-center text-slate-400 py-12 text-sm">Chưa có lịch chạy nào được cài đặt.</div>';
        if (pagEl) pagEl.classList.add('hidden');
        return;
    }

    const totalPages = Math.max(1, Math.ceil(items.length / SETTINGS_PAGE_SIZE));
    if (settingsCurrentPage > totalPages) settingsCurrentPage = totalPages;
    const startIdx = (settingsCurrentPage - 1) * SETTINGS_PAGE_SIZE;
    const pageItems = items.slice(startIdx, startIdx + SETTINGS_PAGE_SIZE);

    const camNameMap = {};
    settingsCameras.forEach(c => { camNameMap[c.id] = c.name || c.id; });

    container.innerHTML = pageItems.map(s => {
        const camLabel = camNameMap[s.camera_id] || s.camera_id;
        const dateBadges = (s.dates || []).map(d =>
            `<span class="px-1.5 py-0.5 rounded bg-slate-100 text-slate-700 text-xs">${_fmtDisplayDate(d)}</span>`
        ).join('');

        let statusBadge = '';
        if (!s.enabled) {
            statusBadge = '<span class="px-2 py-0.5 rounded bg-slate-100 text-slate-500 text-xs font-semibold">Đang tắt</span>';
        } else if (s.is_active_now) {
            statusBadge = '<span class="px-2 py-0.5 rounded bg-emerald-100 text-emerald-700 text-xs font-semibold">Đang chạy</span>';
        } else {
            statusBadge = '<span class="px-2 py-0.5 rounded bg-blue-100 text-blue-700 text-xs font-semibold">Đã lên lịch</span>';
        }

        const schedJson = JSON.stringify(s).replace(/'/g, "&#39;").replace(/"/g, "&quot;");

        return `
            <div class="px-3 py-2.5 rounded border ${s.is_active_now ? 'border-emerald-300 bg-emerald-50/30' : 'border-slate-200 bg-white'} flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                <div class="space-y-1 min-w-0">
                    <div class="flex flex-wrap items-center gap-1.5">
                        <span class="font-bold text-slate-800 text-xs">${camLabel}</span>
                        <span class="text-slate-300">&bull;</span>
                        <span class="px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 font-semibold text-xs">${s.product_id}</span>
                        <span class="text-slate-300">&bull;</span>
                        <span class="font-semibold text-slate-700 text-xs">${s.start_time} – ${s.end_time}</span>
                        ${statusBadge}
                    </div>
                    <div class="flex flex-wrap items-center gap-1">${dateBadges}</div>
                </div>
                <div class="flex items-center gap-1.5 self-end sm:self-center shrink-0">
                    <button type="button" onclick='toggleScheduleEnabled(${schedJson})'
                        class="px-2.5 py-1 rounded text-xs font-medium border ${s.enabled ? 'border-amber-200 text-amber-700 bg-amber-50 hover:bg-amber-100' : 'border-emerald-200 text-emerald-700 bg-emerald-50 hover:bg-emerald-100'}">
                        ${s.enabled ? 'Tạm tắt' : 'Bật lại'}
                    </button>
                    <button type="button" onclick='editSchedule(${schedJson})'
                        class="px-2.5 py-1 rounded text-xs font-medium border border-slate-200 text-slate-700 hover:bg-slate-100">
                        Sửa
                    </button>
                    <button type="button" onclick="removeSchedule('${s.id}')"
                        class="px-2.5 py-1 rounded text-xs font-medium border border-rose-200 text-rose-600 hover:bg-rose-50">
                        Xóa
                    </button>
                </div>
            </div>
        `;
    }).join('');

    if (pagEl) {
        if (totalPages <= 1) {
            pagEl.classList.add('hidden');
        } else {
            pagEl.classList.remove('hidden');
            pagEl.innerHTML = `
                <span>Hiển thị ${startIdx + 1}–${Math.min(startIdx + SETTINGS_PAGE_SIZE, items.length)} / ${items.length} lịch</span>
                <div class="flex items-center gap-1.5">
                    <button type="button" onclick="changeSchedulesPage(-1)" ${settingsCurrentPage <= 1 ? 'disabled' : ''}
                        class="px-2.5 py-1 rounded border border-slate-200 hover:bg-slate-100 disabled:opacity-40 disabled:cursor-not-allowed">Trước</button>
                    <span class="px-2 font-semibold">Trang ${settingsCurrentPage}/${totalPages}</span>
                    <button type="button" onclick="changeSchedulesPage(1)" ${settingsCurrentPage >= totalPages ? 'disabled' : ''}
                        class="px-2.5 py-1 rounded border border-slate-200 hover:bg-slate-100 disabled:opacity-40 disabled:cursor-not-allowed">Sau</button>
                </div>
            `;
        }
    }
}

function filterCameraDropdown(inputId, selectId, triggerChange = false, includeAll = false) {
    const q = (document.getElementById(inputId)?.value || '').trim().toLowerCase();
    const sel = document.getElementById(selectId);
    if (!sel) return;

    const matched = settingsCameras.filter(c => {
        const label = `${c.name || ''} ${c.id || ''}`.toLowerCase();
        return !q || label.includes(q);
    });

    const opts = matched.map(c => {
        const tag = c.is_active ? '' : ' (Chưa kích hoạt)';
        return `<option value="${c.id}">${c.name || c.id}${tag}</option>`;
    }).join('');

    sel.innerHTML = (includeAll ? '<option value="">Tất cả các máy</option>' : '') +
        (opts || '<option value="">-- Không tìm thấy máy --</option>');

    if (matched.length > 0 && q) {
        sel.value = matched[0].id;
    }
    if (triggerChange && typeof sel.onchange === 'function') {
        sel.onchange();
    }
}

async function initSettingsPage() {
    if (settingsRefreshTimer) {
        clearInterval(settingsRefreshTimer);
        settingsRefreshTimer = null;
    }
    resetForm(true);
    await loadSettingsCameras();
    await loadSchedules(true);
    settingsRefreshTimer = setInterval(() => {
        if (document.getElementById('settings-container')) {
            loadSchedules();
        } else if (settingsRefreshTimer) {
            clearInterval(settingsRefreshTimer);
            settingsRefreshTimer = null;
        }
    }, 15000);
}

let excelPreviewValidItems = [];

function openExcelImportModal() {
    const modal = document.getElementById('excel-import-modal');
    if (!modal) return;
    excelPreviewValidItems = [];
    const fileInput = document.getElementById('modal-schedule-file');
    if (fileInput) fileInput.value = '';
    const feedback = document.getElementById('modal-import-feedback');
    if (feedback) feedback.classList.add('hidden');
    const tbody = document.getElementById('excel-preview-tbody');
    if (tbody) {
        tbody.innerHTML = '<tr><td colspan="7" class="px-4 py-10 text-center text-slate-400">Vui lòng chọn file Excel (.xlsx) hoặc CSV để hiển thị thông tin.</td></tr>';
    }
    const summary = document.getElementById('excel-preview-summary');
    if (summary) summary.textContent = 'Chưa có dữ liệu';
    const confirmBtn = document.getElementById('btn-confirm-excel-import');
    if (confirmBtn) confirmBtn.disabled = true;
    modal.classList.remove('hidden');
}

function closeExcelImportModal() {
    const modal = document.getElementById('excel-import-modal');
    if (modal) modal.classList.add('hidden');
}

async function previewExcelScheduleFile() {
    const fileInput = document.getElementById('modal-schedule-file');
    const feedback = document.getElementById('modal-import-feedback');
    const tbody = document.getElementById('excel-preview-tbody');
    const summary = document.getElementById('excel-preview-summary');
    const confirmBtn = document.getElementById('btn-confirm-excel-import');
    if (!fileInput || !fileInput.files || fileInput.files.length === 0) return;

    excelPreviewValidItems = [];
    confirmBtn.disabled = true;
    feedback.classList.add('hidden');
    tbody.innerHTML = '<tr><td colspan="7" class="px-4 py-8 text-center text-slate-500">Đang đọc file...</td></tr>';

    const formData = new FormData();
    formData.append('file', fileInput.files[0]);

    const res = await fetch('/api/schedules/preview', { method: 'POST', body: formData });
    const data = await res.json();

    if (!res.ok || !data.success) {
        feedback.textContent = data.error || 'Không đọc được file.';
        feedback.className = 'rounded px-4 py-2.5 text-xs font-medium bg-rose-50 text-rose-700 border border-rose-200';
        feedback.classList.remove('hidden');
        tbody.innerHTML = '<tr><td colspan="7" class="px-4 py-8 text-center text-rose-500">Không có dữ liệu hợp lệ.</td></tr>';
        summary.textContent = 'Lỗi đọc file';
        return;
    }

    const rows = data.rows || [];
    excelPreviewValidItems = rows.filter(r => r.valid);

    const camNameMap = {};
    settingsCameras.forEach(c => { camNameMap[c.id] = c.name || c.id; });

    tbody.innerHTML = rows.map(r => {
        const camLabel = camNameMap[r.camera_id] ? `${camNameMap[r.camera_id]} (${r.camera_id})` : (r.camera_id || '-');
        const dateStartText = (r.dates || []).map(d => (d.includes('-') && d.split('-').length === 3) ? _fmtDisplayDate(d) : d).join(', ') || '-';
        let dateEndText = dateStartText;
        if (r.start_time && r.end_time && r.start_time > r.end_time && (r.dates || []).length === 1 && r.dates[0].includes('-')) {
            const dObj = new Date(r.dates[0] + 'T00:00:00');
            dObj.setDate(dObj.getDate() + 1);
            dateEndText = _fmtDisplayDate(_fmtDateStr(dObj));
        }
        const statusHtml = r.valid
            ? '<span class="px-2 py-0.5 rounded bg-emerald-100 text-emerald-700 font-semibold">Hợp lệ</span>'
            : `<span class="px-2 py-0.5 rounded bg-rose-100 text-rose-700 font-semibold" title="${r.error}">${r.error}</span>`;

        return `
            <tr class="${r.valid ? '' : 'bg-rose-50/40'}">
                <td class="px-3 py-2 text-slate-500">${r.row}</td>
                <td class="px-3 py-2 font-semibold text-slate-800">${camLabel}</td>
                <td class="px-3 py-2 font-medium text-indigo-700">${r.product_id || '-'}</td>
                <td class="px-3 py-2 text-slate-700">${dateStartText}</td>
                <td class="px-3 py-2 text-slate-700">${dateEndText}</td>
                <td class="px-3 py-2 font-mono text-slate-700">${r.start_time || '-'}</td>
                <td class="px-3 py-2 font-mono text-slate-700">${r.end_time || '-'}</td>
                <td class="px-3 py-2">${statusHtml}</td>
            </tr>
        `;
    }).join('');

    summary.textContent = `Tổng ${rows.length} dòng: ${data.valid_count} hợp lệ, ${data.error_count} lỗi/trùng giờ.`;
    confirmBtn.disabled = excelPreviewValidItems.length === 0;
    confirmBtn.textContent = `Xác nhận lưu (${excelPreviewValidItems.length} lịch)`;
}

async function confirmExcelImport() {
    if (excelPreviewValidItems.length === 0) return;
    const autoStopEl = document.getElementById('modal-checkbox-auto-stop');
    const feedback = document.getElementById('modal-import-feedback');
    const confirmBtn = document.getElementById('btn-confirm-excel-import');
    confirmBtn.disabled = true;

    const res = await fetch('/api/schedules/import', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            items: excelPreviewValidItems,
            auto_stop_on_end: autoStopEl ? autoStopEl.checked : true
        })
    });
    const data = await res.json();
    if (!res.ok || !data.success) {
        const errMsg = data.error || 'Không thể lưu danh sách lịch.';
        feedback.textContent = errMsg;
        feedback.className = 'rounded px-4 py-2.5 text-xs font-medium bg-rose-50 text-rose-700 border border-rose-200';
        feedback.classList.remove('hidden');
        showToast('Lỗi', errMsg, 'danger');
        confirmBtn.disabled = false;
        return;
    }

    closeExcelImportModal();
    _showSettingsFeedback(`Đã lưu thành công ${data.imported_count} lịch từ file Excel/CSV!`, false);
    showToast('Thành công', `Đã lưu ${data.imported_count} lịch từ Excel/CSV.`, 'success');
    await loadSchedules();
}

/* ============================================================
 * LIVE GRID: XEM TẤT CẢ CAMERA (12 CAMERA / TRANG)
 * ============================================================ */
let isLiveGridActive = false;
const LG_PER_PAGE = 12;
const LG_STORAGE_PAGE = 'sop.lg.page';
let _lgCells = [];
let _lgCurrentPage = 1;
let _lgStatsRefreshTimer = null;
const _lgViolationFlashUntil = new Map();

function getLiveGridEls() {
    return {
        view: document.getElementById('live-grid-view'),
        sidebar: document.getElementById('live-grid-sidebar'),
        main: document.getElementById('live-grid-main'),
        container: document.getElementById('live-grid-container'),
        prevBtn: document.getElementById('lg-prev'),
        nextBtn: document.getElementById('lg-next'),
        pageInfo: document.getElementById('live-grid-page-info'),
    };
}

function renderLiveGridCells(cameras) {
    const container = document.getElementById('live-grid-container');
    if (!container) return;

    if (!Array.isArray(cameras) || cameras.length === 0) {
        container.innerHTML = '<div class="col-span-full text-center py-16 text-slate-400 text-xs font-semibold uppercase tracking-widest">Không có camera nào được cấu hình</div>';
        _lgCells = [];
        return;
    }

    container.innerHTML = cameras.map(cam => {
        const isOff = cam.monitoring_enabled === false;
        const initStatusText = isOff ? 'ĐÃ TẮT' : 'AN TOÀN';
        const initDotClass = isOff ? 'bg-slate-400' : 'bg-emerald-400';
        const fallbackImg = cam.illustration || '';

        return `
            <div class="live-grid-cell relative bg-black cursor-pointer overflow-hidden group rounded-lg shadow-sm border border-slate-200"
                 style="aspect-ratio: 16 / 9;"
                 data-cam-id="${cam.id}" data-cam-name="${cam.name || cam.id}"
                 onclick="openStationFromLiveGrid('${cam.id}')">
                <div class="relative w-full h-full bg-black flex items-center justify-center overflow-hidden">
                    <img id="grid-feed-${cam.id}" src="${fallbackImg}"
                         class="w-full h-full object-cover transition-transform duration-700 group-hover:scale-[1.04]"
                         alt="${cam.name || cam.id}" />

                    <div id="grid-loading-${cam.id}" class="absolute inset-0 bg-slate-900/45 flex items-center justify-center pointer-events-none z-10">
                        <span class="px-2.5 py-1 rounded-full bg-black/60 border border-white/15 text-[9px] font-semibold text-white/80 uppercase tracking-widest">
                            Đang kết nối...
                        </span>
                    </div>

                    <div class="absolute top-1.5 left-1.5 z-20 max-w-[calc(100%-0.75rem)]">
                        <div class="px-1.5 py-0.5 bg-black/60 backdrop-blur-md border border-white/15 rounded flex items-center gap-1.5 shadow-md">
                            <span id="grid-live-indicator-${cam.id}" class="h-1.5 w-1.5 rounded-full ${initDotClass} flex-shrink-0"></span>
                            <span class="text-[9px] font-semibold text-white uppercase tracking-tight truncate">${cam.name || cam.id}</span>
                        </div>
                    </div>

                    <div class="absolute bottom-1.5 right-1.5 z-20">
                        <span id="grid-live-status-${cam.id}" class="px-2 py-0.5 bg-black/60 backdrop-blur-md border border-white/15 rounded-full text-[8px] font-semibold text-white uppercase tracking-widest shadow-md transition-all">
                            ${initStatusText}
                        </span>
                    </div>
                </div>
            </div>
        `;
    }).join('');

    _lgCells = Array.from(container.querySelectorAll('.live-grid-cell'));
}

async function showLiveGrid() {
    const els = getLiveGridEls();
    if (!els.view) return;

    if (_lgCells.length === 0) {
        try {
            const cameras = Array.isArray(window._cachedCameras) && window._cachedCameras.length > 0
                ? window._cachedCameras
                : await (await fetch('/api/cameras')).json();
            window._cachedCameras = cameras;
            renderLiveGridCells(cameras);
            initLiveGridPagination();
        } catch (err) {
            console.error("Failed to load cameras for live grid:", err);
        }
    }

    isLiveGridActive = true;
    els.view.classList.remove('hidden');

    const mainSidebar = document.getElementById('main-sidebar');
    const mainHeader = document.getElementById('main-header');
    if (mainSidebar) mainSidebar.classList.add('hidden');
    if (mainHeader) mainHeader.classList.add('hidden');

    const picker = document.getElementById('live-grid-date-picker');
    if (picker) {
        const now = new Date();
        const localDate = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
        picker.value = localDate;
        updateLiveGridStats();
    }

    _lgCurrentPage = 1;
    try { localStorage.setItem(LG_STORAGE_PAGE, '1'); } catch (e) { }
    requestAnimationFrame(() => {
        renderLiveGridPage();
    });
}

function closeLiveGrid(silent = false) {
    isLiveGridActive = false;
    const view = document.getElementById('live-grid-view');
    if (view) view.classList.add('hidden');

    if (!silent) {
        const mainSidebar = document.getElementById('main-sidebar');
        const mainHeader = document.getElementById('main-header');
        if (mainSidebar) mainSidebar.classList.remove('hidden');
        if (mainHeader) mainHeader.classList.remove('hidden');
    }

    if (socket) {
        socket.emit('view_all_cameras', { enabled: false });
    }
}

function toggleLiveGridSidebar() {
    const sidebar = document.getElementById('live-grid-sidebar');
    if (sidebar) {
        sidebar.classList.toggle('lg-collapsed');
    }
}

function openStationFromLiveGrid(cameraId) {
    closeLiveGrid(false);
    window.location.href = `/station/${cameraId}`;
}

async function updateLiveGridStats() {
    const picker = document.getElementById('live-grid-date-picker');
    const listContainer = document.getElementById('machine-ranking-container');
    if (!picker || !listContainer) return;

    const date = picker.value;
    try {
        const res = await fetch(`/api/machine_stats?date=${encodeURIComponent(date)}`);
        const data = await res.json();

        const totalEl = document.getElementById('live-grid-total-errors');
        if (totalEl) totalEl.innerText = data.total_today ?? 0;

        const machines = Array.isArray(data.machines) ? data.machines : [];
        if (machines.length === 0) {
            listContainer.innerHTML = '<p class="text-slate-400 text-[9px] text-center py-12 uppercase font-semibold tracking-widest italic">Không có dữ liệu vi phạm</p>';
            return;
        }

        const maxCount = Math.max(...machines.map(m => m.count || 0)) || 1;
        listContainer.innerHTML = machines.map(m => {
            const count = m.count || 0;
            const percentage = (count / maxCount) * 100;
            const isZero = count === 0;
            return `
                <div onclick="openStationFromLiveGrid('${m.id}')"
                     class="bg-white p-2.5 rounded-xl border border-slate-100 hover:border-primary/30 hover:shadow-md transition-all cursor-pointer group">
                    <div class="flex items-center justify-between gap-2 mb-1.5">
                        <span class="text-[10px] font-medium text-slate-800 uppercase tracking-tight truncate flex-1 group-hover:text-primary transition-colors">${m.name}</span>
                        <span class="text-[11px] font-bold ${isZero ? 'text-slate-300' : 'text-red-500'} flex-shrink-0">${count}</span>
                    </div>
                    <div class="h-1 w-full bg-slate-100 rounded-full overflow-hidden">
                        <div class="h-full ${isZero ? 'bg-slate-200' : 'bg-gradient-to-r from-primary to-indigo-500'} transition-all duration-700 rounded-full" style="width: ${percentage}%"></div>
                    </div>
                </div>
            `;
        }).join('');
    } catch (e) {
        console.error("Error updating live grid stats:", e);
    }
}

function renderLiveGridPage() {
    const els = getLiveGridEls();
    if (!els.container) return;

    _lgCells = Array.from(els.container.querySelectorAll('.live-grid-cell'));
    const total = _lgCells.length;
    const totalPages = Math.max(1, Math.ceil(total / LG_PER_PAGE));
    if (_lgCurrentPage > totalPages) _lgCurrentPage = totalPages;
    if (_lgCurrentPage < 1) _lgCurrentPage = 1;

    const start = (_lgCurrentPage - 1) * LG_PER_PAGE;
    const end = start + LG_PER_PAGE;
    const visibleCamIds = [];

    _lgCells.forEach((cell, idx) => {
        if (idx >= start && idx < end) {
            cell.style.display = '';
            if (cell.dataset.camId) visibleCamIds.push(cell.dataset.camId);
        } else {
            cell.style.display = 'none';
        }
    });

    if (els.pageInfo) {
        const showFrom = total === 0 ? 0 : start + 1;
        const showTo = Math.min(end, total);
        els.pageInfo.textContent = total === 0
            ? 'Không có camera'
            : `Trang ${_lgCurrentPage}/${totalPages} • ${showFrom}–${showTo} / ${total}`;
    }

    if (els.prevBtn) els.prevBtn.disabled = _lgCurrentPage <= 1;
    if (els.nextBtn) els.nextBtn.disabled = _lgCurrentPage >= totalPages;

    try { localStorage.setItem(LG_STORAGE_PAGE, String(_lgCurrentPage)); } catch (e) { }

    if (isLiveGridActive && socket) {
        socket.emit('view_all_cameras', { enabled: true, camera_ids: visibleCamIds });
    }
}

function initLiveGridPagination() {
    const els = getLiveGridEls();
    if (!els.container) return;

    _lgCells = Array.from(els.container.querySelectorAll('.live-grid-cell'));
    _lgCurrentPage = parseInt(localStorage.getItem(LG_STORAGE_PAGE) || '1', 10) || 1;

    if (els.prevBtn && !els.prevBtn.dataset.lgBound) {
        els.prevBtn.dataset.lgBound = '1';
        els.prevBtn.addEventListener('click', () => {
            if (_lgCurrentPage > 1) {
                _lgCurrentPage--;
                renderLiveGridPage();
            }
        });
    }
    if (els.nextBtn && !els.nextBtn.dataset.lgBound) {
        els.nextBtn.dataset.lgBound = '1';
        els.nextBtn.addEventListener('click', () => {
            const totalPages = Math.ceil(_lgCells.length / LG_PER_PAGE);
            if (_lgCurrentPage < totalPages) {
                _lgCurrentPage++;
                renderLiveGridPage();
            }
        });
    }

    renderLiveGridPage();
}

function updateLiveGridCellStatus(cameraId, data) {
    const statusEl = document.getElementById(`grid-live-status-${cameraId}`);
    const indicatorEl = document.getElementById(`grid-live-indicator-${cameraId}`);
    if (!statusEl && !indicatorEl) return;

    // Giữ hiệu ứng VI PHẠM trong 4 giây khi vừa xảy ra lỗi
    const flashUntil = _lgViolationFlashUntil.get(cameraId) || 0;
    if (Date.now() < flashUntil) return;

    const isOff = data.status_msg === 'Đã tắt giám sát';
    const isStopped = !!data.is_machine_stopped;
    const isViolation = data.sop_status === 'violation';

    if (isOff) {
        if (statusEl) {
            statusEl.innerText = 'ĐÃ TẮT';
            statusEl.className = 'px-2 py-0.5 bg-slate-800/75 backdrop-blur-md border border-white/15 rounded-full text-[8px] font-semibold text-slate-300 uppercase tracking-widest shadow-md transition-all';
        }
        if (indicatorEl) indicatorEl.className = 'h-1.5 w-1.5 rounded-full bg-slate-400 flex-shrink-0';
    } else if (isViolation) {
        if (statusEl) {
            statusEl.innerText = 'VI PHẠM';
            statusEl.className = 'px-2 py-0.5 bg-red-600/80 backdrop-blur-md border border-red-400/60 rounded-full text-[8px] font-semibold text-white uppercase tracking-widest shadow-md animate-pulse transition-all';
        }
        if (indicatorEl) indicatorEl.className = 'h-1.5 w-1.5 rounded-full bg-red-500 animate-pulse flex-shrink-0';
    } else if (isStopped) {
        if (statusEl) {
            statusEl.innerText = 'DỪNG MÁY';
            statusEl.className = 'px-2 py-0.5 bg-orange-600/80 backdrop-blur-md border border-orange-300/60 rounded-full text-[8px] font-semibold text-white uppercase tracking-widest shadow-md animate-pulse transition-all';
        }
        if (indicatorEl) indicatorEl.className = 'h-1.5 w-1.5 rounded-full bg-orange-400 animate-pulse flex-shrink-0';
    } else {
        if (statusEl) {
            statusEl.innerText = 'AN TOÀN';
            statusEl.className = 'px-2 py-0.5 bg-black/60 backdrop-blur-md border border-white/15 rounded-full text-[8px] font-semibold text-white uppercase tracking-widest shadow-md transition-all';
        }
        if (indicatorEl) indicatorEl.className = 'h-1.5 w-1.5 rounded-full bg-emerald-400 flex-shrink-0';
    }
}

function updateLiveGridMonitoringBadge(cameraId, enabled) {
    updateLiveGridCellStatus(cameraId, {
        status_msg: enabled ? '' : 'Đã tắt giám sát',
        is_machine_stopped: false,
        sop_status: 'idle'
    });
}

function flashLiveGridViolation(cameraId) {
    _lgViolationFlashUntil.set(cameraId, Date.now() + 4000);
    const statusEl = document.getElementById(`grid-live-status-${cameraId}`);
    const indicatorEl = document.getElementById(`grid-live-indicator-${cameraId}`);
    if (statusEl) {
        statusEl.innerText = 'VI PHẠM';
        statusEl.className = 'px-2 py-0.5 bg-red-600/85 backdrop-blur-md border border-red-400/60 rounded-full text-[8px] font-semibold text-white uppercase tracking-widest shadow-md animate-pulse transition-all';
    }
    if (indicatorEl) {
        indicatorEl.className = 'h-1.5 w-1.5 rounded-full bg-red-500 animate-pulse flex-shrink-0';
    }

    // Tự động refresh bảng xếp hạng máy vi phạm nếu đang xem ngày hôm nay
    const picker = document.getElementById('live-grid-date-picker');
    if (picker) {
        const now = new Date();
        const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
        if (picker.value === today && !_lgStatsRefreshTimer) {
            _lgStatsRefreshTimer = setTimeout(() => {
                _lgStatsRefreshTimer = null;
                if (isLiveGridActive) updateLiveGridStats();
            }, 1000);
        }
    }
}

if (socket) {
    socket.on('live_grid_frame', (data) => {
        if (!isLiveGridActive || !data || !data.camera_id || !data.image) return;
        const camId = data.camera_id;
        const cell = document.querySelector(`.live-grid-cell[data-cam-id="${camId}"]`);
        if (cell && cell.style.display === 'none') return;

        const img = document.getElementById(`grid-feed-${camId}`);
        if (img) {
            img.src = 'data:image/jpeg;base64,' + data.image;
        }
        const loading = document.getElementById(`grid-loading-${camId}`);
        if (loading) {
            loading.classList.add('hidden');
        }
    });
}

document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && isLiveGridActive) {
        closeLiveGrid();
    }
});
