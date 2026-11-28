/**
 * jacked web dashboard: the lessons editor of a project card
 * Open and close the lessons panel, edit the lessons inline, delete a row,
 * and save. installations.js draws the card and binds its buttons to these
 * functions. Load it right after installations.js.
 */

/**
 * Toggle lessons panel for a project card.
 */
async function _toggleLessonsPanel(repoPath) {
    const panelId = 'lessons-panel-' + _repoToId(repoPath);
    const panel = document.getElementById(panelId);
    if (!panel) return;

    // Toggle visibility
    if (!panel.classList.contains('hidden')) {
        panel.classList.add('hidden');
        panel.innerHTML = '';
        panel._loading = false;
        return;
    }

    // Prevent double-click race
    if (panel._loading) return;
    panel._loading = true;

    panel.classList.remove('hidden');
    panel.innerHTML = '<div class="flex items-center gap-2 py-2"><div class="spinner" style="width:14px;height:14px;border-width:2px"></div><span class="text-xs text-slate-400">Loading lessons...</span></div>';

    try {
        const data = await api.get('/api/project/lessons?repo_path=' + encodeURIComponent(repoPath));
        if (!data.exists || !data.lessons || data.lessons.length === 0) {
            panel.innerHTML = '<div class="text-xs text-slate-500 py-2">No lessons found</div>';
            return;
        }
        _renderLessonsEditor(panel, repoPath, data.lessons);
    } catch (e) {
        panel.innerHTML = `<div class="text-xs text-red-400 py-2">Failed to load: ${escapeHtml(e.message)}</div>`;
    } finally {
        panel._loading = false;
    }
}

/**
 * Set a lesson textarea to the height of its text.
 * scrollHeight does not include the border. Under box-sizing: border-box the
 * height includes the border, so add it, or the box is 2px short and can
 * show a scrollbar.
 */
function fitLessonTextarea(ta) {
    ta.style.height = 'auto';
    ta.style.height = (ta.scrollHeight + ta.offsetHeight - ta.clientHeight) + 'px';
}

/**
 * Render the inline lessons editor inside a panel element.
 */
function _renderLessonsEditor(panel, repoPath, lessons) {
    let html = '<div class="border-t border-slate-700 pt-2 space-y-1.5">';
    html += '<div class="flex items-center justify-between mb-1"><span class="text-[10px] text-slate-400 uppercase tracking-wider font-semibold">Lessons</span></div>';

    lessons.forEach((lesson, i) => {
        const strikeColor = lesson.strike >= 3 ? 'text-red-400 bg-red-900/30 border-red-700/50'
            : lesson.strike >= 2 ? 'text-yellow-400 bg-yellow-900/30 border-yellow-700/50'
            : 'text-slate-400 bg-slate-700/50 border-slate-600/50';
        html += `
            <div class="flex items-start gap-2 group lesson-row" data-lesson-idx="${i}">
                <span class="inline-flex items-center text-[10px] px-1.5 py-0.5 rounded border ${strikeColor} mt-0.5 shrink-0">${lesson.strike}x</span>
                <textarea class="lesson-text flex-1 bg-slate-900/50 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 resize-none outline-none focus:border-purple-600 transition-colors" rows="1" data-idx="${i}">${escapeHtml(lesson.text)}</textarea>
                <button class="lesson-delete text-slate-600 hover:text-red-400 transition-colors mt-0.5 shrink-0 relative before:absolute before:inset-[-6px] before:z-0 before:pointer-events-auto" data-idx="${i}" title="Delete lesson">
                    <svg class="w-3.5 h-3.5 relative z-10" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12"/></svg>
                </button>
            </div>
        `;
    });

    html += `
        <div class="flex items-center gap-2 pt-1">
            <button class="lessons-save text-[10px] px-2.5 py-1 rounded bg-purple-600 hover:bg-purple-500 text-white transition active:scale-[0.96]" data-repo="${escapeHtml(repoPath)}">Save</button>
            <span class="lessons-status text-[10px] text-slate-500"></span>
        </div>
    </div>`;

    panel.innerHTML = html;

    // Store lessons data on the panel for save
    panel._lessonsData = lessons.map(l => ({ ...l }));
    panel._repoPath = repoPath;

    // Auto-resize textareas and prevent newlines
    panel.querySelectorAll('.lesson-text').forEach(ta => {
        fitLessonTextarea(ta);
        ta.addEventListener('input', () => {
            ta.value = ta.value.replace(/\n/g, ' ');
            fitLessonTextarea(ta);
        });
        ta.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') e.preventDefault();
        });
    });
}

/**
 * Save lessons from the inline editor.
 */
async function _saveLessons(panel) {
    const repoPath = panel._repoPath;
    if (!repoPath) return;

    const rows = panel.querySelectorAll('.lesson-row');
    const lessons = [];
    rows.forEach(row => {
        const ta = row.querySelector('.lesson-text');
        const idx = parseInt(row.dataset.lessonIdx);
        const original = panel._lessonsData ? panel._lessonsData[idx] : null;
        if (ta && original && ta.value.trim()) {
            lessons.push({ index: original.index, strike: original.strike, text: ta.value.trim() });
        }
    });

    const statusEl = panel.querySelector('.lessons-status');
    const saveBtn = panel.querySelector('.lessons-save');
    if (saveBtn) saveBtn.disabled = true;
    if (statusEl) statusEl.textContent = 'Saving...';

    try {
        await api.put('/api/project/lessons', { repo_path: repoPath, lessons });
        if (statusEl) statusEl.textContent = 'Saved';
        showToast('Lessons saved', 'success');
        // Refresh to update badge count
        setTimeout(() => loadInstallationsData(), 500);
    } catch (e) {
        if (statusEl) statusEl.textContent = 'Error: ' + e.message;
        showToast('Save failed: ' + e.message, 'error');
    } finally {
        if (saveBtn) saveBtn.disabled = false;
    }
}

/**
 * Delete a lesson row from the editor (removes from DOM, save persists it).
 */
function _deleteLessonRow(row) {
    const panel = row.closest('[id^="lessons-panel-"]');
    if (panel && panel._lessonsData) {
        const idx = parseInt(row.dataset.lessonIdx);
        panel._lessonsData[idx] = null;
    }
    row.remove();
}
