from __future__ import annotations

import io
import logging
import time
from pathlib import Path
from typing import Any

from PIL import Image

from wra.browser.contrast import contrast_ratio
from wra.browser.guard import guard_context
from wra.browser.models import MobileMenuProbe

logger = logging.getLogger(__name__)

SETTLE_MS = 600
CLICK_TIMEOUT_MS = 800
ANIMATION_CAP_MS = 1200
BUDGET_S = 4.0
TAP_BUDGET_S = 6.0
COVER_RECHECK_MS = 1000
FOCUS_CAP_MS = 1200
KEYBOARD_RESERVE_S = 1.0
DESKTOP_WIDTH = 1280
MIN_NAV_SECTIONS = 3
MIN_NAV_SCREENS = 3
MIN_SECTION_LINKS = 3
MIN_ICON_RATIO = 1.5
TOGGLE_MARGIN_PX = 4

_VISIBILITY_HELPERS = r"""
  const VW = innerWidth, VH = innerHeight;
  const clipRect = (el) => {
    const r = el.getBoundingClientRect();
    let L = r.left, T = r.top, R = r.right, B = r.bottom;
    for (let p = el.parentElement; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      const s = getComputedStyle(p);
      if (/(hidden|clip|auto|scroll)/.test(s.overflowX + ' ' + s.overflowY)) {
        const pr = p.getBoundingClientRect();
        L = Math.max(L, pr.left); T = Math.max(T, pr.top); R = Math.min(R, pr.right); B = Math.min(B, pr.bottom);
      }
    }
    return {L, T, R, B};
  };
  const shown = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    if (!el.checkVisibility({checkOpacity: true, checkVisibilityCSS: true})) return false;
    const c = clipRect(el);
    return (c.R - c.L) > 0.5 && (c.B - c.T) > 0.5;
  };
  const inView = (el) => {
    if (!shown(el)) return false;
    const c = clipRect(el);
    return Math.min(c.R, VW) - Math.max(c.L, 0) > 0.5 && Math.min(c.B, VH) - Math.max(c.T, 0) > 0.5;
  };
  const norm = (t) => (t || '').replace(/\s+/g, ' ').trim().toLowerCase();
  const HOME = /^(#|#top|\/|index\.html)$/;
"""

_TOGGLE_HELPERS = r"""
  const floating = (el) => { for (let e = el; e && e !== document.documentElement; e = e.parentElement) { const p = getComputedStyle(e).position; if (p === 'fixed' || p === 'sticky') return true; } return false; };
  const maybeToggle = (el) => {
    if (!shown(el)) return false;
    if (el.hasAttribute('aria-expanded') || el.hasAttribute('aria-controls')) return true;
    const role = el.getAttribute('role');
    if (!(el.hasAttribute('onclick') || ['BUTTON', 'SUMMARY', 'LABEL'].includes(el.tagName) || role === 'button')) return false;
    if (el.closest('header,nav,[role=navigation],[class*=header],[class*=nav],[id*=header],[id*=nav]') || floating(el)) return true;
    if (/menu|메뉴|nav|☰|≡/i.test(norm(el.textContent) + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '') + ' ' + (el.className && el.className.toString ? el.className.toString() : '') + ' ' + el.id)) return true;
    return el.tagName === 'LABEL' && !!el.control && el.control.type === 'checkbox';
  };
"""

