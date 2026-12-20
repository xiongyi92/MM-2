import { nextTick, ref, watch } from 'vue';
import DICT from './i18n/zh-en.json';

const EXACT = DICT.exact || {};
const PHRASES = DICT.phrases || {};
const CHARS = DICT.chars || {};
const PHRASE_KEYS = Object.keys(PHRASES).sort((a, b) => b.length - a.length);

const CN_RE = /[\u4e00-\u9fff]/;
const ATTRS = ['title', 'placeholder', 'aria-label', 'alt', 'data-tip', 'data-original-title'];

export const locale = ref(localStorage.getItem('cloudops_locale') === 'en' ? 'en' : 'zh');

const originalText = new WeakMap();
const lastText = new WeakMap();
const originalAttrs = new WeakMap();
const lastAttrs = new WeakMap();

let initialized = false;
let applying = false;
let observer = null;
let rawTitle = document.title || 'CloudOps';

function tidy(s) {
  return String(s)
    .replace(/[ \t]+/g, ' ')
    .replace(/\s+([,.;:!?)\]}])/g, '$1')
    .replace(/([([{])\s+/g, '$1')
    .replace(/\s+\/\s+/g, '/')
    .replace(/\s+'/g, "'")
    .replace("' ", "'")
    .replace(/([,;:])([A-Za-z0-9])/g, '$1 $2')
    .replace(/\.([A-Za-z])/g, '. $1')
    .replace(/\s{2,}/g, ' ')
    .trim();
}

function withSpace(part) {
  if (!part) return '';
  return /[\s,.;:!?)\]}'"，。！？；：]$/.test(part) ? part : part + ' ';
}

/** Translate a single string using exact matches first, then longest-phrase composition. */
export function translate(s) {
  if (s == null) return '';
  const text = String(s);
  if (locale.value === 'zh' || !CN_RE.test(text)) return text;
  const core = text.trim();
  if (EXACT[core]) {
    const start = text.indexOf(core);
    return text.slice(0, start) + EXACT[core] + text.slice(start + core.length);
  }

  let out = '';
  let i = 0;
  while (i < text.length) {
    let matched = false;
    for (const key of PHRASE_KEYS) {
      if (text.startsWith(key, i)) {
        out += withSpace(PHRASES[key]);
        i += key.length;
        matched = true;
        break;
      }
    }
    if (!matched) {
      const ch = text[i];
      if (CHARS[ch] !== undefined) out += withSpace(CHARS[ch]);
      else if (!CN_RE.test(ch)) out += ch;
      // Unknown Chinese characters are dropped so no untranslated text leaks through.
      i++;
    }
  }
  return tidy(out);
}

function isIgnored(el) {
  return !el || el.nodeType !== 1 ||
    ['SCRIPT', 'STYLE', 'NOSCRIPT', 'SVG', 'PATH'].includes(el.tagName) ||
    el.hasAttribute('data-i18n-ignore');
}

function translateTextNode(node) {
  const current = node.nodeValue || '';
  if (!current.trim()) return;
  const last = lastText.get(node);
  let source = current;
  if (originalText.has(node) && last === current) {
    source = originalText.get(node);
  } else {
    originalText.set(node, current);
  }
  const out = translate(source);
  if (out !== current) node.nodeValue = out;
  lastText.set(node, out);
}

function translateAttributes(el) {
  if (isIgnored(el)) return;
  let orig = originalAttrs.get(el);
  let last = lastAttrs.get(el);
  if (!orig) { orig = new Map(); originalAttrs.set(el, orig); }
  if (!last) { last = new Map(); lastAttrs.set(el, last); }

  for (const attr of ATTRS) {
    const current = el.getAttribute(attr);
    if (!current) continue;
    let source = current;
    if (orig.has(attr) && last.get(attr) === current) source = orig.get(attr);
    else orig.set(attr, current);
    const out = translate(source);
    if (out !== current) el.setAttribute(attr, out);
    last.set(attr, out);
  }
}

/** Walk the DOM and translate every text node and supported attribute in place. */
export function applyI18n(root = document.documentElement) {
  if (!root || applying) return;
  applying = true;
  try {
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_ELEMENT | NodeFilter.SHOW_TEXT, {
      acceptNode(node) {
        if (node.nodeType === 1) {
          return isIgnored(node) ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT;
        }
        const parent = node.parentElement;
        if (!parent || isIgnored(parent)) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      },
    });
    let node;
    while ((node = walker.nextNode())) {
      if (node.nodeType === Node.TEXT_NODE) translateTextNode(node);
      else translateAttributes(node);
    }
    updateTitle();
  } finally {
    applying = false;
  }
}

let scheduled = false;
function scheduleApply() {
  if (applying || scheduled) return;
  scheduled = true;
  nextTick(() => {
    scheduled = false;
    applyI18n();
  });
}

function onMutations(mutations) {
  if (applying) return;
  let dirty = false;
  for (const m of mutations) {
    if (m.type === 'childList' || m.type === 'characterData') { dirty = true; break; }
    if (m.type === 'attributes' && ATTRS.includes(m.attributeName)) { dirty = true; break; }
  }
  if (dirty) scheduleApply();
}

function updateTitle() {
  const next = translate(rawTitle);
  if (document.title !== next) document.title = next;
}

// In Chinese mode we only need the original text; translation runs on switch to 'en'.
// This keeps the observer from rewriting the DOM continuously in the default language.

/** Router calls this so the browser title follows the selected language. */
export function setRawTitle(title) {
  rawTitle = title || 'CloudOps';
  updateTitle();
}

export function setLocale(next) {
  const value = next === 'en' ? 'en' : 'zh';
  if (locale.value === value) return;
  locale.value = value;
  localStorage.setItem('cloudops_locale', value);
  document.documentElement.lang = value === 'en' ? 'en' : 'zh-CN';
  updateTitle();
  scheduleApply();
}

export function toggleLocale() {
  setLocale(locale.value === 'zh' ? 'en' : 'zh');
}

watch(locale, (value) => {
  document.documentElement.lang = value === 'en' ? 'en' : 'zh-CN';
  scheduleApply();
});

/** Start observing the document. Safe to call once at application bootstrap. */
export function initI18n() {
  if (initialized) return;
  initialized = true;
  document.documentElement.lang = locale.value === 'en' ? 'en' : 'zh-CN';
  observer = new MutationObserver(onMutations);
  observer.observe(document.documentElement, {
    childList: true,
    subtree: true,
    characterData: true,
    attributes: true,
    attributeFilter: ATTRS,
  });
  applyI18n();
}

export default {
  locale,
  translate,
  applyI18n,
  initI18n,
  setLocale,
  toggleLocale,
  setRawTitle,
};
