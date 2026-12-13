 // ===== КЭШ =====
const CACHE_KEY = 'gemini_translation_cache';
const CACHE_TTL = 7 * 24 * 60 * 60 * 1000;
let isCacheEnabled = true;

chrome.storage.local.get(['geminiUseCache'], (res) => {
  if (res.geminiUseCache !== undefined) isCacheEnabled = res.geminiUseCache;
});

function getCache() {
  try {
    const data = JSON.parse(localStorage.getItem(CACHE_KEY) || '{}');
    const now = Date.now();
    for (const key in data) { if (data[key].expiry && data[key].expiry < now) delete data[key]; }
    return data;
  } catch { return {}; }
}

function setCacheEntry(originalText, translatedText, lang = 'ru') {
  if (!isCacheEnabled) return;
  const cache = getCache();
  cache[`${originalText}_${lang}`] = { translation: translatedText, expiry: Date.now() + CACHE_TTL };
  localStorage.setItem(CACHE_KEY, JSON.stringify(cache));
}

function getCachedTranslation(originalText, lang = 'ru') {
  if (!isCacheEnabled) return null;
  return getCache()[`${originalText}_${lang}`]?.translation || null;
}

// ===== АНИМАЦИИ =====
let animationType = 'quantum';
chrome.storage.local.get(['geminiAnimation'], (res) => {
  if (res.geminiAnimation) animationType = res.geminiAnimation;
});

function runAnimation() {
  const wave = document.createElement('div');
  wave.className = animationType === 'rainbow' ? 'gemini-rainbow-wave' : 'gemini-quantum-wave';
  document.body.appendChild(wave);
  setTimeout(() => wave.remove(), 1800);
}

let starsContainer = null;
function createStars() {
  if (starsContainer) return;
  starsContainer = document.createElement('div');
  starsContainer.className = 'gemini-stars-container';
  document.body.appendChild(starsContainer);
  for (let i = 0; i < 50; i++) {
    const star = document.createElement('div');
    star.className = 'gemini-star';
    const size = 1 + Math.random() * 3;
    star.style.width = size + 'px';
    star.style.height = size + 'px';
    star.style.left = Math.random() * 100 + '%';
    star.style.top = Math.random() * 100 + '%';
    star.style.setProperty('--duration', 5 + Math.random() * 8 + 's');
    star.style.animationDelay = (Math.random() * 5) + 's';
    starsContainer.appendChild(star);
  }
}

function updateStars(active) {
  if (!starsContainer) return;
  starsContainer.classList.toggle('active', active);
}

// ===== ПЕРЕВОД =====
function translateText(text, targetLang = 'ru') {
  return new Promise((resolve, reject) => {
    if (isCacheEnabled) {
      const cached = getCachedTranslation(text, targetLang);
      if (cached) return resolve(cached);
    }
    chrome.runtime.sendMessage({
      action: "fetch_translation",
      text: text,
      targetLang: targetLang
    }, (response) => {
      if (chrome.runtime.lastError || !response || !response.success) {
        reject('Ошибка перевода');
      } else {
        if (isCacheEnabled) setCacheEntry(text, response.translated, targetLang);
        resolve(response.translated);
      }
    });
  });
}

// ===== ОСНОВНАЯ ЛОГИКА =====
let isTranslatorActive = false;
let globalObserver = null;
let currentTargetLang = 'ru';
let inputElements = new Set();
let isDrawerEnabled = true;
let drawer = null;

function analyzeIsTranslatable(text, targetLang) {
  const clean = text.trim();
  if (clean.length === 0 || /^\d+$/.test(clean) || /^[^\p{L}\s]+$/u.test(clean)) return false;
  if (clean.includes('://') || clean.includes('.com') || clean.includes('.ru')) return false;
  if (targetLang === 'ru' && /[а-яё]/i.test(clean)) return false;
  if (targetLang === 'en' && /^[a-zA-Z\s.,!?]+$/.test(clean)) return false;
  return true;
}

function processTextNode(node, targetLang) {
  const original = node.nodeValue.trim();
  if (!original || node.parentElement?.closest?.('.gemini-processed')) return;
  if (!analyzeIsTranslatable(original, targetLang)) return;
  const parent = node.parentElement;
  if (!parent) return;

  parent.classList.add('gemini-processing-border');

  translateText(original, targetLang)
    .then(translated => {
      if (translated && translated !== original) {
        const span = document.createElement('span');
        span.textContent = translated;
        span.className = 'gemini-translated';
        span.dataset.originalText = original;
        node.parentNode.replaceChild(span, node);
        span.parentNode?.classList.add('gemini-translated');
        span.classList.add('gemini-fade-in');
      }
    })
    .finally(() => {
      parent.classList.remove('gemini-processing-border');
    });
}

function processAttributes(element, targetLang) {
  ['alt', 'title', 'placeholder', 'aria-label'].forEach(attr => {
    const val = element.getAttribute(attr);
    if (val && val.trim().length > 0 && analyzeIsTranslatable(val, targetLang)) {
      translateText(val, targetLang).then(translated => {
        if (translated && translated !== val) {
          element.setAttribute(attr, translated);
          element.setAttribute(`data-original-${attr}`, val);
        }
      });
    }
  });
}