DETECT_SCRIPT = (
    "() => {"
    + _VISIBILITY_HELPERS
    + _TOGGLE_HELPERS
    + r"""
  function selectorFor(el) {
    const tag = el.tagName.toLowerCase();
    if (el.id) return `${tag}#${CSS.escape(el.id)}`;
    if (el.classList.length) return `${tag}.${Array.from(el.classList).slice(0, 2).map(c => CSS.escape(c)).join('.')}`;
    return tag;
  }
  document.querySelectorAll('[data-wra-link],[data-wra-toggle]').forEach(e => { e.removeAttribute('data-wra-link'); e.removeAttribute('data-wra-toggle'); });
  const navEls = [...document.querySelectorAll('nav,[role=navigation]')].filter(n => !n.closest(document.querySelector('header') ? 'footer,main,section,article' : 'footer'));
  const outer = navEls.filter(n => !navEls.some(o => o !== n && o.contains(n)));
  const ok = (a) => {
    if (a.closest('footer')) return false;
    const idc = (a.className && a.className.toString ? a.className.toString() : '') + ' ' + a.id;
    if (/logo|brand/i.test(idc)) return false;
    return !!(norm(a.textContent) || a.querySelector('img,svg') || a.getAttribute('aria-label'));
  };
  const linksIn = (root, into) => { root.querySelectorAll('a[href]').forEach(a => { if (ok(a) && !into.includes(a)) into.push(a); }); return into; };
  const pool = [];
  outer.forEach(n => linksIn(n, pool));
  const headerOnly = !pool.length;
  if (headerOnly) linksIn(document, []).filter(a => a.closest('header')).forEach(a => pool.push(a));
  const linkSet = new Set(pool);
  const BAD = /theme|dark|light-?mode|lang|locale|search|cart|faq|accordion|modal|scroll|top/i;
  const MATCH = /menu|nav|burger|hamburger|toggle/i;
  const cands = [];
  const sel = 'button,[role=button],[aria-controls],[aria-expanded],label,summary,input[type=checkbox],a,div,span,i';
  document.querySelectorAll(sel).forEach(el => {
    if (linkSet.has(el) || el.tagName === 'LI') return;
    if (!inView(el)) return;
    const r = el.getBoundingClientRect();
    if (r.width > 200 || r.height > 120) return;
    if (el.querySelector('a[href]') && el.tagName !== 'BUTTON') return;
    const cls = (el.className && el.className.toString ? el.className.toString() : '');
    const idc = cls + ' ' + el.id;
    const lab = (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '');
    if (BAD.test(idc + ' ' + lab)) return;
    if (el.tagName === 'A') {
      const href = el.getAttribute('href') || '';
      const navigates = href !== '' && href !== '#' && href !== '#!' && !/^javascript:/i.test(href);
      const ownToggle = el.hasAttribute('aria-controls') || el.hasAttribute('aria-expanded') || /burger|toggle|menu-?btn|menu-?button/i.test(idc);
      if (!ownToggle && (navigates || /logo|brand/i.test(idc))) return;
    }
    const isBtn = el.tagName === 'BUTTON' || el.getAttribute('role') === 'button' || el.tagName === 'SUMMARY';
    const ctrl = el.getAttribute('aria-controls');
    const exp = el.hasAttribute('aria-expanded');
    const matchCls = MATCH.test(idc) && (isBtn || el.tagName === 'LABEL' || el.tagName === 'DIV' || el.tagName === 'SPAN' || el.tagName === 'I' || el.tagName === 'A');
    const txt = norm(el.textContent);
    const inHead = !!el.closest('header,nav,[class*=header],[class*=nav],[id*=header],[id*=nav]');
    const iconOnly = isBtn && inHead && (txt.length <= 2 || /^[☰≡⋮✕✖×x]$/.test(txt) || (el.querySelector('svg,i') && txt.length <= 2));
    const chk = el.tagName === 'LABEL' && el.control && el.control.type === 'checkbox';
    if (!(ctrl || exp || matchCls || iconOnly || chk)) return;
    if (el.tagName === 'A' && !(exp || ctrl || matchCls)) return;
    if ((el.tagName === 'DIV' || el.tagName === 'SPAN' || el.tagName === 'I') && !(isBtn || exp || ctrl || el.hasAttribute('tabindex') || /burger|hamburger|toggle|menu-?btn|menu-?button|nav-?btn/i.test(idc))) return;
    if (!inHead && !ctrl && !exp && !chk) return;
    let score = 0;
    if (ctrl) { score += 4; const t = document.getElementById(ctrl); if (t && (t.querySelector('a[href]') || linkSet.has(t))) score += 3; }
    if (exp) score += 3;
    if (matchCls) score += 2;
    if (chk) score += 2;
    if (iconOnly) score += 1;
    cands.push({el, score});
  });
  cands.sort((a, b) => b.score - a.score);
  const toggle = cands.length ? cands[0].el : null;
  if (toggle) toggle.setAttribute('data-wra-toggle', '1');
  let links = [];
  if (toggle) {
    const ctrl = toggle.getAttribute('aria-controls');
    const target = ctrl ? document.getElementById(ctrl) : null;
    if (target) linksIn(target, links);
    if (!links.length) { const h = toggle.closest('header'); if (h) outer.filter(n => h.contains(n)).forEach(n => linksIn(n, links)); }
    if (!links.length && outer.length) {
      const depth = (e) => { let d = 0; for (; e; e = e.parentElement) d++; return d; };
      const shared = (n) => { const up = new Set(); for (let e = toggle; e; e = e.parentElement) up.add(e); for (let e = n; e; e = e.parentElement) if (up.has(e)) return depth(e); return 0; };
      let best = null, bestDepth = -1;
      outer.forEach(n => { const d = shared(n); if (d > bestDepth && linksIn(n, []).length) { best = n; bestDepth = d; } });
      if (best) linksIn(best, links);
    }
  }
  const fromHeader = !toggle && !links.length && headerOnly;
  if (!links.length) links = pool;
  links.forEach((a, i) => a.setAttribute('data-wra-link', i));
  const real = links.filter(a => !HOME.test(a.getAttribute('href')));
  const hrefs = new Set(real.map(a => a.getAttribute('href')));
  const elsewhere = new Set([...document.querySelectorAll('a[href]')].filter(a => !a.closest('footer') && !links.includes(a) && hrefs.has(a.getAttribute('href')) && shown(a)).map(a => a.getAttribute('href')));
  const control = !toggle && ([...document.querySelectorAll('button,[role=button],summary,label,[aria-expanded],[aria-controls],[onclick]')].some(maybeToggle) || elsewhere.size * 2 > hrefs.size);
  return {links: links.length, real: real.length, visible: links.filter(inView).length, shown: real.filter(shown).length, control, fromHeader, toggle: toggle ? selectorFor(toggle) : null, aria: toggle ? toggle.getAttribute('aria-expanded') : null};
}"""
)

