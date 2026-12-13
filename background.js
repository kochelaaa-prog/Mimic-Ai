// ===== РИСУЕМ ИКОНКУ =====
function generateGeminiIcon() {
  const canvas = new OffscreenCanvas(128, 128);
  const ctx = canvas.getContext('2d');

  ctx.clearRect(0, 0, 128, 128);
  const scale = 128 / 24;
  ctx.scale(scale, scale);

  const geminiPath = new Path2D('M12 2C12 2 12.5 7.5 14 9C15.5 10.5 21 11 21 11C21 11 15.5 11.5 14 13C12.5 14.5 12 20 12 20C12 20 11.5 14.5 10 13C8.5 11.5 3 11 3 11C3 11 8.5 10.5 10 9C11.5 7.5 12 2 12 2Z');

  const gradient = ctx.createLinearGradient(0, 0, 24, 24);
  gradient.addColorStop(0, '#4285F4');
  gradient.addColorStop(0.35, '#9B72CB');
  gradient.addColorStop(0.70, '#D96570');
  gradient.addColorStop(1, '#F4B400');

  ctx.fillStyle = gradient;
  ctx.fill(geminiPath);

  return canvas.convertToBlob();
}

async function setIcon() {
  try {
    const blob = await generateGeminiIcon();
    const url = URL.createObjectURL(blob);
    chrome.action.setIcon({ path: url });
  } catch (e) {
    console.warn('Ошибка установки иконки:', e);
  }
}
setIcon();

// ===== КОНТЕКСТНОЕ МЕНЮ =====
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: "gemini_translate_selection",
    title: "Перевести выделенное",
    contexts: ["selection"]
  });
});

chrome.contextMenus.onClicked.addListener((info, tab) => {
  if (info.menuItemId === "gemini_translate_selection") {
    chrome.tabs.sendMessage(tab.id, {
      action: "translate_selection",
      text: info.selectionText
    });
  }
});

// ===== СПИСОК ЗАЩИЩЁННЫХ СЛОВ =====
const PROTECTED_WORDS = [
  'steam', 'xbox', 'playstation', 'nintendo', 'google', 'apple', 'microsoft',
  'sony', 'nvidia', 'amd', 'intel', 'tesla', 'spacex', 'netflix', 'spotify',
  'amazon', 'facebook', 'meta', 'instagram', 'whatsapp', 'telegram', 'discord',
  'github', 'gitlab', 'stackoverflow', 'reddit', 'twitter', 'youtube', 'tiktok',
  'linux', 'windows', 'macos', 'ubuntu', 'debian', 'docker', 'kubernetes',
  'nginx', 'apache', 'mysql', 'postgresql', 'mongodb', 'python', 'javascript',
  'typescript', 'rust', 'golang', 'swift', 'react', 'vue', 'angular', 'nodejs',
  'api', 'sdk', 'cli', 'gui', 'ui', 'ux', 'ide', 'json', 'xml', 'csv', 'html',
  'css', 'js', 'ts', 'sql', 'nosql', 'gpu', 'cpu', 'ram', 'rom', 'ssd', 'hdd',
  'usb', 'hdmi', 'http', 'https', 'ftp', 'smtp', 'dns', 'dhcp', 'ip', 'tcp',
  'udp', 'vpn', 'ssh', 'ssl', 'tls', 'ai', 'ml', 'dl', 'nlp', 'aws', 'azure',
  'gcp', 'minecraft', 'fortnite', 'roblox', 'valorant', 'dota', 'counter-strike',
  'world of warcraft', 'overwatch', 'diablo', 'fallout', 'skyrim', 'cyberpunk',
  'witcher', 'gta', 'red dead', 'god of war', 'zelda', 'mario'
];

function protectTranslation(originalText, translatedText) {
  if (!translatedText) return originalText;
  let result = translatedText;
  for (const word of PROTECTED_WORDS) {
    const regexLower = new RegExp(`\\b${word}\\b`, 'gi');
    result = result.replace(regexLower, word);
    const capitalized = word.charAt(0).toUpperCase() + word.slice(1);
    const regexCap = new RegExp(`\\b${capitalized}\\b`, 'g');
    result = result.replace(regexCap, capitalized);
  }
  return result;
}

// ===== ПЕРЕВОД =====
chrome.runtime.onMessage.addListener((req, sender, sendResponse) => {
  if (req.action === "update_icon") {
    setIcon();
    return;
  }

  if (req.action === "fetch_translation") {
    fetch(`https://translate.googleapis.com/translate_a/single?client=gtx&sl=auto&tl=${req.targetLang}&dt=t&q=${encodeURIComponent(req.text)}`)
      .then(res => res.json())
      .then(data => {
        let translated = '';
        data[0].forEach(chunk => { if (chunk[0]) translated += chunk[0]; });
        const protectedTranslation = protectTranslation(req.text, translated);
        sendResponse({ success: true, translated: protectedTranslation });
      })
      .catch(err => {
        console.error("Ошибка перевода:", err);
        sendResponse({ success: false, error: err.toString() });
      });
    return true;
  }
});

// ===== ГОРЯЧИЕ КЛАВИШИ (их нажимает голосовой помощник Мимик: «переведи страницу») =====
chrome.commands.onCommand.addListener((command) => {
  if (!command.startsWith('mimic-translate')) return;
  chrome.storage.local.get(['geminiActive'], (res) => {
    const state = command.endsWith('-on') ? true : command.endsWith('-off') ? false : !res.geminiActive;
    chrome.storage.local.set({ geminiActive: state });
    chrome.tabs.query({ active: true, currentWindow: true }, (tabs) => {
      if (tabs[0] && tabs[0].id) {
        chrome.tabs.sendMessage(tabs[0].id, { action: "toggle_translation", state }).catch(() => {});
      }
    });
  });
});