function scanAllNodes(root, targetLang = 'ru') {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode: (node) => node.parentElement?.closest?.('script, style, code, pre, noscript, svg') ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT
  });
  let node;
  while (node = walker.nextNode()) {
    if (node.nodeValue.trim().length > 0) processTextNode(node, targetLang);
  }
  const elements = root.querySelectorAll('*');
  elements.forEach(el => processAttributes(el, targetLang));
}

function setupInputTranslation() {
  const inputs = document.querySelectorAll('input[type="text"], input:not([type]), textarea, [contenteditable="true"]');
  inputs.forEach(el => {
    if (inputElements.has(el)) return;
    inputElements.add(el);

    const wrapper = document.createElement('span');
    wrapper.className = 'gemini-input-wrapper';
    el.parentNode?.insertBefore(wrapper, el);
    wrapper.appendChild(el);

    const translateInput = async () => {
      if (!isTranslatorActive) return;
      let text = el.isContentEditable ? el.innerText : el.value;
      if (!text || !analyzeIsTranslatable(text, currentTargetLang)) {
        wrapper.classList.remove('active');
        return;
      }
      wrapper.classList.add('active');
      try {
        const translated = await translateText(text, currentTargetLang);
        if (translated && translated !== text) {
          if (el.isContentEditable) el.innerText = translated;
          else el.value = translated;
          el.dataset.originalInput = text;
          el.dispatchEvent(new Event('input', { bubbles: true }));
          el.dispatchEvent(new Event('change', { bubbles: true }));
        }
      } finally {
        wrapper.classList.remove('active');
      }
    };

    let timeoutId;
    // ===== ЗАДЕРЖКА 3000 МС (3 СЕКУНДЫ) =====
    el.addEventListener('input', () => { 
      clearTimeout(timeoutId); 
      timeoutId = setTimeout(translateInput, 3000); 
    });
    el.addEventListener('paste', () => setTimeout(translateInput, 3000));
  });
}

function activateEngine() {
  if (isTranslatorActive) return;
  isTranslatorActive = true;
  setTitleMarker(true);
  runAnimation();
  createStars();
  updateStars(true);

  chrome.storage.local.get(['geminiTargetLang'], (res) => {
    currentTargetLang = res.geminiTargetLang || 'ru';
    scanAllNodes(document, currentTargetLang);
    setupInputTranslation();
  });

  if (globalObserver) globalObserver.disconnect();
  globalObserver = new MutationObserver((mutations) => {
    if (!isTranslatorActive) return;
    mutations.forEach(mutation => {
      if (mutation.type === 'childList') {
        mutation.addedNodes.forEach(node => {
          if (node.nodeType === Node.ELEMENT_NODE) {
            scanAllNodes(node, currentTargetLang);
            if (node.querySelectorAll('input, textarea, [contenteditable="true"]').length) setupInputTranslation();
          }
        });
      } else if (mutation.type === 'characterData') {
        const parent = mutation.target.parentNode;
        if (parent && !parent.classList.contains('gemini-processed')) processTextNode(mutation.target, currentTargetLang);
      }
    });
  });
  globalObserver.observe(document.body, { childList: true, subtree: true, characterData: true });
  updateDrawerState(true);
}

function deactivateEngine() {
  isTranslatorActive = false;
  setTitleMarker(false);
  updateStars(false);
  if (globalObserver) { globalObserver.disconnect(); globalObserver = null; }

  document.querySelectorAll('span[data-original-text]').forEach(span => {
    span.parentNode?.replaceChild(document.createTextNode(span.dataset.originalText), span);
  });
  document.querySelectorAll('.gemini-input-wrapper').forEach(wrapper => {
    const el = wrapper.firstElementChild;
    wrapper.classList.remove('active');
    wrapper.parentNode?.insertBefore(el, wrapper);
    wrapper.remove();
  });
  inputElements.clear();
  updateDrawerState(false);
}