MISSING_NAV_SCRIPT = (
    "() => {"
    + _VISIBILITY_HELPERS
    + _TOGGLE_HELPERS
    + r"""
  const NOT_MENU = /위로|to-?top|back-?to-?top|scroll-?top|theme|dark-?mode|light-?mode|테마/i;
  const visibleEl = (el) => el.checkVisibility() && el.getBoundingClientRect().height > 0;
  const headed = [...document.querySelectorAll('section')].filter(s => !s.parentElement.closest('section') && visibleEl(s) && ![...s.querySelectorAll('h1')].some(visibleEl) && [...s.querySelectorAll('h2,h3')].some(visibleEl)).length;
  const sections = Math.max([...document.querySelectorAll('h2')].filter(visibleEl).length, headed);
  const allSections = document.querySelectorAll('h2').length;
  const targets = new Set();
  document.querySelectorAll('a[href^="#"]').forEach(a => {
    const href = a.getAttribute('href');
    if (href === '#' || href === '#top') return;
    let id = href.slice(1);
    try { id = decodeURIComponent(id); } catch (e) {}
    const target = document.getElementById(id);
    const inside = target ? target.querySelectorAll('h2').length : 0;
    if (inside >= 2 && inside * 2 > allSections) return;
    targets.add(href);
  });
  const pages = new Set();
  document.querySelectorAll('a[href]').forEach(a => {
    const href = (a.getAttribute('href') || '').trim();
    if (href && !href.startsWith('#') && !href.startsWith('//') && !/^[a-z][a-z0-9+.-]*:/i.test(href)) pages.add(href);
  });
  const describe = (el) => [el.textContent, el.getAttribute('aria-label'), el.getAttribute('title'), el.className && el.className.toString ? el.className.toString() : '', el.id].join(' ');
  const pointer = [...document.querySelectorAll('li,span')].filter(el => shown(el) && getComputedStyle(el).cursor === 'pointer' && !(el.parentElement && getComputedStyle(el.parentElement).cursor === 'pointer') && !el.closest('a,button'));
  const control = [...document.querySelectorAll('button,[role=button],summary,label,[aria-expanded],[aria-controls],[onclick]')].some(el => maybeToggle(el) && !NOT_MENU.test(describe(el)))
    || [...document.querySelectorAll('select')].some(shown)
    || [...document.querySelectorAll('button,[role=button],[role=tab]')].filter(el => shown(el) && !NOT_MENU.test(describe(el))).length >= 3
    || pointer.filter(el => !pointer.some(o => o !== el && o.contains(el))).length >= 3;
  let counted = sections;
  if (sections === 3) {
    const top = [...document.querySelectorAll('section')].filter(s => !s.parentElement.closest('section') && visibleEl(s));
    const h1 = [...document.querySelectorAll('h1')].find(visibleEl);
    const hero = top[0] && !(h1 && !top[0].contains(h1) && (h1.compareDocumentPosition(top[0]) & Node.DOCUMENT_POSITION_FOLLOWING)) ? top[0] : null;
    const body = (el) => !el.closest('footer,[role=contentinfo]') && !(hero && hero.contains(el));
    counted = Math.max([...document.querySelectorAll('h2')].filter(el => visibleEl(el) && body(el)).length, top.filter(s => body(s) && ![...s.querySelectorAll('h1')].some(visibleEl) && [...s.querySelectorAll('h2,h3')].some(visibleEl)).length);
  }
  const inHeader = [...targets].filter(href => [...document.querySelectorAll('header a[href]')].some(a => a.getAttribute('href') === href)).length;
  return {height: document.documentElement.scrollHeight, sections: counted, targets: targets.size, inHeader, pages: pages.size, control};
}"""
)

SHOWN_SCRIPT = (
    "() => {"
    + _VISIBILITY_HELPERS
    + "  return [...document.querySelectorAll('[data-wra-link]')].filter(a => !HOME.test(a.getAttribute('href')) && shown(a)).length;\n}"
)

STATE_SCRIPT = (
    "() => {"
    + _VISIBILITY_HELPERS
    + r"""
  const links = [...document.querySelectorAll('[data-wra-link]')];
  const toggle = document.querySelector('[data-wra-toggle]');
  let visible = 0, offscreenTop = null;
  links.forEach(a => {
    if (inView(a)) { visible++; return; }
    if (shown(a)) { const top = Math.round(a.getBoundingClientRect().top); offscreenTop = offscreenTop === null ? top : Math.min(offscreenTop, top); }
  });
  return {visible, offscreenTop, aria: toggle ? toggle.getAttribute('aria-expanded') : null};
}"""
)

SNAPSHOT_SCRIPT = (
    "() => {"
    + _VISIBILITY_HELPERS
    + r"""
  document.querySelectorAll('[data-wra-seen]').forEach(e => e.removeAttribute('data-wra-seen'));
  document.querySelectorAll('a[href]').forEach(a => { if (inView(a)) a.setAttribute('data-wra-seen', '1'); });
}"""
)

RETARGET_SCRIPT = (
    "() => {"
    + _VISIBILITY_HELPERS
    + r"""
  const tracked = [...document.querySelectorAll('[data-wra-link]')];
  const want = new Set(tracked.map(a => a.getAttribute('href')).filter(h => !HOME.test(h)));
  const fresh = [...document.querySelectorAll('a[href]')].filter(a => !a.hasAttribute('data-wra-seen') && !a.hasAttribute('data-wra-link') && !a.closest('footer') && inView(a));
  const got = new Set(fresh.map(a => a.getAttribute('href')).filter(h => want.has(h)));
  if (!want.size || got.size * 2 < want.size) return 0;
  tracked.forEach(a => a.removeAttribute('data-wra-link'));
  fresh.forEach((a, i) => a.setAttribute('data-wra-link', i));
  return fresh.length;
}"""
)

