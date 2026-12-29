"""Render assets/screenshot.png: the shipped page (desktop/plugin.js) with sample data, in headless Chromium.

The page is the real bundle. Around it are stand-ins: a small copy of the plugin SDK, a plain sidebar and a
backend that answers from the sample data below, so no real drive is read.

Usage: python tools/make_screenshot.py   (needs npm and Chromium; set CHROMIUM to its path if it is not found)
"""
import json
import os
import pathlib
import shutil
import subprocess
import tempfile

REPO = pathlib.Path(__file__).resolve().parents[1]
W, H = 1600, 860
PACKAGES = ["esbuild@0.28.2", "react@18.3.1", "react-dom@18.3.1"]

CONFIG = """# work profile
model:
  default: sample-model
  api_key: __hidden_1__
  max_tokens: 8192
telegram:
  bot_token: __hidden_2__
  allowed_users: [1001]
plugins:
  entries:
    advanced-drive:
      settings:
        roots:
          - label: Google Drive
            path: /srv/google-drive
            mode: write
          - label: Garden
            type: vault
            path: /srv/notes/Garden
          - type: hermes-config
            mode: write
        viewer_appearance: theme
        trash_days: 30
"""
DAY = 86400
SAMPLE = {
    "roots": [
        {"key": "google-drive", "label": "Google Drive", "root": "/srv/google-drive", "type": "files", "mode": "write", "writable": True},
        {"key": "garden", "label": "Garden", "root": "/srv/notes/Garden", "type": "vault", "mode": "read", "writable": False},
        {"key": "hermes-config", "label": "Hermes config", "root": "/srv/hermes/profiles/work", "type": "hermes-config",
         "mode": "write", "writable": True},
        {"key": "backups", "label": "Backups", "root": "/srv/backups", "type": "files", "mode": "read", "writable": False},
    ],
    "missing": ["backups"],
    # name, size (None = folder), age in seconds
    "lists": {
        "google-drive": [["Clients", None, DAY], ["Photos", None, 9 * DAY], ["Taxes", None, 30 * DAY],
                         ["Budget 2026.xlsx", 90112, DAY], ["Lease final.pdf", 2516582, 7200], ["Notes.md", 4096, 5 * DAY]],
        "garden": [["beds", None, 2 * DAY], ["plants", None, 3 * DAY], ["index.md", 1024, 3 * DAY],
                   ["Seed order.md", 2048, 6 * DAY]],
        "hermes-config": [["cron", None, DAY], ["plugins", None, DAY], ["config.yaml", 612, 3600], ["SOUL.md", 2300, 8 * DAY]],
    },
    "text": CONFIG,
}

SDK = """
import * as React from 'react'
export const atom = v => { const subs = new Set(); return { get: () => v, set: n => { v = n; subs.forEach(f => f(n)) },
  subscribe: f => { subs.add(f); return () => subs.delete(f) } } }
export const useValue = s => React.useSyncExternalStore(s.subscribe, s.get)
export const Button = ({ variant, size, ...p }) => React.createElement('button', { ...p, className: 'btn', 'data-variant': variant })
export const EmptyState = ({ title }) => React.createElement('div', null, title)
export const GlyphSpinner = () => React.createElement('span', null, '...')
export const useTheme = () => ({ resolvedMode: 'dark', theme: { colors: { background: '#0d0d10', foreground: '#e8e6ef',
  mutedForeground: '#8d8b98', primary: '#d9a441', border: '#26262d' } } })
export const host = { notify() {}, navigate() {}, state: { focusedStoredSessionId: atom(null) }, composer: {} }
export const pluginSettingsHref = id => `/settings?tab=plugins&plugin=${id}`
export const PALETTE_AREA = 'palette', ROUTES_AREA = 'routes', SIDEBAR_NAV_AREA = 'nav'
export const relativeTime = t => { const h = Math.round((Date.now() - (t > 1e12 ? t : t * 1000)) / 36e5)
  return h < 24 ? `${h} hr. ago` : h < 48 ? 'yesterday' : `${Math.round(h / 24)} days ago` }
"""

