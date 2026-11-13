// «Files»: a person's folder in the browser.
//
// The page draws itself from /files/api/list. A click on a row selects it
// (Ctrl/Cmd adds, Shift a range), its name opens it: a folder goes in, a
// file is shown. The selection is downloaded (one file as itself, more in a
// zip), moved, renamed or deleted; rows dragged onto a folder or a crumb
// move there. Files and folders dropped from the desktop, or picked, are
// uploaded one at a time in pieces, so a cut resumes where it stopped.
// Nothing here uses alert, confirm or prompt: every question is a <dialog>.
(function () {
    'use strict';

    const root = document.getElementById('fm');
    const configNode = document.getElementById('fm-config');
    if (!root || !configNode || !window.SPLENT) return;

    const CONFIG = JSON.parse(configNode.textContent);
    const URLS = CONFIG.urls;
    const T = CONFIG.text;
    const CHUNK = Math.max(1024 * 1024, CONFIG.chunk || 8 * 1024 * 1024);
    const CSRF = document.querySelector('#fm-zip input[name="csrf_token"]').value;
    const HIDDEN_KEY = 'fm-show-hidden';
    const IMAGE = ['png', 'jpg', 'jpeg', 'gif', 'webp'];
    const VIDEO = ['mp4', 'webm'];
    const AUDIO = ['mp3', 'wav'];

    const $ = (id) => document.getElementById(id);
    const rows = $('fm-rows');
    const all = $('fm-all');
    const zone = $('fm-zone');

    const state = {
        path: '',
        entries: [],
        visible: [],
        selected: new Set(),
        anchor: null,
        sort: { key: 'name', dir: 1 },
        filter: '',
        hidden: readHidden(),
        loading: 0,
    };

    // ── Small helpers ───────────────────────────────────────────────────

    function say(text, values) {
        return String(text).replace(/\{(\w+)\}/g, (m, key) => (key in (values || {}) ? values[key] : m));
    }

    function join(a, b) {
        return a ? a + '/' + b : b;
    }

    function parent(path) {
        const at = path.lastIndexOf('/');
        return at < 0 ? '' : path.slice(0, at);
    }

    function base(path) {
        return path.slice(path.lastIndexOf('/') + 1);
    }

    function ext(name) {
        const at = name.lastIndexOf('.');
        return at > 0 ? name.slice(at + 1).toLowerCase() : '';
    }

    function url(name, params) {
        const query = new URLSearchParams(params).toString();
        return URLS[name] + (query ? '?' + query : '');
    }

    const LANG = document.documentElement.lang || undefined;
    const number = new Intl.NumberFormat(LANG, { maximumFractionDigits: 1 });
    const date = new Intl.DateTimeFormat(LANG, { dateStyle: 'medium', timeStyle: 'short' });

    function size(bytes) {
        if (bytes == null) return '—';
        const units = ['B', 'KB', 'MB', 'GB', 'TB'];
        let value = bytes;
        let unit = 0;
        while (value >= 1024 && unit < units.length - 1) {
            value /= 1024;
            unit += 1;
        }
        return (unit ? number.format(value) : value) + ' ' + units[unit];
    }

    function icon(name, extra) {
        const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
        svg.setAttribute('class', 'fm-icon' + (extra ? ' ' + extra : ''));
        svg.setAttribute('aria-hidden', 'true');
        const use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
        use.setAttribute('href', '#fm-i-' + name);
        svg.append(use);
        return svg;
    }

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text != null) node.textContent = text;
        return node;
    }

    function readHidden() {
        try {
            return localStorage.getItem(HIDDEN_KEY) === '1';
        } catch (e) {
            return false;
        }
    }

    function api(name, body) {
        return SPLENT.json(URLS[name], { method: 'POST', body });
    }

    function failed(error) {
        SPLENT.notify(error.message, 'danger');
    }

    function sleep(ms) {
        return new Promise((resolve) => setTimeout(resolve, ms));
    }

    // ── A dialog that answers ───────────────────────────────────────────

    function ask(dialog) {
        return new Promise((resolve) => {
            dialog.returnValue = '';
            dialog.addEventListener('close', () => resolve(dialog.returnValue), { once: true });
            dialog.showModal();
        });
    }

    // A Cancel that is type="button" leaves the dialog's default button (the
    // one Enter presses) to the action: a submit Cancel first in the form
    // would take Enter and close the dialog without doing anything.
    document.querySelectorAll('.fm-dialog [data-close]').forEach((button) => {
        button.addEventListener('click', () => button.closest('dialog').close('cancel'));
    });

    function anyDialogOpen() {
        return !!document.querySelector('dialog[open]');
    }

    // ── Loading a folder ────────────────────────────────────────────────

    function pathFromLocation() {
        return (new URLSearchParams(window.location.search).get('path') || '').replace(/^\/+|\/+$/g, '');
    }

    async function load(path, how) {
        const ticket = ++state.loading;
        let data;
        try {
            data = await SPLENT.json(url('list', { path }));
        } catch (error) {
            if (ticket !== state.loading) return;
            if (path && (error.body?.error === 'not_found' || error.body?.error === 'not_a_dir'
                    || error.body?.error === 'bad_path')) {
                SPLENT.notify(T.not_there, 'warning');
                return load(parent(path), 'replace');
            }
            failed(error);
            return;
        }
        if (ticket !== state.loading) return;
        const moved = data.path !== state.path;
        state.path = data.path;
        state.entries = data.entries;
        if (moved) {
            state.selected.clear();
            state.anchor = null;
            state.filter = '';
            $('fm-filter').value = '';
        } else {
            const names = new Set(data.entries.map((e) => e.name));
            for (const name of [...state.selected]) if (!names.has(name)) state.selected.delete(name);
        }
        if (how === 'push' || how === 'replace') {
            const target = new URL(window.location.href);
            if (state.path) target.searchParams.set('path', state.path);
            else target.searchParams.delete('path');
            if (target.href !== window.location.href) {
                window.history[how === 'push' ? 'pushState' : 'replaceState']({ path: state.path }, '', target);
            }
        }
        quota(data.quota_gb, data.used_gb);
        crumbs($('fm-crumbs'), state.path, (p) => load(p, 'push'), true, true);
        render();
    }

    function reload() {
        return load(state.path);
    }

    window.addEventListener('popstate', () => load(pathFromLocation()));

    function quota(quotaGb, usedGb) {
        const box = $('fm-quota');
        if (!box) return;
        if (quotaGb == null || usedGb == null) {
            box.hidden = true;
            return;
        }
        box.hidden = false;
        const percent = quotaGb > 0 ? Math.min(100, (usedGb / quotaGb) * 100) : 0;
        $('fm-quota-used').textContent = say(T.quota_used, { used: number.format(usedGb) });
        $('fm-quota-of').textContent = say(T.quota_of, { quota: number.format(quotaGb) });
        const meter = box.querySelector('.meter');
        meter.setAttribute('aria-valuenow', String(Math.round(percent)));
        meter.classList.toggle('is-full', percent >= 90);
        meter.classList.toggle('is-high', percent >= 75 && percent < 90);
        meter.firstElementChild.style.width = percent + '%';
    }

    // quietAtRoot: the page's own title already says «My files», so at the
    // top the trail would only repeat it; inside a folder it is the way back.
    function crumbs(nav, path, go, dropTarget, quietAtRoot) {
        nav.replaceChildren();
        const parts = path ? path.split('/') : [];
        if (quietAtRoot && !parts.length) return;
        const trail = [['', T.home]];
        parts.forEach((part, i) => trail.push([parts.slice(0, i + 1).join('/'), part]));
        trail.forEach(([target, label], i) => {
            if (i) nav.append(el('span', 'sep', '/'));
            const button = el('button', null, label);
            button.type = 'button';
            button.dataset.path = target;
            if (i === trail.length - 1) button.setAttribute('aria-current', 'location');
            button.addEventListener('click', () => go(target));
            if (dropTarget) acceptRows(button, () => target);
            nav.append(button);
        });
    }

    // ── Drawing the list ────────────────────────────────────────────────

    function visibleEntries() {
        const needle = state.filter.toLowerCase();
        const { key, dir } = state.sort;
        return state.entries
            .filter((e) => (state.hidden || !e.hidden) && (!needle || e.name.toLowerCase().includes(needle)))
            .sort((a, b) => {
                const aDir = a.kind === 'dir';
                const bDir = b.kind === 'dir';
                if (aDir !== bDir) return aDir ? -1 : 1;
                let order = 0;
                if (key === 'size') order = (a.size || 0) - (b.size || 0);
                else if (key === 'mtime') order = a.mtime - b.mtime;
                if (!order) order = a.name.localeCompare(b.name, LANG, { numeric: true, sensitivity: 'base' });
                return order * dir;
            });
    }

    function render() {
        state.visible = visibleEntries();
        const fragment = document.createDocumentFragment();
        for (const entry of state.visible) fragment.append(row(entry));
        rows.replaceChildren(fragment);
        const empty = $('fm-empty');
        empty.hidden = state.visible.length > 0;
        empty.textContent = state.entries.length && !state.visible.length ? T.no_match : T.empty;
        root.querySelectorAll('th button[data-sort]').forEach((button) => {
            const on = button.dataset.sort === state.sort.key;
            if (on) button.dataset.dir = state.sort.dir > 0 ? '▲' : '▼';
            else delete button.dataset.dir;
            button.closest('th').setAttribute('aria-sort', on ? (state.sort.dir > 0 ? 'ascending' : 'descending') : 'none');
        });
        selectionChanged();
    }

    function row(entry) {
        const tr = el('tr');
        tr.dataset.name = entry.name;
        tr.draggable = true;
        if (entry.hidden) tr.classList.add('hidden-entry');

        const check = el('td', 'check');
        const box = el('input', 'form-check-input');
        box.type = 'checkbox';
        box.setAttribute('aria-label', say(T.select, { name: entry.name }));
        check.append(box);

        const name = el('td');
        const open = el('button', 'name');
        open.type = 'button';
        const kind = entry.kind === 'dir' ? 'folder' : entry.kind === 'link' ? 'link' : 'file';
        open.append(icon(kind, entry.kind === 'dir' ? 'dir' : ''), el('span', null, entry.name));
        name.append(open);

        const bytes = el('td', 'size', entry.kind === 'file' ? size(entry.size) : '—');
        const when = el('td', 'date', date.format(new Date(entry.mtime * 1000)));
        when.title = new Date(entry.mtime * 1000).toISOString();

        tr.append(check, name, bytes, when);
        if (entry.kind === 'dir') acceptRows(tr, () => join(state.path, entry.name));
        return tr;
    }

    function entryOf(name) {
        return state.entries.find((e) => e.name === name);
    }

    // ── Selection ───────────────────────────────────────────────────────

    function selectionChanged() {
        const count = state.selected.size;
        for (const tr of rows.children) {
            const on = state.selected.has(tr.dataset.name);
            tr.classList.toggle('is-selected', on);
            tr.querySelector('input[type="checkbox"]').checked = on;
            tr.setAttribute('aria-selected', on ? 'true' : 'false');
        }
        const shown = state.visible.filter((e) => state.selected.has(e.name)).length;
        all.checked = shown > 0 && shown === state.visible.length;
        all.indeterminate = shown > 0 && shown < state.visible.length;
        all.disabled = state.visible.length === 0;
        $('fm-selection').classList.toggle('is-empty', count === 0);
        $('fm-count').textContent = count === 1 ? T.one_selected : say(T.many_selected, { n: count });
        $('fm-rename').disabled = count !== 1;
    }

    function selectRange(toName, on) {
        const names = state.visible.map((e) => e.name);
        const from = names.indexOf(state.anchor);
        const to = names.indexOf(toName);
        if (from < 0 || to < 0) {
            if (on) state.selected.add(toName);
            else state.selected.delete(toName);
            return;
        }
        const [a, b] = from < to ? [from, to] : [to, from];
        for (let i = a; i <= b; i += 1) {
            if (on) state.selected.add(names[i]);
            else state.selected.delete(names[i]);
        }
    }

    function selectAll() {
        state.visible.forEach((e) => state.selected.add(e.name));
        selectionChanged();
    }

    function clearSelection() {
        state.selected.clear();
        state.anchor = null;
        selectionChanged();
    }

    function selectedPaths() {
        return state.entries.filter((e) => state.selected.has(e.name)).map((e) => join(state.path, e.name));
    }

    rows.addEventListener('click', (event) => {
        const tr = event.target.closest('tr');
        if (!tr) return;
        const name = tr.dataset.name;
        if (event.target.matches('input[type="checkbox"]')) {
            const on = event.target.checked;
            if (event.shiftKey && state.anchor) selectRange(name, on);
            else if (on) state.selected.add(name);
            else state.selected.delete(name);
            state.anchor = name;
            selectionChanged();
            return;
        }
        if (event.target.closest('button.name')) {
            openEntry(entryOf(name));
            return;
        }
        if (event.shiftKey && state.anchor) {
            if (!(event.metaKey || event.ctrlKey)) state.selected.clear();
            selectRange(name, true);
        } else if (event.metaKey || event.ctrlKey) {
            if (state.selected.has(name)) state.selected.delete(name);
            else state.selected.add(name);
            state.anchor = name;
        } else {
            state.selected.clear();
            state.selected.add(name);
            state.anchor = name;
        }
        selectionChanged();
    });

    rows.addEventListener('dblclick', (event) => {
        const tr = event.target.closest('tr');
        if (!tr || event.target.closest('input, button')) return;
        openEntry(entryOf(tr.dataset.name));
    });

    all.addEventListener('change', () => {
        const shown = state.visible.filter((e) => state.selected.has(e.name)).length;
        if (shown === state.visible.length) state.visible.forEach((e) => state.selected.delete(e.name));
        else state.visible.forEach((e) => state.selected.add(e.name));
        selectionChanged();
    });

    root.querySelectorAll('th button[data-sort]').forEach((button) => {
        button.addEventListener('click', () => {
            const key = button.dataset.sort;
            state.sort = { key, dir: state.sort.key === key ? -state.sort.dir : (key === 'name' ? 1 : -1) };
            render();
        });
    });

    $('fm-filter').addEventListener('input', (event) => {
        state.filter = event.target.value;
        render();
    });

    const hiddenSwitch = $('fm-hidden');
    hiddenSwitch.checked = state.hidden;
    hiddenSwitch.addEventListener('change', () => {
        state.hidden = hiddenSwitch.checked;
        try {
            localStorage.setItem(HIDDEN_KEY, state.hidden ? '1' : '0');
        } catch (e) { /* private mode: it lasts for this page */ }
        if (!state.hidden) {
            state.entries.filter((e) => e.hidden).forEach((e) => state.selected.delete(e.name));
        }
        render();
    });

    document.addEventListener('keydown', (event) => {
        if (anyDialogOpen() || event.target.closest('input, textarea, select, [contenteditable]')) return;
        const mod = event.metaKey || event.ctrlKey;
        if (mod && event.key.toLowerCase() === 'a') {
            event.preventDefault();
            selectAll();
        } else if ((event.key === 'Delete' || (event.key === 'Backspace' && event.metaKey)) && state.selected.size) {
            event.preventDefault();
            removeSelected();
        } else if (event.key === 'F2' && state.selected.size === 1) {
            event.preventDefault();
            renameSelected();
        } else if (event.key === 'Escape' && state.selected.size) {
            clearSelection();
        } else if (event.key === 'Enter' && state.selected.size === 1 && !event.target.closest('button, a')) {
            openEntry(entryOf([...state.selected][0]));
        }
    });

    $('fm-clear').addEventListener('click', clearSelection);

    // ── Opening ─────────────────────────────────────────────────────────

    function openEntry(entry) {
        if (!entry) return;
        if (entry.kind === 'dir') {
            load(join(state.path, entry.name), 'push');
            return;
        }
        preview(entry);
    }

    async function preview(entry) {
        const path = join(state.path, entry.name);
        const kind = ext(entry.name);
        if (kind === 'pdf') {
            window.open(url('view', { path }), '_blank', 'noopener');
            return;
        }
        const dialog = $('fm-preview-dialog');
        const body = $('fm-preview-body');
        $('fm-preview-title').textContent = entry.name;
        $('fm-preview-download').href = url('download', { path });
        $('fm-preview-cut').hidden = true;
        body.replaceChildren();
        if (IMAGE.includes(kind)) {
            const img = el('img');
            img.alt = entry.name;
            img.src = url('view', { path });
            body.append(img);
        } else if (VIDEO.includes(kind) || AUDIO.includes(kind)) {
            const media = el(VIDEO.includes(kind) ? 'video' : 'audio');
            media.controls = true;
            media.preload = 'metadata';
            media.src = url('view', { path });
            body.append(media);
        } else {
            let data;
            try {
                data = await SPLENT.json(url('preview', { path }));
            } catch (error) {
                if (error.body?.error === 'binary') {
                    body.append(el('p', 'text-muted my-4', T.cannot_show));
                } else {
                    failed(error);
                    return;
                }
            }
            if (data) {
                body.append(el('pre', null, data.text));
                $('fm-preview-cut').hidden = !data.cut;
            }
        }
        dialog.addEventListener('close', () => {
            body.querySelectorAll('video, audio').forEach((m) => m.pause());
            body.replaceChildren();
        }, { once: true });
        dialog.showModal();
    }

    // ── Downloading ─────────────────────────────────────────────────────

    $('fm-download').addEventListener('click', () => {
        const chosen = state.entries.filter((e) => state.selected.has(e.name));
        if (!chosen.length) return;
        if (chosen.length === 1 && chosen[0].kind === 'file') {
            const link = el('a');
            link.href = url('download', { path: join(state.path, chosen[0].name) });
            link.download = chosen[0].name;
            document.body.append(link);
            link.click();
            link.remove();
            return;
        }
        const form = $('fm-zip');
        form.querySelectorAll('input[name="paths"]').forEach((input) => input.remove());
        for (const path of selectedPaths()) {
            const input = el('input');
            input.type = 'hidden';
            input.name = 'paths';
            input.value = path;
            form.append(input);
        }
        form.submit();
    });

    // ── New folder, rename ──────────────────────────────────────────────

    async function askName(title, button, value, call) {
        const dialog = $('fm-name-dialog');
        const input = $('fm-name-input');
        const error = $('fm-name-error');
        $('fm-name-title').textContent = title;
        $('fm-name-ok').textContent = button;
        input.value = value || '';
        error.textContent = '';
        const form = dialog.querySelector('form');
        const submit = async (event) => {
            if (event.submitter?.value !== 'ok') return;
            event.preventDefault();
            const name = input.value.trim();
            if (!name) return;
            SPLENT.busy(event.submitter, true);
            try {
                await call(name);
                dialog.close('ok');
            } catch (failure) {
                error.textContent = failure.message;
                input.focus();
            } finally {
                SPLENT.busy(event.submitter, false);
            }
        };
        form.addEventListener('submit', submit);
        const shown = ask(dialog);
        input.focus();
        const dot = value ? value.lastIndexOf('.') : -1;
        input.setSelectionRange(0, dot > 0 ? dot : input.value.length);
        await shown;
        form.removeEventListener('submit', submit);
    }

    $('fm-mkdir').addEventListener('click', () => {
        askName(T.new_folder, T.create, '', async (name) => {
            const made = await api('mkdir', { path: state.path, name });
            await reload();
            state.selected = new Set([base(made.path)]);
            state.anchor = base(made.path);
            selectionChanged();
        });
    });

    function renameSelected() {
        const [old] = [...state.selected];
        if (!old) return;
        askName(T.rename, T.save, old, async (name) => {
            if (name === old) return;
            const done = await api('rename', { path: join(state.path, old), name });
            await reload();
            state.selected = new Set([base(done.path)]);
            state.anchor = base(done.path);
            selectionChanged();
        });
    }

    $('fm-rename').addEventListener('click', renameSelected);

    // ── Deleting ────────────────────────────────────────────────────────

    async function removeSelected() {
        const names = state.entries.filter((e) => state.selected.has(e.name)).map((e) => e.name);
        if (!names.length) return;
        const dialog = $('fm-delete-dialog');
        $('fm-delete-title').textContent = names.length === 1
            ? say(T.delete_one, { name: names[0] }) : say(T.delete_many, { n: names.length });
        const list = $('fm-delete-names');
        list.replaceChildren(...(names.length === 1 ? [] : names.map((n) => el('li', null, n))));
        list.hidden = names.length === 1;
        if (await ask(dialog) !== 'ok') return;
        try {
            await api('delete', { paths: names.map((n) => join(state.path, n)) });
            names.forEach((n) => state.selected.delete(n));
            SPLENT.notify(T.deleted, 'success');
        } catch (error) {
            failed(error);
        }
        reload();
    }

    $('fm-delete').addEventListener('click', removeSelected);

    // ── Moving ──────────────────────────────────────────────────────────

    async function moveTo(paths, dest) {
        paths = paths.filter((p) => parent(p) !== dest && p !== dest);
        if (!paths.length) return;
        try {
            await api('move', { paths, dest });
            paths.forEach((p) => state.selected.delete(base(p)));
            SPLENT.notify(T.moved, 'success');
        } catch (error) {
            failed(error);
        }
        reload();
    }

    $('fm-move').addEventListener('click', async () => {
        const paths = selectedPaths();
        if (!paths.length) return;
        const dialog = $('fm-move-dialog');
        const ok = $('fm-move-ok');
        $('fm-move-title').textContent = paths.length === 1
            ? say(T.move_one, { name: base(paths[0]) }) : say(T.move_many, { n: paths.length });
        const moving = new Set(paths);
        let at = state.path;

        async function browse(path) {
            let data;
            try {
                data = await SPLENT.json(url('list', { path }));
            } catch (error) {
                failed(error);
                return;
            }
            at = data.path;
            crumbs($('fm-move-crumbs'), at, browse, false);
            const list = $('fm-move-folders');
            const folders = data.entries.filter((e) => e.kind === 'dir' && !moving.has(join(at, e.name))
                && (state.hidden || !e.hidden));
            list.replaceChildren(...folders.map((e) => {
                const li = el('li');
                const button = el('button');
                button.type = 'button';
                button.append(icon('folder', 'dir'), el('span', null, e.name));
                button.addEventListener('click', () => browse(join(at, e.name)));
                li.append(button);
                return li;
            }));
            if (!folders.length) list.append(el('li', 'none', T.no_folders));
            ok.disabled = at === state.path || paths.some((p) => at === p || at.startsWith(p + '/'));
        }

        await browse(at);
        if (await ask(dialog) === 'ok') moveTo(paths, at);
    });

    // Rows dragged onto a folder (a row or a crumb) move there.
    let dragged = null;

    rows.addEventListener('dragstart', (event) => {
        const tr = event.target.closest('tr');
        if (!tr) return;
        const name = tr.dataset.name;
        if (!state.selected.has(name)) {
            state.selected = new Set([name]);
            state.anchor = name;
            selectionChanged();
        }
        dragged = selectedPaths();
        event.dataTransfer.effectAllowed = 'move';
        event.dataTransfer.setData('text/plain', dragged.map(base).join('\n'));
    });

    rows.addEventListener('dragend', () => {
        dragged = null;
        root.querySelectorAll('.is-target').forEach((n) => n.classList.remove('is-target'));
    });

    function acceptRows(node, target) {
        node.addEventListener('dragover', (event) => {
            if (!dragged) return;
            const dest = target();
            if (dragged.some((p) => p === dest || dest.startsWith(p + '/'))) return;
            event.preventDefault();
            event.stopPropagation();
            event.dataTransfer.dropEffect = 'move';
            node.classList.add('is-target');
        });
        node.addEventListener('dragleave', () => node.classList.remove('is-target'));
        node.addEventListener('drop', (event) => {
            if (!dragged) return;
            event.preventDefault();
            event.stopPropagation();
            node.classList.remove('is-target');
            const paths = dragged;
            dragged = null;
            moveTo(paths, target());
        });
    }

    // ── Uploading ───────────────────────────────────────────────────────

    const queue = [];
    let pumping = false;
    let policy = null; // 'replace' or 'skip' for every clash, once asked

    $('fm-upload-files').addEventListener('click', () => $('fm-files').click());
    $('fm-upload-folder').addEventListener('click', () => $('fm-folder').click());

    function picked(input) {
        const files = [...input.files].map((file) => ({ file, rel: file.webkitRelativePath || file.name }));
        input.value = '';
        if (files.length) enqueue(state.path, files, []);
    }
    $('fm-files').addEventListener('change', (e) => picked(e.target));
    $('fm-folder').addEventListener('change', (e) => picked(e.target));

    // From the desktop: files and whole folders.
    let depth = 0;
    const fromDesktop = (event) => !dragged && [...(event.dataTransfer?.types || [])].includes('Files');

    zone.addEventListener('dragenter', (event) => {
        if (!fromDesktop(event)) return;
        depth += 1;
        zone.classList.add('is-dropping');
    });
    zone.addEventListener('dragleave', (event) => {
        if (!fromDesktop(event)) return;
        depth = Math.max(0, depth - 1);
        if (!depth) zone.classList.remove('is-dropping');
    });
    zone.addEventListener('dragover', (event) => {
        if (!fromDesktop(event)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = 'copy';
    });
    zone.addEventListener('drop', async (event) => {
        if (!fromDesktop(event)) return;
        event.preventDefault();
        depth = 0;
        zone.classList.remove('is-dropping');
        const into = state.path;
        const items = [...event.dataTransfer.items];
        const entries = items.map((item) => item.webkitGetAsEntry?.()).filter(Boolean);
        if (!entries.length) {
            enqueue(into, [...event.dataTransfer.files].map((file) => ({ file, rel: file.name })), []);
            return;
        }
        const files = [];
        const dirs = [];
        try {
            for (const entry of entries) await walk(entry, '', files, dirs);
        } catch (error) {
            SPLENT.notify(T.failed, 'danger');
            return;
        }
        enqueue(into, files, dirs);
    });

    async function walk(entry, prefix, files, dirs) {
        const rel = prefix + entry.name;
        if (entry.isFile) {
            const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
            files.push({ file, rel });
            return;
        }
        if (!entry.isDirectory) return;
        dirs.push(rel);
        const reader = entry.createReader();
        for (;;) {
            const batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
            if (!batch.length) break;
            for (const child of batch) await walk(child, rel + '/', files, dirs);
        }
    }

    // Folders first (the server does not make them for an upload), then
    // each file into its own.
    async function enqueue(into, files, dirs) {
        const needed = new Set(dirs);
        for (const { rel } of files) {
            let dir = parent(rel);
            while (dir) {
                needed.add(dir);
                dir = parent(dir);
            }
        }
        const ordered = [...needed].sort((a, b) => a.split('/').length - b.split('/').length);
        for (const dir of ordered) {
            try {
                await api('mkdir', { path: join(into, parent(dir)), name: base(dir) });
            } catch (error) {
                if (error.body?.error !== 'exists') {
                    failed(error);
                    return;
                }
            }
        }
        for (const { file, rel } of files) {
            const item = {
                file,
                folder: join(into, parent(rel)),
                name: base(rel),
                label: rel,
                sent: 0,
                status: 'waiting',
                overwrite: false,
                xhr: null,
            };
            item.node = uploadRow(item);
            queue.push(item);
        }
        if (ordered.length && into === state.path) reload();
        uploadsChanged();
        pump();
    }

    function uploadRow(item) {
        const li = el('li');
        const what = el('span', 'what', item.label);
        what.title = item.label;
        const status = el('span', 'state', T.waiting);
        const cancel = el('button', 'btn btn-sm btn-link p-0');
        cancel.type = 'button';
        cancel.setAttribute('aria-label', T.cancel + ' ' + item.label);
        cancel.append(icon('x'));
        cancel.addEventListener('click', () => cancelUpload(item));
        const bar = el('div', 'bar');
        bar.append(el('span'));
        li.append(what, status, cancel, bar);
        $('fm-uploads-list').append(li);
        return { li, status, cancel, bar: bar.firstElementChild };
    }

    function paint(item, text, tone) {
        item.node.status.textContent = text;
        item.node.status.className = 'state' + (tone ? ' is-' + tone : '');
        const total = item.file.size || 1;
        item.node.bar.style.width = Math.min(100, (item.sent / total) * 100) + '%';
        if (['done', 'skipped', 'cancelled', 'failed'].includes(item.status)) item.node.cancel.hidden = true;
    }

    function uploadsChanged() {
        const box = $('fm-uploads');
        box.hidden = queue.length === 0;
        const finished = queue.filter((i) => ['done', 'skipped', 'cancelled', 'failed'].includes(i.status)).length;
        const done = queue.filter((i) => i.status === 'done').length;
        const busy = finished < queue.length;
        $('fm-uploads-title').textContent = busy
            ? say(T.uploading, { done: finished + 1, total: queue.length })
            : say(T.uploaded, { done, total: queue.length });
        $('fm-uploads-stay').hidden = !busy;
        $('fm-uploads-clear').hidden = finished === 0;
    }

    $('fm-uploads-clear').addEventListener('click', () => {
        for (let i = queue.length - 1; i >= 0; i -= 1) {
            if (['done', 'skipped', 'cancelled', 'failed'].includes(queue[i].status)) {
                queue[i].node.li.remove();
                queue.splice(i, 1);
            }
        }
        uploadsChanged();
    });

    async function pump() {
        if (pumping) return;
        pumping = true;
        try {
            let item;
            while ((item = queue.find((i) => i.status === 'waiting'))) {
                await send(item);
                uploadsChanged();
                if (item.status === 'done' && item.folder === state.path) reload();
            }
        } finally {
            pumping = false;
            policy = null;
            uploadsChanged();
        }
    }

    function put(item, offset, blob, last) {
        return new Promise((resolve) => {
            const xhr = new XMLHttpRequest();
            item.xhr = xhr;
            const params = { path: item.folder, name: item.name, offset: String(offset) };
            if (last) params.last = '1';
            if (item.overwrite) params.overwrite = '1';
            xhr.open('PUT', url('upload', params));
            xhr.setRequestHeader('X-CSRFToken', CSRF);
            xhr.setRequestHeader('Content-Type', 'application/octet-stream');
            xhr.setRequestHeader('Accept', 'application/json');
            xhr.upload.addEventListener('progress', (event) => {
                item.sent = offset + event.loaded;
                paint(item, Math.floor((item.sent / (item.file.size || 1)) * 100) + ' %');
            });
            const finish = (status, body) => {
                item.xhr = null;
                resolve({ status, body });
            };
            xhr.addEventListener('load', () => {
                let body = null;
                try {
                    body = JSON.parse(xhr.responseText);
                } catch (e) {
                    body = null;
                }
                finish(xhr.status, body);
            });
            xhr.addEventListener('error', () => finish(0, null));
            xhr.addEventListener('timeout', () => finish(0, null));
            xhr.addEventListener('abort', () => finish(-1, null));
            xhr.send(blob);
        });
    }

    async function clash(item) {
        if (policy) return policy;
        $('fm-conflict-text').textContent = say(T.conflict, { name: item.name });
        $('fm-conflict-all').checked = false;
        const answer = (await ask($('fm-conflict-dialog'))) || 'skip';
        if ($('fm-conflict-all').checked) policy = answer;
        return answer;
    }

    async function send(item) {
        const total = item.file.size;
        let offset = 0;
        let tries = 0;
        item.status = 'sending';
        paint(item, '0 %');
        for (;;) {
            if (item.status === 'cancelled') return;
            const end = Math.min(offset + CHUNK, total);
            const last = end >= total;
            const { status, body } = await put(item, offset, item.file.slice(offset, end), last);
            if (item.status === 'cancelled') return;
            const code = body?.error;
            if (status >= 200 && status < 300 && body) {
                tries = 0;
                offset = body.received;
                item.sent = offset;
                if (body.done) {
                    item.status = 'done';
                    paint(item, T.done, 'done');
                    return;
                }
                paint(item, Math.floor((offset / (total || 1)) * 100) + ' %');
                continue;
            }
            if (status === 409 && code === 'exists') {
                const answer = await clash(item);
                if (answer === 'replace') {
                    item.overwrite = true;
                    offset = 0;
                    continue;
                }
                item.status = 'skipped';
                paint(item, T.skipped);
                return;
            }
            if ((status === 409 && code === 'bad_offset') || (status === 400 && code === 'short')) {
                if (typeof body.received === 'number' && tries < 5) {
                    tries += 1;
                    offset = body.received;
                    continue;
                }
            }
            if (status === 0 || status === 502 || status === 503 || status === 504) {
                if (tries < 6) {
                    tries += 1;
                    paint(item, T.retrying);
                    await sleep(1000 * 2 ** (tries - 1));
                    continue;
                }
            }
            item.status = 'failed';
            const why = status === 413 ? T.too_big : (body?.message || T.failed);
            paint(item, why, 'failed');
            item.node.status.title = why;
            if (offset > 0) abortUpload(item);
            return;
        }
    }

    function abortUpload(item) {
        api('abort', { path: item.folder, name: item.name }).catch(() => {});
    }

    function cancelUpload(item) {
        if (['done', 'skipped', 'cancelled', 'failed'].includes(item.status)) return;
        const wasSending = item.status === 'sending';
        item.status = 'cancelled';
        if (item.xhr) item.xhr.abort();
        paint(item, T.cancelled);
        if (wasSending) abortUpload(item);
        uploadsChanged();
    }

    // ── Start ───────────────────────────────────────────────────────────

    load(pathFromLocation(), 'replace');
}());