COVERED_LINKS_SCRIPT = (
    "async (scroll) => {"
    + _VISIBILITY_HELPERS
    + r"""
  const hidden = (a) => {
    if (!inView(a)) return false;
    const c = clipRect(a);
    let tried = false;
    const reached = [...a.getClientRects()].some(r => {
      const left = Math.max(r.left, c.L, 0), right = Math.min(r.right, c.R, VW), top = Math.max(r.top, c.T, 0), bottom = Math.min(r.bottom, c.B, VH);
      if (right - left <= 0.5 || bottom - top <= 0.5) return false;
      tried = true;
      const hit = document.elementFromPoint((left + right) / 2, (top + bottom) / 2);
      return !!hit && (a.contains(hit) || (hit !== document.body && hit !== document.documentElement && hit.contains(a)));
    });
    return tried && !reached;
  };
  let covered = [...document.querySelectorAll('[data-wra-link]')].filter(hidden);
  if (scroll && covered.length) {
    const mute = (e) => e.stopImmediatePropagation();
    addEventListener('scroll', mute, true);
    covered = covered.filter(a => {
      const saved = [];
      for (let e = a.parentElement; e; e = e.parentElement) saved.push([e, e.scrollLeft, e.scrollTop]);
      const x = scrollX, y = scrollY;
      a.scrollIntoView({block: 'center', inline: 'nearest', behavior: 'instant'});
      const still = hidden(a);
      saved.forEach(([e, left, top]) => { if (e.scrollLeft !== left || e.scrollTop !== top) e.scrollTo({left, top, behavior: 'instant'}); });
      scrollTo({left: x, top: y, behavior: 'instant'});
      return still;
    });
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
    removeEventListener('scroll', mute, true);
  }
  const first = covered[0];
  return {count: covered.length, text: first ? (first.textContent || first.getAttribute('aria-label') || '').replace(/[\s`]+/g, ' ').trim().slice(0, 40) : null};
}"""
)

CLOSE_SCRIPT = (
    "() => {"
    + _VISIBILITY_HELPERS
    + r"""
  document.querySelectorAll('[data-wra-close]').forEach(e => e.removeAttribute('data-wra-close'));
  const links = [...document.querySelectorAll('[data-wra-link]')].filter(inView);
  const toggle = document.querySelector('[data-wra-toggle]');
  const zone = new Set();
  links.forEach(a => { let e = a; for (let i = 0; i < 5 && e && e !== document.body && e.tagName !== 'MAIN'; i++, e = e.parentElement) zone.add(e); });
  const linkSet = new Set(links);
  const CLOSE = /close|dismiss/i;
  for (const el of document.querySelectorAll('button,[role=button],a,div,span,i')) {
    if (el === toggle || linkSet.has(el) || !inView(el)) continue;
    if (![...zone].some(z => z !== el && z.contains(el))) continue;
    const idc = (el.className && el.className.toString ? el.className.toString() : '') + ' ' + el.id + ' ' + (el.getAttribute('aria-label') || '') + ' ' + (el.getAttribute('title') || '');
    const txt = norm(el.textContent);
    const isButton = el.tagName === 'BUTTON' || el.getAttribute('role') === 'button';
    if (!(CLOSE.test(idc) || (isButton && el.getAttribute('aria-expanded') === 'true') || /^(close|[✕✖×x])$/.test(txt))) continue;
    if (el.querySelector('a[href]')) continue;
    const r = el.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    if (!(hit && (hit === el || el.contains(hit)))) continue;
    el.setAttribute('data-wra-close', '1');
    return true;
  }
  return false;
}"""
)

CLOSED_FOCUS_SCRIPT = (
    "async (cap) => {"
    + _VISIBILITY_HELPERS
    + r"""
  const links = [...document.querySelectorAll('[data-wra-link]')].filter(a => !HOME.test(a.getAttribute('href')) && !a.closest('footer') && a.tabIndex >= 0 && !inView(a));
  if (!links.length) return 0;
  const style = document.createElement('style');
  style.textContent = '*{scroll-behavior:auto!important}';
  document.head.appendChild(style);
  const x = scrollX, y = scrollY, until = performance.now() + cap;
  const frames = () => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  const moving = () => document.getAnimations().filter(a => a.effect && a.effect.getComputedTiming().endTime !== Infinity).map(a => a.finished.catch(() => null));
  let count = 0;
  for (const a of links) {
    if (performance.now() >= until) break;
    a.focus();
    if (document.activeElement !== a) continue;
    await frames();
    let done = true;
    if (!inView(a)) done = await Promise.race([Promise.all(moving()).then(() => true), new Promise(r => setTimeout(r, until - performance.now(), false))]);
    if (done && !inView(a)) count++;
    a.blur();
  }
  scrollTo(x, y);
  style.remove();
  return count;
}"""
)

TAP_LINK_SCRIPT = (
    "() => {"
    + _VISIBILITY_HELPERS
    + r"""
  const link = [...document.querySelectorAll('[data-wra-link]')].find(a => {
    const href = a.getAttribute('href') || '';
    return href.length > 1 && href.startsWith('#') && !HOME.test(href) && inView(a) && document.getElementById(href.slice(1));
  });
  if (link) link.setAttribute('data-wra-tap', '1');
  return !!link;
}"""
)

COVERED_TARGET_SCRIPT = (
    "() => {"
    + _VISIBILITY_HELPERS
    + r"""
  const tapped = document.querySelector('[data-wra-tap]');
  const target = tapped && document.getElementById(tapped.getAttribute('href').slice(1));
  if (!target) return null;
  const heading = target.matches('h1,h2,h3,h4') ? target : target.querySelector('h1,h2,h3,h4');
  const links = [...document.querySelectorAll('[data-wra-link]')];
  const visible = links.filter(inView);
  if (!heading || visible.length * 2 < links.length) return null;
  const range = document.createRange();
  range.selectNodeContents(heading);
  const r = range.getBoundingClientRect();
  const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
  if (!hit || heading.contains(hit)) return null;
  const covers = visible.some(a => {
    if (a.contains(hit)) return true;
    for (let e = a.parentElement; e && e !== document.body && !e.contains(heading); e = e.parentElement) {
      if (/fixed|absolute|sticky/.test(getComputedStyle(e).position) && e.contains(hit)) return true;
    }
    return false;
  });
  return covers ? (heading.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60) : null;
}"""
)