function createDrawer() {
  if (drawer) return;
  drawer = document.createElement('div');
  drawer.className = 'gemini-drawer';
  drawer.innerHTML = `
    <svg class="gemini-drawer-icon" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
      <path d="M12 2C12 2 12.5 7.5 14 9C15.5 10.5 21 11 21 11C21 11 15.5 11.5 14 13C12.5 14.5 12 20 12 20C12 20 11.5 14.5 10 13C8.5 11.5 3 11 3 11C3 11 8.5 10.5 10 9C11.5 7.5 12 2 12 2Z" fill="url(#geminiDrawerGrad)"/>
      <defs>
        <linearGradient id="geminiDrawerGrad" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stop-color="#4285F4" /><stop offset="35%" stop-color="#9B72CB" />
          <stop offset="70%" stop-color="#D96570" /><stop offset="100%" stop-color="#F4B400" />
        </linearGradient>
      </defs>
    </svg>
  `;
  document.body.appendChild(drawer);

  chrome.storage.local.get(['geminiDrawerPos'], (res) => {
    if (res.geminiDrawerPos) {
      drawer.style.left = res.geminiDrawerPos.x + 'px';
      drawer.style.top = res.geminiDrawerPos.y + 'px';
    } else {
      drawer.style.left = (window.innerWidth - 80) + 'px';
      drawer.style.top = (window.innerHeight - 80) + 'px';
    }
  });

  let isDragging = false, startX, startY, initialLeft, initialTop;
  drawer.addEventListener('mousedown', (e) => {
    isDragging = false; startX = e.clientX; startY = e.clientY;
    initialLeft = parseInt(drawer.style.left || 0); initialTop = parseInt(drawer.style.top || 0);
    drawer.style.transition = 'none';

    const onMouseMove = (moveEvent) => {
      const dx = moveEvent.clientX - startX, dy = moveEvent.clientY - startY;
      if (Math.abs(dx) > 3 || Math.abs(dy) > 3) isDragging = true;
      if (isDragging) {
        let newLeft = Math.max(0, Math.min(window.innerWidth - 56, initialLeft + dx));
        let newTop = Math.max(0, Math.min(window.innerHeight - 56, initialTop + dy));
        drawer.style.left = newLeft + 'px'; drawer.style.top = newTop + 'px';
      }
    };
    const onMouseUp = () => {
      drawer.style.transition = 'all 0.3s cubic-bezier(0.2, 0, 0, 1)';
      document.removeEventListener('mousemove', onMouseMove);
      document.removeEventListener('mouseup', onMouseUp);
      if (isDragging) chrome.storage.local.set({ geminiDrawerPos: { x: parseInt(drawer.style.left), y: parseInt(drawer.style.top) } });
    };
    document.addEventListener('mousemove', onMouseMove); document.addEventListener('mouseup', onMouseUp);
  });

  drawer.addEventListener('click', (e) => {
    if (isDragging) { e.preventDefault(); e.stopPropagation(); return; }
    const newState = !isTranslatorActive;
    chrome.storage.local.set({ geminiActive: newState });
    newState ? activateEngine() : deactivateEngine();
  });

  chrome.storage.local.get(['geminiActive', 'geminiDrawerEnabled'], (res) => {
    if (res.geminiActive) drawer.classList.add('active');
    if (res.geminiDrawerEnabled === false) { drawer.style.display = 'none'; isDrawerEnabled = false; }
  });
}

function updateDrawerState(active) {
  if (drawer && isDrawerEnabled) drawer.classList.toggle('active', active);
}

// ===== СИГНАЛЫ ДЛЯ ГОЛОСОВОГО ПОМОЩНИКА МИМИК =====
// Мимик открывает адрес страницы с «#mimic-translate-on-ru» / «#mimic-translate-off» и по значку 🌐 в заголовке вкладки видит, что перевод включился.
function setTitleMarker(on) {
  try {
    const mark = '🌐 ';
    if (on && !document.title.startsWith(mark)) document.title = mark + document.title;
    if (!on && document.title.startsWith(mark)) document.title = document.title.slice(mark.length);
  } catch (e) {}
}

function handleMimicHash() {
  const m = location.hash.match(/^#mimic-translate-(on|off)(?:-(ru|en|de|zh))?$/);
  if (!m || window.top !== window) return;
  try { history.replaceState(null, '', location.pathname + location.search); } catch (e) {}
  const on = m[1] === 'on';
  if (m[2]) {
    chrome.storage.local.set({ geminiTargetLang: m[2] });
    if (isTranslatorActive && m[2] !== currentTargetLang) deactivateEngine();
    currentTargetLang = m[2];
  }
  chrome.storage.local.set({ geminiActive: on });
  on ? activateEngine() : deactivateEngine();
}
window.addEventListener('hashchange', handleMimicHash);

// ===== ИНИЦИАЛИЗАЦИЯ =====
chrome.storage.local.get(['geminiActive', 'geminiAnimation', 'geminiTargetLang', 'geminiDrawerEnabled'], (res) => {
  if (res.geminiAnimation) animationType = res.geminiAnimation;
  currentTargetLang = res.geminiTargetLang || 'ru';
  if (res.geminiDrawerEnabled === false) isDrawerEnabled = false;
  if (res.geminiActive) activateEngine();
  createDrawer();
  handleMimicHash();
});

// ===== ОБРАБОТЧИКИ =====
chrome.runtime.onMessage.addListener((req) => {
  if (req.action === "toggle_translation") {
    req.state ? activateEngine() : deactivateEngine();
  }

  if (req.action === "update_settings") {
    if (req.animation) animationType = req.animation;
    if (req.targetLang) {
      currentTargetLang = req.targetLang;
      if (isTranslatorActive) {
        deactivateEngine();
        activateEngine();
      }
    }
    if (req.drawerEnabled !== undefined) {
      isDrawerEnabled = req.drawerEnabled;
      if (drawer) drawer.style.display = isDrawerEnabled ? 'flex' : 'none';
    }
    if (req.useCache !== undefined) isCacheEnabled = req.useCache;
  }
});