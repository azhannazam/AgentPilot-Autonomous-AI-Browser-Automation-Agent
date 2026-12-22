// AgentPilot page observer (spec 9.3). Injected with page.evaluate(script, {nextId, maxText}).
// Collects interactive and informative elements, assigns run-scoped ids in data-ap-id and
// returns a compact structure. Password values are never read.
(args) => {
  if (!document.body) return null;  // a new window that has no document yet
  let counter = args.nextId;
  const vw = window.innerWidth, vh = window.innerHeight;
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const textOf = (el) => clean(el.innerText || el.textContent || '');

  const isVisible = (el) => {
    if (el.closest('[aria-hidden="true"]')) return false;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) return false;
    const st = getComputedStyle(el);
    return !(st.visibility === 'hidden' || st.display === 'none' || parseFloat(st.opacity) === 0);
  };
  const inViewport = (el) => {
    const r = el.getBoundingClientRect();
    return r.bottom > 0 && r.right > 0 && r.top < vh && r.left < vw;
  };
  const labelText = (el) => {
    const by = el.getAttribute('aria-labelledby');
    if (by) {
      const t = by.split(/\s+/).map((id) => document.getElementById(id)).filter(Boolean).map(textOf).join(' ');
      if (t) return t;
    }
    if (el.id) {
      const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l) return textOf(l);
    }
    const wrap = el.closest('label');
    return wrap ? textOf(wrap) : '';
  };
  // Name resolution order: aria-label, associated <label>, placeholder, inner text, title.
  const accName = (el) => {
    const tag = el.tagName.toLowerCase();
    const n = clean(el.getAttribute('aria-label')) || labelText(el) || clean(el.getAttribute('placeholder'))
      || (tag === 'input' && ['submit', 'button', 'reset'].includes(el.type) ? clean(el.value) : '')
      || (tag === 'table' ? textOf(el.querySelector('caption') || document.createElement('i')) : textOf(el).slice(0, 80))
      || clean(el.getAttribute('title')) || clean(el.getAttribute('alt'));
    return n.slice(0, 120);
  };
  const roleOf = (el) => {
    const explicit = el.getAttribute('role');
    if (explicit) return explicit.split(/\s+/)[0];
    const tag = el.tagName.toLowerCase();
    if (tag === 'a') return el.hasAttribute('href') ? 'link' : 'generic';
    if (tag === 'button' || tag === 'summary') return 'button';
    if (tag === 'select') return el.multiple ? 'listbox' : 'combobox';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'table') return 'table';
    if (tag === 'input') {
      const t = (el.type || 'text').toLowerCase();
      if (['submit', 'button', 'reset', 'image'].includes(t)) return 'button';
      if (t === 'checkbox') return 'checkbox';
      if (t === 'radio') return 'radio';
      if (t === 'search') return 'searchbox';
      if (t === 'range') return 'slider';
      if (t === 'file') return 'file';
      return 'textbox';
    }
    return el.onclick || el.hasAttribute('onclick') ? 'button' : 'generic';
  };
  const SKIP_ROLES = new Set(['navigation', 'main', 'banner', 'contentinfo', 'region', 'form', 'search',
    'status', 'alert', 'presentation', 'none', 'group', 'list', 'listitem', 'img', 'heading', 'complementary']);

  const formCache = new Map();
  const formInfo = (form) => {
    if (!form) return null;
    if (formCache.has(form)) return formCache.get(form);
    const info = formInfoUncached(form);
    formCache.set(form, info);
    return info;
  };
  // A field named "getAttribute" or "contains" shadows the form's own method (N9).
  const attrOf = (node, name) => Element.prototype.getAttribute.call(node, name);
  const formInfoUncached = (form) => {
    // Every control that belongs to the form, also those outside it (form="id"): an outside "Archive" button
    // submits the form too (QA F2a, Phase 4 fifth check). The prototype getter cannot be shadowed by a field
    // named "elements"; image buttons are missing from form.elements.
    const controls = [
      ...Object.getOwnPropertyDescriptor(HTMLFormElement.prototype, 'elements').get.call(form),
      ...Array.from(document.querySelectorAll('input[type=image]')).filter((b) => b.form === form)];
    const fields = controls.filter((f) => ['INPUT', 'SELECT', 'TEXTAREA'].includes(f.tagName)).filter((f) => {
      const t = (f.type || '').toLowerCase();
      return !['hidden', 'submit', 'button', 'reset', 'image'].includes(t);
    });
    const isSearch = attrOf(form, 'role') === 'search' || (attrOf(form, 'method') || 'get').toLowerCase() === 'get';
    const typeOf = (f) => (f.type || '').toLowerCase();
    const passwords = fields.filter((f) => typeOf(f) === 'password');
    const userish = (f) => ['text', 'email', 'tel', ''].includes(typeOf(f)) && /user|email|login|account|name|phone/i
      .test([f.name, f.id, f.getAttribute('autocomplete'), accName(f)].join(' '));
    const ids = fields.filter(userish);
    const others = fields.filter((f) => typeOf(f) !== 'password' && !userish(f) && typeOf(f) !== 'checkbox');
    // Stricter sign-in test (QA finding H2, Phase 4): "New email + Current password" or "New owner username +
    // Your password" forms change data and must not count as sign-in forms.
    const fieldText = (f) => [f.name, f.id, f.getAttribute('autocomplete'), f.getAttribute('placeholder'), accName(f)]
      .join(' ').replace(/[_-]+/g, ' ');
    const CHANGE_RE = /\b(new|change|update|transfer|owner|recipient|confirm|repeat|retype|verify|delete|remove|reset)\b/i;
    const SIGNIN_RE = /\b(sign|log)\s*-?\s*(in|on)\b|\blogin\b|^\s*(continue|next|submit|go|enter)\s*$/i;
    const submits = controls.filter((b) => ['BUTTON', 'INPUT'].includes(b.tagName)
      && ['submit', 'image'].includes((b.type || '').toLowerCase()));
    const submitText = (b) => (b.innerText || b.value || b.getAttribute('aria-label') || '').trim();
    // The form's context (QA H2, Phase 4, third check): a list of bad words alone was evaded by "Disable account",
    // "Leave team", "Send money" pages. So a sign-in form must (1) say so - sign-in wording in its action path,
    // its own label, legend or headings, the nearest heading above it, or the page title - and (2) carry no
    // change wording near it, and (3) the page must carry no destructive wording anywhere.
    const SIGNIN_CTX_RE = /\b(sign|log)\s*-?\s*(in|on)\b|\blogin\b|\bsignin\b|\bauthenticat/i;
    const CONTEXT_RE = /\b(new|change|update|transfer|owner|recipient|confirm|verify|delete|remove|reset|close|cancel|deactivate|disable|terminate|revoke|leave|unsubscribe|erase|destroy|wipe|send|pay|payment|purchase|checkout)\b/i;
    const DANGER_RE = /\b(delet\w*|deactivat\w*|disabl\w*|terminat\w*|revok\w*|eras\w*|wipe|destroy\w*|permanent\w*|danger zone|transfer\w*|withdraw\w*|unsubscrib\w*|send (money|payment|funds)|leave (this |the )?(team|group|workspace|organi[sz]ation|project)|close (your |the |this )?account|cancel (your |the |this )?(account|subscription|membership|plan))\b/i;
    const before = Array.from(document.querySelectorAll('h1, h2, h3, h4, h5, h6')).filter(
      (h) => !Node.prototype.contains.call(form, h) && (h.compareDocumentPosition(form) & Node.DOCUMENT_POSITION_FOLLOWING));
    const actionUrl = (() => {
      try { return new URL(attrOf(form, 'action') || location.href, location.href).href; }
      catch (e) { return 'invalid:' + attrOf(form, 'action'); }
    })();
    const actionPath = actionUrl.replace(/^[a-z]+:\/\/[^/?#]*/i, '').replace(/[?#].*$/, '').replace(/[/_.=&-]+/g, ' ');
    // A submit button's formaction sends the form somewhere else than its action says.
    const redirected = submits.some((b) => b.hasAttribute('formaction'));
    const near = [
      actionPath, attrOf(form, 'aria-label') || '', attrOf(form, 'name') || '', attrOf(form, 'id') || '',
      ...Array.from(Element.prototype.querySelectorAll.call(form, 'legend, h1, h2, h3, h4, h5, h6')).map((h) => h.innerText || ''),
      before.length ? before[before.length - 1].innerText || '' : '',
    ].join(' ').replace(/[_-]+/g, ' ');
    const pageText = [document.title || '', (document.body && document.body.innerText) || ''].join(' ');
    const signInShaped = !redirected && (SIGNIN_CTX_RE.test(near + ' ' + (document.title || '')) || submits.some((b) => SIGNIN_CTX_RE.test(submitText(b)))) && !CONTEXT_RE.test(near)
      && !DANGER_RE.test(pageText) && fields.every((f) => !CHANGE_RE.test(fieldText(f)))
      && passwords.every((f) => (f.getAttribute('autocomplete') || '').toLowerCase() !== 'new-password')
      && submits.length > 0 && submits.every((b) => SIGNIN_RE.test(submitText(b)));
    // Hidden fields say what a form does ("op=archive-42"), so they are part of its identity. Values that change
    // between two showings of the same sign-in form (where to go next, anti-forgery tokens) are left out.
    const VOLATILE_RE = /next|return|redirect|continue|referr?er|back|csrf|xsrf|token|nonce|state|session|verif|time/i;
    const hidden = controls.filter((f) => f.tagName === 'INPUT' && typeOf(f) === 'hidden')
      .map((f) => [f.name, VOLATILE_RE.test(f.name) ? '' : String(f.value).slice(0, 200)]);
    return {
      // Identifies the form across observations (D36: the sign-in exemption is bound to it). The page counts by
      // path and fragment, not query: an expired session shows the same form at /login?expired=1. A form without
      // an action posts to the page's own URL, so there the query does count.
      key: JSON.stringify([location.origin + location.pathname + location.hash, actionUrl, attrOf(form, 'id') || '',
        fields.map((f) => f.name || f.id || ''), hidden, clean(near),
        submits.map((b) => [submitText(b), b.name || '', b.value || ''])]),
      action: actionUrl,
      method: (attrOf(form, 'method') || 'get').toLowerCase(),
      // Enter in a field uses the form's first submit button, which may override the method.
      enter_method: (submits.length && submits[0].getAttribute('formmethod') || attrOf(form, 'method') || 'get').toLowerCase(),
      search: isSearch,
      has_password: passwords.length > 0,
      // A sign-in form: one password, one username/email field, nothing else (a "confirm with your password"
      // form is not one, so submitting it stays a FORM_SUBMIT - QA finding, Phase 3).
      login: passwords.length === 1 && ids.length === 1 && others.length === 0 && signInShaped,
      data_fields: isSearch ? 0 : fields.filter((f) => !['search'].includes((f.type || '').toLowerCase())).length,
    };
  };

  const selector = 'a, button, input, select, textarea, summary, table, [role], [onclick], [tabindex]:not([tabindex="-1"])';
  const elements = [];
  const seen = new Set();
  for (const el of document.querySelectorAll(selector)) {
    if (seen.has(el)) continue;
    seen.add(el);
    const tag = el.tagName.toLowerCase();
    if (tag === 'input' && (el.type || '').toLowerCase() === 'hidden') continue;
    const role = roleOf(el);
    if (SKIP_ROLES.has(role)) continue;
    if (role === 'generic' && !el.hasAttribute('tabindex')) continue;
    if (!isVisible(el)) continue;
    let id = el.getAttribute('data-ap-id');
    if (!id) { id = 'e' + (counter++); el.setAttribute('data-ap-id', id); }
    const item = { id, role, name: accName(el), tag };
    const type = (el.type || '').toLowerCase();
    if (tag === 'input') item.type = type || 'text';
    const isPassword = tag === 'input' && type === 'password';
    if (['input', 'textarea'].includes(tag) && !['checkbox', 'radio', 'submit', 'button', 'reset', 'file', 'image'].includes(type)) {
      if (!isPassword) item.value = clean(el.value).slice(0, 100);
      else item.value_length = (el.value || '').length;
    }
    if (tag === 'select') {
      item.value = el.options[el.selectedIndex] ? clean(el.options[el.selectedIndex].text) : '';
      item.options = Array.from(el.options).slice(0, 25).map((o) => clean(o.text));
    }
    if (['checkbox', 'radio'].includes(type)) item.checked = !!el.checked;
    if (tag === 'a' && el.hasAttribute('download')) item.download = true;  // link saves a file
    if ((el.getAttribute('autocomplete') || '').toLowerCase().includes('one-time-code') || el.maxLength === 1) item._code = true;
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') item.disabled = true;
    if (el.getAttribute('aria-invalid') === 'true') item.invalid = true;
    if (tag === 'a' && el.getAttribute('href')) item.href = el.getAttribute('href').slice(0, 120);
    if (el.getAttribute('rel')) item._rel = el.getAttribute('rel');
    // For the sensitivity policy only (never shown to the model): every label the element carries, untruncated,
    // so a destructive word hidden behind a harmless aria-label or past the name's length cut is still seen.
    // Typed values are never included (a password field's value is a secret); only button captions.
    item._policy_text = [el.getAttribute('aria-label'), tag === 'input' || tag === 'textarea' ? '' : el.innerText,
      el.getAttribute('title'), tag === 'input' && ['submit', 'button', 'reset'].includes(type) ? el.value : '',
      tag === 'select' && el.options[el.selectedIndex] ? el.options[el.selectedIndex].text : '']
      .filter((x) => typeof x === 'string' && x).join(' | ').slice(0, 1000);
    if (el.hasAttribute('download')) item._download = true;
    if (tag === 'table') {
      const head = el.querySelector('thead tr') || el.querySelector('tr');
      item.columns = head ? Array.from(head.querySelectorAll('th,td')).map(textOf) : [];
      const bodyRows = el.querySelectorAll('tbody tr');
      item.rows = (bodyRows.length ? bodyRows.length : Math.max(0, el.querySelectorAll('tr').length - 1));
    }
    const isSubmit = (tag === 'button' && el.type === 'submit' && !!el.form)  // an unknown type is a submit too
      || (tag === 'input' && ['submit', 'image'].includes(type));
    if (isSubmit) item._submit = true;
    if (isSubmit && el.hasAttribute('formmethod')) item._submit_method = el.formMethod;
    const fi = formInfo(el.form || el.closest('form'));
    if (fi) item._form = fi;
    item._in_viewport = inViewport(el);
    elements.push(item);
  }

  const headings = Array.from(document.querySelectorAll('h1, h2, h3')).filter(isVisible).map(textOf).filter(Boolean).slice(0, 15);
  const alerts = Array.from(document.querySelectorAll('[role="alert"], [role="status"], .error, .flash'))
    .filter(isVisible).map(textOf).filter(Boolean).slice(0, 10);
  const dialogEls = Array.from(document.querySelectorAll('[role="dialog"], [role="alertdialog"], dialog[open]'))
    .filter(isVisible);
  const dialogs = dialogEls.map((d) => accName(d) || textOf(d).slice(0, 80));
  const main = document.querySelector('main') || document.body;
  let h1 = 5381, h2 = 52711;  // a short digest of the whole text: "did the page say anything new?"
  for (const ch of textOf(document.body || main)) {
    const c = ch.codePointAt(0);
    h1 = (Math.imul(h1, 33) ^ c) >>> 0;
    h2 = (Math.imul(h2, 31) + c) >>> 0;
  }
  const active = document.activeElement && document.activeElement !== document.body
    ? document.activeElement.getAttribute('data-ap-id') : null;
  return {
    url: location.href,
    title: document.title,
    elements,
    headings,
    alerts: [...new Set(alerts)],
    overlays: dialogs,
    overlay_texts: dialogEls.map((d) => textOf(d).slice(0, 2000)),  // for code only, never shown to the model
    text_excerpt: textOf(main).slice(0, args.maxText),
    focused: active,
    text_hash: h1.toString(16) + h2.toString(16),
    scroll_y: Math.round(window.scrollY),
    scroll_max: Math.max(0, Math.round(document.documentElement.scrollHeight - vh)),
    next_id: counter,
  };
}