UNNAMED_SCRIPT = r"""() => {
  const mark = document.querySelector('[data-wra-toggle]');
  if (!mark) return false;
  const el = mark.tagName === 'INPUT' ? mark : mark.closest('button,[role=button],label,summary,a') || mark;
  const text = (e) => !!e && !!(e.textContent || '').trim();
  const attr = (e, name) => !!(e.getAttribute(name) || '').trim();
  const named = (e) => text(e) || attr(e, 'aria-label') || attr(e, 'title') || attr(e, 'alt') || [...e.querySelectorAll('[aria-label],[title],img[alt]')].some(c => attr(c, 'aria-label') || attr(c, 'title') || attr(c, 'alt'));
  const by = (el.getAttribute('aria-labelledby') || '').split(/\s+/).some(id => text(document.getElementById(id)));
  const value = el.tagName === 'INPUT' && el.type !== 'checkbox' && attr(el, 'value');
  return !(named(el) || by || value || [...(el.labels || [])].some(named) || (el.control && attr(el.control, 'aria-label')));
}"""

DUPLICATE_SCRIPT = (
    "() => {"
    + _VISIBILITY_HELPERS
    + r"""
  const hrefs = (list) => new Set(list.filter(a => !a.closest('footer')).map(a => a.getAttribute('href')).filter(h => !HOME.test(h)));
  const revealed = hrefs([...document.querySelectorAll('a[href]:not([data-wra-seen])')].filter(inView));
  const already = hrefs([...document.querySelectorAll('a[data-wra-seen]')].filter(a => a.closest('header,nav,[role=navigation]')));
  const count = [...revealed].filter(h => already.has(h)).length;
  return count >= 3 && count * 2 >= revealed.size ? count : 0;
}"""
)

REVEALS_NAV_SCRIPT = (
    "() => {"
    + _VISIBILITY_HELPERS
    + r"""
  const tracked = [...document.querySelectorAll('[data-wra-link]')];
  const want = new Set(tracked.map(a => a.getAttribute('href')).filter(h => !HOME.test(h)));
  const isNav = (a) => !a.closest('footer') && (want.has(a.getAttribute('href')) || !!a.closest('nav,[role=navigation]'));
  if ([...document.querySelectorAll('a[href]:not([data-wra-seen])')].some(a => isNav(a) && inView(a))) return true;
  const toggle = document.querySelector('[data-wra-toggle]');
  const ctrl = toggle && toggle.getAttribute('aria-controls');
  const target = ctrl ? document.getElementById(ctrl) : null;
  return !!target && [...target.querySelectorAll('a[href]')].some(isNav);
}"""
)

HEADER_COVER_SCRIPT = (
    "async () => {"
    + _VISIBILITY_HELPERS
    + r"""
  const tapped = document.querySelector('[data-wra-tap]');
  const target = tapped && document.getElementById(tapped.getAttribute('href').slice(1));
  if (!target) return null;
  const heading = [target, ...target.querySelectorAll('h1,h2,h3,h4')].find(h => { const b = h.getBoundingClientRect(); return h.matches('h1,h2,h3,h4') && b.width > 2 && b.height > 2 && shown(h); });
  const links = [...document.querySelectorAll('[data-wra-link]')];
  if (!heading || links.filter(inView).length * 2 >= links.length) return null;
  const until = performance.now() + 1000;
  for (let y = null; y !== scrollY && performance.now() < until;) { y = scrollY; await new Promise(r => setTimeout(r, 100)); }
  const range = document.createRange();
  range.selectNodeContents(heading);
  const r = range.getBoundingClientRect();
  if (r.height <= 0) return null;
  const pinned = (el) => { for (let e = el; e && e !== document.body && e !== document.documentElement; e = e.parentElement) if (/fixed|sticky/.test(getComputedStyle(e).position)) return true; return false; };
  const covers = [...document.querySelectorAll('header,nav,[role=banner],[class*=header],[class*=nav]')].some(h => {
    if (h.contains(heading) || !shown(h) || !pinned(h)) return false;
    const b = h.getBoundingClientRect();
    const top = Math.max(r.top, b.top, 0), bottom = Math.min(r.bottom, b.bottom);
    if (b.top > 1 || b.bottom > VH / 2 || bottom - top < r.height / 2) return false;
    const hit = document.elementFromPoint(r.left + r.width / 2, (top + bottom) / 2);
    return !!hit && h.contains(hit);
  });
  return covers ? (heading.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60) : null;
}"""
)

ANIMATIONS_SCRIPT = """(cap) => Promise.race([
  Promise.all(document.getAnimations().filter(a => { try { return a.effect.getComputedTiming().endTime !== Infinity; } catch (e) { return false; } }).map(a => a.finished.then(() => null, () => null))).then(() => null),
  new Promise(resolve => setTimeout(resolve, cap)),
])"""

COVERED_SCRIPT = "() => { const t = document.querySelector('[data-wra-toggle]'); const r = t.getBoundingClientRect(); const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2); return !(hit && (hit === t || t.contains(hit))); }"

