/* Search picker: drives the .js-search-picker blocks rendered by forms.SearchPickerWidget
   (users, locations, members). One search modal is shared by every picker on the page;
   texts and the search URL come from the data-* attributes of the picker that opened it.
   Results are {id, title, subtitle, image_url, badge, is_favorite}, with a slug for locations;
   one with `disabled` is shown, with its `note` (why), but can't be picked: those come last,
   under data-unavailable-title.
   While the search is empty it lists the quick picks of data-defaults-url, if any.
   data-local-items filters a json_script list instead of searching; data-submit-on-select
   submits the picker's form as soon as an item is picked. data-filter-param ("key=value")
   adds a checkbox under the search field, labelled data-filter-label and on at every opening,
   that adds the parameter to the search and quick-pick URLs while ticked. */
(function () {
  if (window.SearchPicker) return;  // the script can be included once per form

  var SPINNER = '<svg class="animate-spin w-7 h-7 text-link" xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24">'
    + '<circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>'
    + '<path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8v8H4z"></path></svg>';

  var modal, input, title, hint, filter, filterInput, filterLabel, body, status, closeButton, opener, previousOverflow;
  var picker = null;       // picker currently being filled
  var results = [];        // last results, indexed by the rendered rows
  var debounceTimer = null;
  var searchToken = 0;     // discards stale responses

  function esc(s) {
    return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function buildModal() {
    modal = document.createElement('dialog');
    modal.className = 'm-auto w-[calc(100%-2rem)] max-w-lg rounded-2xl bg-surface p-0 text-content backdrop:bg-black/60';
    modal.setAttribute('aria-labelledby', 'search-picker-title');
    modal.innerHTML =
      '<div class="flex flex-col max-h-[88dvh]">'
      + '  <div class="px-6 pt-6 pb-5 flex items-start justify-between gap-4">'
      + '    <h2 id="search-picker-title" class="text-xl font-extrabold text-content leading-tight"></h2>'
      + '    <button type="button" data-close class="flex-shrink-0 text-content-muted hover:text-content transition-colors bg-transparent border-0 p-0 cursor-pointer mt-0.5">'
      + '      <svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="2" stroke="currentColor" class="w-5 h-5"><path stroke-linecap="round" stroke-linejoin="round" d="M6 18 18 6M6 6l12 12" /></svg>'
      + '    </button>'
      + '  </div>'
      + '  <div class="border-t border-divider"></div>'
      + '  <div class="px-4 py-4">'
      + '    <div class="relative">'
      + '      <svg xmlns="http://www.w3.org/2000/svg" fill="none" viewBox="0 0 24 24" stroke-width="1.5" stroke="currentColor" class="absolute left-3.5 top-1/2 -translate-y-1/2 w-4 h-4 text-content-muted pointer-events-none"><path stroke-linecap="round" stroke-linejoin="round" d="m21 21-5.197-5.197m0 0A7.5 7.5 0 1 0 5.196 5.196a7.5 7.5 0 0 0 10.607 10.607Z" /></svg>'
      + '      <input data-input type="text" autocomplete="off" class="w-full pl-10 pr-4 py-3 rounded-2xl border border-divider bg-surface text-sm text-content placeholder:text-content-muted focus:outline-none focus:ring-2 focus:ring-focus/20 focus:border-focus transition-colors">'
      + '    </div>'
      + '    <p data-hint class="mt-2 px-1 text-xs text-content-muted"></p>'
      + '    <label data-filter style="display:none" class="mt-3 px-1 flex items-center gap-2 text-sm text-content cursor-pointer">'
      + '      <input data-filter-input type="checkbox" class="w-4 h-4 rounded border-divider accent-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-focus">'
      + '      <span data-filter-label></span>'
      + '    </label>'
      + '  </div>'
      + '  <div class="border-t border-divider"></div>'
      + '  <p data-status role="status" class="sr-only"></p>'
      + '  <div data-body class="flex-1 overflow-y-auto px-4 py-4 min-h-[200px]"></div>'
      + '</div>';
    document.body.appendChild(modal);

    input = modal.querySelector('[data-input]');
    title = modal.querySelector('#search-picker-title');
    hint = modal.querySelector('[data-hint]');
    filter = modal.querySelector('[data-filter]');
    filterInput = modal.querySelector('[data-filter-input]');
    filterLabel = modal.querySelector('[data-filter-label]');
    body = modal.querySelector('[data-body]');
    status = modal.querySelector('[data-status]');
    closeButton = modal.querySelector('[data-close]');

    modal.addEventListener('click', function (e) {
      if (e.target === modal || e.target.closest('[data-close]')) { close(); return; }
      var row = e.target.closest('button[data-index]');
      if (row) select(results[+row.dataset.index]);
    });
    input.addEventListener('input', search);
    filterInput.addEventListener('change', function () {
      // Other people match now: reload the quick picks and run the search again
      showingDefaults = false;
      loadDefaults();
      search();
      input.focus();
    });
    input.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') {
        e.preventDefault();  // never submit the page form from here
        var first = results.find(function (item) { return !item.disabled; });
        if (first && input.value.trim()) select(first);
      }
    });
    modal.addEventListener('cancel', function (e) {
      e.preventDefault();
      close();
    });
  }

  function message(text) {
    status.textContent = text;
    body.innerHTML = '<div class="flex flex-col items-center justify-center py-12 gap-3 text-center">'
      + '<p class="text-sm text-content-muted">' + esc(text) + '</p></div>';
  }

  function open(target, trigger) {
    if (!modal) buildModal();
    picker = target;
    opener = trigger || target.querySelector('[data-picker-open]');
    title.textContent = picker.dataset.title;
    input.placeholder = picker.dataset.placeholder;
    input.setAttribute('aria-label', picker.dataset.placeholder);
    closeButton.setAttribute('aria-label', picker.dataset.closeText);
    hint.textContent = picker.dataset.hint;
    // style, not the hidden attribute: the flex class would win over [hidden]
    filter.style.display = picker.dataset.filterParam ? '' : 'none';
    filterInput.checked = true;
    filterLabel.textContent = picker.dataset.filterLabel || '';
    input.value = '';
    status.textContent = '';
    showingDefaults = false;
    if (picker.dataset.localItems) {
      searchLocal();
    } else {
      loadDefaults();
      showDefaults();
    }
    previousOverflow = document.body.style.overflow;
    modal.showModal();
    document.body.style.overflow = 'hidden';
    input.focus();
  }

  function close(focusTarget) {
    modal.close();
    document.body.style.overflow = previousOverflow;
    clearTimeout(debounceTimer);
    searchToken++;
    picker = null;
    (focusTarget || opener)?.focus();
  }

  // Appends the ids the picker must not offer (data-exclude) and, while its checkbox is
  // ticked, the data-filter-param query to a search URL.
  function withExclude(url) {
    var params = [];
    if (picker.dataset.exclude) params.push('exclude=' + encodeURIComponent(picker.dataset.exclude));
    if (picker.dataset.filterParam && filterInput.checked) params.push(picker.dataset.filterParam);
    if (!params.length) return url;
    return url + (url.indexOf('?') === -1 ? '?' : '&') + params.join('&');
  }

  // Quick picks (data-defaults-url, e.g. the user's favorites) while the search is too
  // short: fetched once per opening, listed under the "type at least N characters" text.
  var defaults = null;        // quick picks of the open picker, null until loaded
  var showingDefaults = false;

  function loadDefaults() {
    defaults = null;
    if (!picker.dataset.defaultsUrl) return;
    var target = picker;
    fetch(withExclude(picker.dataset.defaultsUrl), {credentials: 'same-origin'})
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (target !== picker) return;  // modal closed or reopened meanwhile
        defaults = data.results;
        if (showingDefaults) { showingDefaults = false; showDefaults(); }
      })
      .catch(function () {});
  }

  function showDefaults() {
    searchToken++;  // discard a pending search
    if (showingDefaults) return;  // already on screen: don't redraw on every keystroke
    showingDefaults = true;
    results = defaults || [];
    if (!results.length) { message(picker.dataset.minLengthText); return; }
    // No title over nothing: when none can be picked, the one over those that can't is enough
    var pickable = results.some(function (item) { return !item.disabled; });
    body.innerHTML = '<p class="text-xs text-content-muted text-center mb-4">' + esc(picker.dataset.minLengthText) + '</p>'
      + (pickable ? '<p class="text-[10px] font-bold uppercase tracking-widest text-content-muted px-1 mb-2">'
        + esc(picker.dataset.defaultsTitle) + '</p>' : '') + rows(results);
  }

  function rows(data) {
    var favorite = picker.querySelector('template[data-picker-favorite-icon]');
    var separated = false;
    return '<div class="space-y-2">' + data.map(function (item, i) {
      var header = '';
      if (item.disabled && !separated) {
        separated = true;
        if (picker.dataset.unavailableTitle) {
          header = '<p class="text-[10px] font-bold uppercase tracking-widest text-content-muted px-1 pt-3">'
            + esc(picker.dataset.unavailableTitle) + '</p>';
        }
      }
      // An item that can't be picked is no button: shown with the reason, never selected
      var tag = item.disabled ? 'div' : 'button';
      return header + '<' + tag + (item.disabled
          ? ' class="w-full flex items-center gap-3 p-2.5 rounded-xl border border-dashed border-divider bg-surface-alt/40 text-left">'
          : ' type="button" data-index="' + i + '" class="w-full flex items-center gap-3 p-2.5 rounded-xl border border-divider bg-surface hover:bg-surface-alt text-left transition-colors cursor-pointer">')
        + (item.image_url
          ? '<img src="' + esc(item.image_url) + '" alt="" class="w-10 h-10 ' + esc(picker.dataset.imageClass) + ' object-cover flex-shrink-0">'
          : '<div class="w-10 h-10 ' + esc(picker.dataset.imageClass) + ' bg-surface-input flex items-center justify-center flex-shrink-0 text-xs font-bold text-content-muted">'
            + esc(item.title.slice(0, 2).toUpperCase()) + '</div>')
        + '<div class="min-w-0 flex-1"><div class="flex items-center gap-1.5">'
        + '<p class="text-sm font-semibold truncate ' + (item.disabled ? 'text-content-muted' : 'text-content') + '">' + esc(item.title) + '</p>'
        + (item.is_favorite && favorite ? favorite.innerHTML : '')
        + '</div>'
        + (item.subtitle ? '<p class="text-xs text-content-muted truncate">' + esc(item.subtitle) + '</p>' : '')
        + (item.note ? '<p class="text-xs font-semibold text-warning">' + esc(item.note) + '</p>' : '')
        + '</div>'
        + (item.badge && picker.dataset.badgeText ? '<span class="flex-shrink-0 text-[10px] font-bold px-2 py-0.5 rounded-full bg-primary/15 text-link">' + esc(picker.dataset.badgeText) + '</span>' : '')
        + '</' + tag + '>';
    }).join('') + '</div>';
  }

  function render(data) {
    showingDefaults = false;
    results = data;
    if (!data.length) { message(picker.dataset.noResultsText); return; }
    status.textContent = picker.dataset.resultsText;
    body.innerHTML = rows(data);
  }

  // Lower case without accents, for the local filter.
  function normalize(text) {
    return text.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase();
  }

  // Pickers with data-local-items (the id of a json_script list) filter it in the
  // browser instead of querying a search URL.
  function searchLocal() {
    var q = normalize(input.value.trim());
    var items = JSON.parse(document.getElementById(picker.dataset.localItems).textContent);
    render(items.filter(function (item) { return normalize(item.title).indexOf(q) !== -1; }));
  }

  function search() {
    clearTimeout(debounceTimer);
    if (picker.dataset.localItems) { searchLocal(); return; }
    var q = input.value.trim();
    if (q.length < +picker.dataset.minLength) {
      showDefaults();
      return;
    }
    showingDefaults = false;
    results = [];
    var token = ++searchToken;
    status.textContent = picker.dataset.searchingText;
    body.innerHTML = '<div class="flex flex-col items-center justify-center py-12 gap-3">' + SPINNER
      + '<p class="text-sm text-content-muted">' + esc(picker.dataset.searchingText) + '</p></div>';
    debounceTimer = setTimeout(function () {
      var url = new URL(picker.dataset.searchUrl, window.location.href);
      url.searchParams.set('q', q);
      fetch(withExclude(url.href), {credentials: 'same-origin'})
        .then(function (r) {
          if (!r.ok) throw new Error();
          return r.json();
        })
        .then(function (data) { if (token === searchToken) render(data.results); })
        .catch(function () { if (token === searchToken) message(picker.dataset.searchErrorText); });
    }, 300);
  }

  function setValue(target, item) {
    target.querySelector('input[type=hidden]').value = item ? item[target.dataset.valueKey || 'id'] : '';
    target.querySelector('[data-picker-selected]').style.display = item ? '' : 'none';
    target.querySelector('[data-picker-open]').style.display = item ? 'none' : '';
    if (!item) return;
    target.querySelector('[data-picker-image]').src = item.image_url;
    target.querySelector('[data-picker-title]').textContent = item.title;
    var subtitle = target.querySelector('[data-picker-subtitle]');
    subtitle.textContent = item.subtitle;
    subtitle.style.display = item.subtitle ? '' : 'none';
    var favorite = target.querySelector('[data-picker-favorite]');
    if (favorite) favorite.style.display = item.is_favorite ? '' : 'none';
  }

  function select(item) {
    if (!item || item.disabled || !picker) return;
    var target = picker;
    if (target.dataset.submitOnSelect) {
      // e.g. the guest picker: picking is the action, submit the form right away
      target.querySelector('input[type=hidden]').value = item[target.dataset.valueKey || 'id'];
      target.querySelectorAll('[data-picker-open]').forEach(function (b) { b.disabled = true; });
      close();
      target.closest('form').requestSubmit();
      return;
    }
    setValue(target, item);
    close(target.querySelector('[data-picker-selected] [data-picker-open]'));
  }

  document.addEventListener('click', function (e) {
    var target = e.target.closest('.js-search-picker');
    if (!target || target.dataset.disabled) return;
    var trigger = e.target.closest('[data-picker-open]');
    if (trigger) open(target, trigger);
    else if (e.target.closest('[data-picker-clear]')) {
      setValue(target, null);
      if (target.dataset.submitOnSelect) target.closest('form').requestSubmit();  // e.g. a list filter
      else target.querySelector('[data-picker-open]').focus();
    }
  });

  // A hidden input is skipped by browser validation: open the search instead of
  // submitting a required picker left empty.
  document.addEventListener('submit', function (e) {
    var pickers = e.target.querySelectorAll('.js-search-picker[data-required="1"]:not([data-disabled])');
    for (var i = 0; i < pickers.length; i++) {
      if (!pickers[i].querySelector('input[type=hidden]').value) {
        e.preventDefault();
        open(pickers[i]);
        return;
      }
    }
  }, true);

  window.SearchPicker = {
    // Disable (and clear) or re-enable a picker; a disabled picker submits nothing.
    setDisabled: function (target, disabled) {
      var hidden = target.querySelector('input[type=hidden]');
      if (disabled) { setValue(target, null); target.dataset.disabled = '1'; }
      else delete target.dataset.disabled;
      hidden.disabled = disabled;
      target.querySelectorAll('[data-picker-open]').forEach(function (b) { b.disabled = disabled; });
    }
  };
})();
