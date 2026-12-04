/* WebCarRental: shared page behaviour (confirm dialogs, toasts, print, share) */
(function () {
  if (window.__wcrLoaded) return;
  window.__wcrLoaded = true;

  let toastTimer;
  window.toast = function (message) {
    const el = document.getElementById('toast');
    if (!el) return;
    el.textContent = message;
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), 2800);
  };

  // Forms with data-confirm ask before submitting, using an in-page dialog.
  document.addEventListener('submit', function (e) {
    const form = e.target;
    if (!form.dataset || !form.dataset.confirm || form.dataset.confirmed === '1') return;
    const dlg = document.getElementById('confirmDialog');
    if (!dlg || !dlg.showModal) return;
    e.preventDefault();
    const submitter = e.submitter;
    dlg.querySelector('[data-role=title]').textContent = form.dataset.confirmTitle || 'Are you sure?';
    dlg.querySelector('[data-role=text]').textContent = form.dataset.confirm;
    const ok = dlg.querySelector('[data-role=ok]');
    ok.textContent = form.dataset.confirmAction || 'Confirm';
    ok.className = 'btn ' + (form.dataset.confirmDanger !== undefined ? 'btn-danger' : 'btn-primary');
    dlg.querySelector('[data-role=cancel]').textContent = form.dataset.confirmCancel || 'Cancel';
    ok.onclick = function () {
      dlg.close();
      form.dataset.confirmed = '1';
      if (form.requestSubmit) form.requestSubmit(submitter || undefined); else form.submit();
      form.dataset.confirmed = '';
    };
    dlg.showModal();
  });

  document.addEventListener('click', function (e) {
    const el = e.target.closest('[data-action]');
    if (!el) return;
    const action = el.dataset.action;
    if (action === 'close-dialog') {
      el.closest('dialog').close();
    } else if (action === 'print') {
      window.print();
    } else if (action === 'share') {
      const text = el.dataset.text || '';
      const copy = () => navigator.clipboard.writeText(text)
        .then(() => window.toast('Summary copied. Paste it into a message or email.'))
        .catch(() => window.toast('Could not copy. Use Download CSV instead.'));
      if (navigator.share) {
        navigator.share({ title: el.dataset.title || document.title, text: text }).catch(err => {
          if (err && err.name !== 'AbortError') copy();
        });
      } else {
        copy();
      }
    }
  });

  // Hover / focus tooltips for chart marks ([data-tip])
  let tip;
  function showTip(el) {
    if (!tip) { tip = document.createElement('div'); tip.className = 'tip'; tip.setAttribute('role', 'tooltip'); document.body.appendChild(tip); }
    tip.textContent = el.dataset.tip;
    const r = el.getBoundingClientRect();
    tip.style.left = (r.left + r.width / 2) + 'px';
    tip.style.top = r.top + 'px';
    tip.hidden = false;
  }
  function hideTip() { if (tip) tip.hidden = true; }
  document.addEventListener('mouseover', e => { const el = e.target.closest && e.target.closest('[data-tip]'); if (el) showTip(el); else hideTip(); });
  document.addEventListener('focusin', e => { const el = e.target.closest && e.target.closest('[data-tip]'); if (el) showTip(el); });
  document.addEventListener('focusout', hideTip);
  window.addEventListener('scroll', hideTip, { passive: true });

  // Phone menu: close with Escape or a click outside
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    document.querySelectorAll('details.menu[open]').forEach(d => { d.open = false; d.querySelector('summary').focus(); });
    hideTip();
  });
  document.addEventListener('click', e => {
    document.querySelectorAll('details.menu[open]').forEach(d => { if (!d.contains(e.target)) d.open = false; });
  });

  // Tables that scroll sideways on small screens must be reachable from the keyboard
  function markScrollers() {
    document.querySelectorAll('.tablewrap').forEach(w => {
      if (w.scrollWidth > w.clientWidth + 1) {
        w.tabIndex = 0;
        w.setAttribute('role', 'region');
        const h = w.closest('section') && w.closest('section').querySelector('h2');
        w.setAttribute('aria-label', (h ? h.textContent.replace(/\s+\d+$/, '').trim() : document.title) + ', scrolls sideways');
      } else {
        w.removeAttribute('tabindex'); w.removeAttribute('role'); w.removeAttribute('aria-label');
      }
    });
  }
  markScrollers();
  window.addEventListener('resize', markScrollers);
  window.__wcrMarkScrollers = markScrollers;

  // Selects that re-run their form as soon as they change (search "Sort by")
  document.addEventListener('change', e => {
    const el = e.target;
    if (el.matches && el.matches('[data-autosubmit]') && el.form) el.form.requestSubmit ? el.form.requestSubmit() : el.form.submit();
  });
})();