FOCUS_SCRIPT ="() => { const el = document.querySelector('[data-wra-toggle]'); if (!el) return false; el.focus(); return document.activeElement === el; }"


TAB_START_SCRIPT = (
    "() => {"
    + _VISIBILITY_HELPERS
    + r"""
  const toggle = document.querySelector('[data-wra-toggle]');
  if (!toggle || document.activeElement !== toggle) return null;
  const links = [...document.querySelectorAll('[data-wra-link]')].filter(shown);
  if (!links.length || links.some(a => toggle.compareDocumentPosition(a) & Node.DOCUMENT_POSITION_FOLLOWING)) return null;
  if (links.every(a => a.getAttribute('role') === 'menuitem' || a.tabIndex < 0)) return null;
  return [scrollX, scrollY];
}"""
)

TAB_ON_LINK_SCRIPT = "() => !!(document.activeElement && document.activeElement.closest('[data-wra-link]'))"

TAB_RESTORE_SCRIPT = "([x, y]) => { const t = document.querySelector('[data-wra-toggle]'); if (t) t.focus({preventScroll: true}); scrollTo({left: x, top: y, behavior: 'instant'}); }"


def _settle(page) -> None:
    page.wait_for_timeout(SETTLE_MS)
    try:
        page.evaluate(ANIMATIONS_SCRIPT, ANIMATION_CAP_MS)
    except Exception:
        logger.debug("Menu probe animation wait failed")


def _load(page, page_url: str, timeout_ms: int) -> None:
    page.goto(page_url, wait_until="domcontentloaded", timeout=timeout_ms)
    try:
        page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 2000))
    except Exception:
        logger.debug("Menu probe networkidle timeout")
    _settle(page)


def _close_menu(page, toggle) -> tuple[str | None, bool]:
    try:
        if not page.evaluate(COVERED_SCRIPT):
            toggle.click()
            return None, False
    except Exception as exc:
        logger.debug("Menu probe second click failed: error=%s", exc)
    try:
        if not page.evaluate(CLOSE_SCRIPT):
            return "the toggle is covered by the open menu and the menu has no close control", True
        page.locator("[data-wra-close]").first.click()
    except Exception as exc:
        logger.debug("Menu probe close control failed: error=%s", exc)
        return "the menu's close control cannot be tapped", True
    return None, True


def _hidden_nav_probe(page, found: dict[str, Any], viewport: dict[str, int]) -> MobileMenuProbe | None:
    if not found["real"] or found["shown"] or found["control"]:
        return None
    page.set_viewport_size({"width": DESKTOP_WIDTH, "height": viewport["height"]})
    _settle(page)
    if page.evaluate(SHOWN_SCRIPT) * 2 < found["real"]:
        return None
    return MobileMenuProbe(toggle=None, width=viewport["width"], opened=False, keyboard_opened=False, reason="the navigation links are hidden and the page has no menu button")


def _missing_nav_probe(page, viewport: dict[str, int]) -> MobileMenuProbe | None:
    found: dict[str, Any] = page.evaluate(MISSING_NAV_SCRIPT)
    if found["sections"] < MIN_NAV_SECTIONS or found["height"] < MIN_NAV_SCREENS * viewport["height"]:
        return None
    if found["sections"] == MIN_NAV_SECTIONS and found["inHeader"] >= 2:
        return None
    if found["targets"] >= MIN_SECTION_LINKS or found["pages"] or found["control"]:
        return None
    return MobileMenuProbe(toggle=None, width=viewport["width"], opened=False, keyboard_opened=False, nav_missing=True, sections=found["sections"], reason="the page has no navigation links and no menu button")


TOGGLE_BOX_SCRIPT = """() => {
  const mark = document.querySelector('[data-wra-toggle]');
  const el = mark.tagName === 'INPUT' ? (mark.labels || [])[0] || mark : mark.closest('button,[role=button],label,summary,a') || mark;
  const r = el.getBoundingClientRect();
  return {x: r.x, y: r.y, width: r.width, height: r.height};
}"""


def _toggle_invisible(page) -> bool:
    try:
        box = page.evaluate(TOGGLE_BOX_SCRIPT)
        size = page.viewport_size
        if not box or box["width"] < 1 or box["height"] < 1 or box["x"] < 0 or box["y"] < 0 or box["x"] + box["width"] > size["width"] or box["y"] + box["height"] > size["height"]:
            return False
        # The mark can be a lone icon bar, one solid colour, so its surroundings count too.
        left, top = max(box["x"] - TOGGLE_MARGIN_PX, 0), max(box["y"] - TOGGLE_MARGIN_PX, 0)
        right, bottom = min(box["x"] + box["width"] + TOGGLE_MARGIN_PX, size["width"]), min(box["y"] + box["height"] + TOGGLE_MARGIN_PX, size["height"])
        image = Image.open(io.BytesIO(page.screenshot(clip={"x": left, "y": top, "width": right - left, "height": bottom - top}))).convert("RGB")
        colors = image.getcolors(image.width * image.height)
        dominant = max(colors)[1]
        return max(contrast_ratio(color, dominant) for _, color in colors) < MIN_ICON_RATIO
    except Exception as exc:
        logger.debug("Menu probe toggle visibility check failed: error=%s", exc)
        return False