MAIN = """
import { createRoot } from 'react-dom/client'
import plugin from './plugin.js'
import sample from './sample.json'
const store = { shown: ['google-drive', 'garden', 'hermes-config'] }
let page
const ctx = {
  storage: { get: (k, d) => (k in store ? store[k] : d), set: (k, v) => { store[k] = v } },
  addEventListener: () => () => {}, onDispose() {}, os: {}, registerSettingsPage() {},
  registerMany: list => { for (const r of list) if (r.id === 'page') page = r; return () => {} },
  rest: async path => {
    const url = new URL(path, 'http://sample'), root = url.searchParams.get('root')
    const drive = sample.roots.find(r => r.key === root)
    switch (url.pathname) {
      case '/roots': return { roots: sample.roots, trash_days: 30 }
      case '/root': return { exists: !sample.missing.includes(root) }
      case '/settings': return { settings: { roots: sample.roots }, root_keys: sample.roots.map(r => r.key) }
      case '/locations/suggestions': return { suggestions: [] }
      case '/list': return { root, path: '', abs: drive.root, mode: drive.mode, writable: drive.writable, entries: sample.lists[root].map(([name, size, age]) =>
        ({ name, dir: size === null, size: size ?? undefined, mtime: Date.now() / 1000 - age })) }
      case '/text': return { text: sample.text, sha256: 'x', editable: true, hidden: 2, size: 612 }
      default: return {}
    }
  }
}
plugin.register(ctx)
createRoot(document.getElementById('root')).render(page.render())
const sleep = ms => new Promise(r => setTimeout(r, ms))
const row = name => [...document.querySelectorAll('.adr-row')].find(r => r.querySelector('.adr-name')?.textContent === name)
;(async () => {
  while (!row('config.yaml') || !row('Lease final.pdf')) await sleep(20)
  row('config.yaml').dispatchEvent(new MouseEvent('dblclick', { bubbles: true }))
  row('Lease final.pdf').click()
})()
"""

HTML = """<!doctype html><meta charset="utf-8"><style>
:root{--ui-text-primary:#e8e6ef;--ui-text-secondary:#c9c7d3;--ui-text-tertiary:#9a98a6;--ui-text-quaternary:#77757f;
--ui-bg-primary:#0d0d10;--ui-bg-secondary:#17171c;--ui-bg-tertiary:#1f1f26;--ui-stroke-secondary:#2a2a32;--ui-accent:#d9a441}
*{box-sizing:border-box}
html,body{height:100%;margin:0;background:#0d0d10;color:#e8e6ef;font-family:'Segoe UI','Noto Sans',Cantarell,sans-serif;font-size:13px}
body{display:flex}#root{flex:1;min-width:0;height:100%}
nav{width:166px;flex-shrink:0;border-right:1px solid #2a2a32;padding:20px 8px}
nav b{display:block;font-size:18px;padding:0 8px 18px}nav span{display:block;padding:8px;font-size:14px;color:#c9c7d3}
nav span.on{background:#1f1f26;border-radius:8px;color:#fff;font-weight:600}
.btn{font:inherit;font-size:12px;padding:3px 9px;border:1px solid transparent;border-radius:6px;background:transparent;color:#c9c7d3}
.btn[data-variant=outline]{border-color:#3a3a44}
</style><nav><b>Hermes Agent</b><span>Chats</span><span>Agents</span><span>Library</span><span>Routines</span>
<span class="on">Advanced Drive</span></nav><div id="root"></div><script src="bundle.js"></script>
"""


def main() -> None:
    chromium = os.environ.get("CHROMIUM") or next(
        filter(None, map(shutil.which, ("chromium", "chromium-browser", "google-chrome"))), None)
    if not chromium:
        raise SystemExit("Chromium not found; set CHROMIUM to its path")
    dest = REPO / "assets" / "screenshot.png"
    with tempfile.TemporaryDirectory(prefix="shot-", ignore_cleanup_errors=True) as tmp:
        work = pathlib.Path(tmp)
        for name, text in {"sdk.js": SDK, "main.js": MAIN, "index.html": HTML, "sample.json": json.dumps(SAMPLE),
                           "package.json": '{"private": true}'}.items():
            (work / name).write_text(text, encoding="utf-8")
        shutil.copy(REPO / "desktop" / "plugin.js", work / "plugin.js")
        subprocess.run(["npm", "install", "--no-audit", "--no-fund", "--silent", *PACKAGES], cwd=work, check=True, timeout=300)
        subprocess.run([str(work / "node_modules" / ".bin" / "esbuild"), "main.js", "--bundle", "--format=iife",
                        "--outfile=bundle.js", "--alias:@hermes/plugin-sdk=./sdk.js", "--log-level=warning",
                        '--define:process.env.NODE_ENV="production"'], cwd=work, check=True, timeout=120)
        subprocess.run([chromium, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--force-device-scale-factor=1",
                        f"--user-data-dir={work / 'profile'}", "--virtual-time-budget=8000", f"--screenshot={dest}",
                        f"--window-size={W},{H}", (work / "index.html").as_uri()],
                       check=True, timeout=120, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(dest)


if __name__ == "__main__":
    main()