MENU_BUTTON_SCRIPT = r"""() => {
  const mark = document.querySelector('[data-wra-toggle]');
  const el = mark.tagName === 'INPUT' ? (mark.labels || [])[0] || mark : mark.closest('button,[role=button],label,summary,a') || mark;
  const ctrl = mark.getAttribute('aria-controls') || el.getAttribute('aria-controls');
  const target = ctrl ? document.getElementById(ctrl) : null;
  if (target) return target.matches('[data-wra-link]') || !!target.querySelector('[data-wra-link]');
  const name = [el.textContent, el.getAttribute('aria-label'), el.getAttribute('title')].join(' ').replace(/\s+/g, ' ').trim();
  const ids = [el, mark].map(e => (e.getAttribute('class') || '') + ' ' + e.id).join(' ');
  const OTHER = /search|theme|dark|light-?mode|lang|locale|cart|notice|notif|alert|login|account|share|검색|찾기|테마|다크|라이트|언어|장바구니|공지|알림|로그인|계정|공유/i;
  const MENU = /menu|nav|burger|메뉴|내비|네비|목차|[☰≡]/i;
  if (OTHER.test(name + ' ' + ids)) return false;
  if (MENU.test(name)) return true;
  const words = name.replace(/open|close|toggle|expand|button|열기|닫기|펼치기|접기|토글|버튼/gi, '');
  return !/\p{L}{2,}/u.test(words) && MENU.test(ids);
}"""


def _links_hidden(page, links: int, scroll: list[float]) -> bool:
    # A re-rendered list or a scrolled page also drops the in-view count without any menu closing.
    return page.evaluate(STATE_SCRIPT)["visible"] * 2 < links and page.locator("[data-wra-link]").count() >= links and page.evaluate("() => [scrollX, scrollY]") == scroll


def _visible_links_probe(page, toggle_selector: str, links: int, viewport: dict[str, int]) -> MobileMenuProbe | None:
    invisible = _toggle_invisible(page)
    unnamed = page.evaluate(UNNAMED_SCRIPT)
    duplicates = 0
    reveals = False
    open_on_load = False
    try:
        start_url = page.url.split("#")[0]
        scroll = page.evaluate("() => [scrollX, scrollY]")
        page.evaluate(SNAPSHOT_SCRIPT)
        is_menu = page.evaluate(MENU_BUTTON_SCRIPT)
        toggle = page.locator("[data-wra-toggle]").first
        toggle.click()
        _settle(page)
        if page.url.split("#")[0] == start_url:
            duplicates = page.evaluate(DUPLICATE_SCRIPT)
            reveals = page.evaluate(REVEALS_NAV_SCRIPT)
            open_on_load = is_menu and _links_hidden(page, links, scroll)
            if is_menu and not open_on_load:
                toggle.click()
                _settle(page)
                open_on_load = page.url.split("#")[0] == start_url and _links_hidden(page, links, scroll)
    except Exception as exc:
        logger.debug("Menu probe visible links check failed: error=%s", exc)
    unnamed = unnamed and (reveals or open_on_load)
    invisible = invisible and (reveals or open_on_load)
    if not unnamed and not duplicates and not open_on_load and not invisible:
        return None
    return MobileMenuProbe(toggle=toggle_selector, width=viewport["width"], opened=True, toggle_unnamed=unnamed, duplicate_links=duplicates, open_on_load=open_on_load, toggle_invisible=invisible)


def _tab_skips_menu(page) -> tuple[bool, bool]:
    """Whether Tab from the toggle of a just-opened menu misses every menu link, and whether the menu is still open."""
    skips = False
    still_open = True
    try:
        scroll = page.evaluate(TAB_START_SCRIPT)
        if scroll is not None:
            page.wait_for_timeout(SETTLE_MS)
            scroll = page.evaluate(TAB_START_SCRIPT)
        if scroll is None:
            return skips, still_open
        try:
            for _ in range(3):
                page.keyboard.press("Tab")
                if page.evaluate(TAB_ON_LINK_SCRIPT):
                    break
            else:
                skips = True
        finally:
            page.evaluate(TAB_RESTORE_SCRIPT, scroll)
            _settle(page)
            state = page.evaluate(STATE_SCRIPT)
            links = page.locator("[data-wra-link]").count()
            still_open = state["visible"] * 2 >= links
            if not still_open:
                page.keyboard.press("Enter")
                _settle(page)
                still_open = page.evaluate(STATE_SCRIPT)["visible"] * 2 >= links
    except Exception as exc:
        logger.debug("Menu probe tab check failed: error=%s", exc)
        skips = False
    return skips, still_open


def probe_mobile_menu(browser, page_url: str, allowed_root: Path, timeout_ms: int, viewport: dict[str, int]) -> MobileMenuProbe | None:
    context = None
    try:
        started = time.monotonic()
        context = browser.new_context(viewport=viewport)
        guard_context(context, allowed_root)
        context.set_default_timeout(CLICK_TIMEOUT_MS)
        page = context.new_page()
        _load(page, page_url, min(timeout_ms, int(BUDGET_S * 1000)))
        found: dict[str, Any] = page.evaluate(DETECT_SCRIPT)
        links = found["links"]
        if links and not found["toggle"]:
            if found["fromHeader"] and found["shown"]:
                return _missing_nav_probe(page, viewport)
            return _hidden_nav_probe(page, found, viewport)
        if not links and not found["toggle"]:
            return _missing_nav_probe(page, viewport)
        if not links:
            return None
        if found["visible"] * 2 >= links:
            return _visible_links_probe(page, found["toggle"], links, viewport)
        is_open = lambda state: state["visible"] * 2 >= links
        aria: list[tuple[str | None, bool]] = [(found["aria"], False)]
        reason = None
        toggle = page.locator("[data-wra-toggle]").first
        start_url = page.url.split("#")[0]
        closed_focus_links = 0
        invisible = _toggle_invisible(page)
        unnamed = page.evaluate(UNNAMED_SCRIPT)
        duplicates = 0
        covered_links: dict[str, Any] = {"count": 0, "text": None}

        try:
            page.evaluate(SNAPSHOT_SCRIPT)
            toggle.click()
            _settle(page)
            if page.url.split("#")[0] != start_url:
                return None
            state = page.evaluate(STATE_SCRIPT)
            opened = is_open(state)
            if not opened:
                moved = page.evaluate(RETARGET_SCRIPT)
                if moved:
                    links = moved
                    state = page.evaluate(STATE_SCRIPT)
                    opened = is_open(state)
            aria.append((state["aria"], opened))
            if opened:
                duplicates = page.evaluate(DUPLICATE_SCRIPT)
            if not opened:
                reason = f"links open outside the viewport (top y={state['offscreenTop']})" if state["offscreenTop"] is not None else "links stay hidden"
        except Exception as exc:
            logger.debug("Menu probe click failed: error=%s", exc)
            opened = False
            reason = "toggle cannot be clicked"

        closed = None
        via_control = False
        if opened and time.monotonic() - started < BUDGET_S:
            cover_started = time.monotonic()
            try:
                first = page.evaluate(COVERED_LINKS_SCRIPT, False)
                if first["count"]:
                    page.wait_for_timeout(COVER_RECHECK_MS)
                    covered_links = page.evaluate(COVERED_LINKS_SCRIPT, True)
            except Exception as exc:
                logger.debug("Menu probe covered links check failed: error=%s", exc)
            started += time.monotonic() - cover_started
        if opened:
            blocked, via_control = _close_menu(page, toggle)
            if blocked is not None:
                closed = False
                reason = blocked
            else:
                _settle(page)
                state = page.evaluate(STATE_SCRIPT)
                closed = not is_open(state)
                aria.append((state["aria"], not closed))
                if not closed:
                    reason = "links stay visible after tapping the toggle again"
                else:
                    focus_started = time.monotonic()
                    try:
                        closed_focus_links = page.evaluate(CLOSED_FOCUS_SCRIPT, FOCUS_CAP_MS)
                    except Exception as exc:
                        logger.debug("Menu probe closed focus check failed: error=%s", exc)
                    started += time.monotonic() - focus_started

        keyboard_opened = None
        tab_skips_menu = False
        menu_still_open = True
        if (not opened or closed) and time.monotonic() - started < BUDGET_S - KEYBOARD_RESERVE_S:
            try:
                if page.evaluate(FOCUS_SCRIPT):
                    page.evaluate(SNAPSHOT_SCRIPT)
                    page.keyboard.press("Enter")
                    _settle(page)
                    state = page.evaluate(STATE_SCRIPT)
                    keyboard_opened = is_open(state)
                    if not keyboard_opened:
                        moved = page.evaluate(RETARGET_SCRIPT)
                        if moved:
                            links = moved
                            state = page.evaluate(STATE_SCRIPT)
                            keyboard_opened = is_open(state)
                    aria.append((state["aria"], keyboard_opened))
                    if keyboard_opened and time.monotonic() - started < BUDGET_S:
                        tab_started = time.monotonic()
                        tab_skips_menu, menu_still_open = _tab_skips_menu(page)
                        started += time.monotonic() - tab_started
                    if not keyboard_opened:
                        reason = reason or ("the toggle does not reopen the menu after closing it" if via_control else "Enter does not open the menu")
                else:
                    keyboard_opened = False
                    reason = reason or "toggle not focusable"
            except Exception as exc:
                logger.debug("Menu probe keyboard step failed: error=%s", exc)

        covered_heading = None
        header_covered_heading = None
        if menu_still_open and time.monotonic() - started < BUDGET_S:
            try:
                if page.evaluate(TAP_LINK_SCRIPT):
                    page.locator("[data-wra-tap]").first.click()
                    _settle(page)
                    covered = page.evaluate(COVERED_TARGET_SCRIPT)
                    under_header = page.evaluate(HEADER_COVER_SCRIPT)
                    if (covered is not None or under_header is not None) and time.monotonic() - started < TAP_BUDGET_S - COVER_RECHECK_MS / 1000:
                        page.wait_for_timeout(COVER_RECHECK_MS)
                        covered_heading = page.evaluate(COVERED_TARGET_SCRIPT)
                        header_covered_heading = page.evaluate(HEADER_COVER_SCRIPT)
            except Exception as exc:
                logger.debug("Menu probe link tap failed: error=%s", exc)

        present = [(label, visible) for label, visible in aria if label is not None]
        return MobileMenuProbe(
            toggle=found["toggle"],
            width=viewport["width"],
            opened=opened,
            closed=closed,
            keyboard_opened=keyboard_opened,
            aria_mismatch=any((label == "true") != visible for label, visible in present) if present else None,
            reason=reason,
            closed_focus_links=closed_focus_links,
            covered_heading=covered_heading,
            toggle_unnamed=unnamed,
            duplicate_links=duplicates,
            header_covered_heading=header_covered_heading,
            tab_skips_menu=tab_skips_menu,
            toggle_invisible=invisible,
            covered_links=covered_links["count"],
            covered_link_text=covered_links["text"],
        )
    except Exception as exc:
        logger.debug("Mobile menu probe failed: error=%s", exc)
        return None
    finally:
        if context is not None:
            try:
                context.close()
            except Exception:
                logger.debug("Menu probe context close failed")
