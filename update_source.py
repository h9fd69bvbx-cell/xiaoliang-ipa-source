#!/usr/bin/env python3
"""自动收集官方 / 开源 IPA，生成 SideStore / AltStore / LiveContainer 可用的软件源。

原理：
- apps.json 里维护一份官方 GitHub 仓库清单；
- 本脚本逐个检查每个仓库的最新 Release，挑出匹配的 .ipa 资产；
- 用 HTTP Range 只读取 IPA 包内 Info.plist 的一小段，拿到真实的
  bundleIdentifier、版本号和最低系统要求（不用下载整个安装包）；
- 生成 source.json（添加源用）和 index.html（浏览页）。

只收录官方或开源项目原始发布的 IPA，不收录破解版 / 解锁版 / 修改包。
用法：python3 update_source.py   （可选环境变量 GITHUB_TOKEN 提高 API 限额）
"""
import json
import os
import plistlib
import re
import struct
import sys
import urllib.parse
import urllib.request
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
UA = {"User-Agent": "xiaoliang-ipa-source-updater", "Accept": "application/vnd.github+json"}


def http_get(url, headers=None):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read(), resp.headers


def github_releases(repo):
    headers = {}
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data, _ = http_get(f"https://api.github.com/repos/{repo}/releases?per_page=50", headers)
    return json.loads(data)


# ---------- 只读 IPA 里 Info.plist 的一小段（HTTP Range） ----------
def fetch_range(url, start, end):
    data, _ = http_get(url, {"Range": f"bytes={start}-{end}"})
    return data


def read_ipa_info(url, total_size):
    """返回 Info.plist 字典；失败抛异常，由调用方兜底。"""
    tail_len = min(total_size, 66000)
    tail = fetch_range(url, total_size - tail_len, total_size - 1)
    eocd = tail.rfind(b"PK\x05\x06")
    if eocd < 0:
        raise ValueError("找不到 zip 结尾记录")
    cd_size, cd_offset = struct.unpack_from("<II", tail, eocd + 12)
    cd = fetch_range(url, cd_offset, cd_offset + cd_size - 1)

    target = None
    pos = 0
    while pos + 46 <= len(cd):
        if cd[pos:pos + 4] != b"PK\x01\x02":
            break
        method = struct.unpack_from("<H", cd, pos + 10)[0]
        comp_size = struct.unpack_from("<I", cd, pos + 20)[0]
        name_len, extra_len, comment_len = struct.unpack_from("<HHH", cd, pos + 28)
        local_offset = struct.unpack_from("<I", cd, pos + 42)[0]
        name = cd[pos + 46:pos + 46 + name_len].decode("utf-8", "replace")
        if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", name):
            target = (method, comp_size, local_offset)
            break
        pos += 46 + name_len + extra_len + comment_len
    if not target:
        raise ValueError("包里找不到 Payload/*.app/Info.plist")

    method, comp_size, local_offset = target
    local = fetch_range(url, local_offset, local_offset + 29)
    if local[:4] != b"PK\x03\x04":
        raise ValueError("本地文件头异常")
    lname_len, lextra_len = struct.unpack_from("<HH", local, 26)
    data_start = local_offset + 30 + lname_len + lextra_len
    raw = fetch_range(url, data_start, data_start + comp_size - 1)
    if method == 8:
        raw = zlib.decompress(raw, -15)
    elif method != 0:
        raise ValueError(f"不支持的压缩方式 {method}")
    return plistlib.loads(raw)


# ---------- 收集单个 App ----------
def collect_app(cfg):
    pattern = re.compile(cfg["asset_regex"])
    for release in github_releases(cfg["repo"]):
        if release.get("draft"):
            continue
        if cfg.get("channel", "stable") == "stable" and release.get("prerelease"):
            continue
        asset = next((a for a in release.get("assets", []) if pattern.search(a["name"])), None)
        if not asset:
            continue

        download_url = asset["browser_download_url"]
        size = asset["size"]
        date = asset.get("updated_at") or release.get("published_at")
        version = re.sub(r"^v", "", release["tag_name"]).split("-")[0]
        bundle_id = cfg.get("bundleIdentifier", "")
        min_os = cfg.get("minOSVersion", "15.0")
        build_version = None
        try:
            info = read_ipa_info(download_url, size)
            bundle_id = info.get("CFBundleIdentifier") or bundle_id
            version = info.get("CFBundleShortVersionString") or version
            build_version = info.get("CFBundleVersion")
            min_os = info.get("MinimumOSVersion") or min_os
        except Exception as exc:  # 读不到就用标签版本兜底，不中断整体更新
            print(f"  ! {cfg['name']} 读取 Info.plist 失败（{exc}），使用标签版本兜底", file=sys.stderr)
        if not bundle_id:
            raise ValueError(f"{cfg['name']} 拿不到 bundleIdentifier")

        version_entry = {
            "version": version,
            "date": date,
            "localizedDescription": f"官方发布 {release['tag_name']}，直接下载自 {cfg['repo']} 的 GitHub Release。",
            "downloadURL": download_url,
            "size": size,
            "minOSVersion": min_os,
        }
        if build_version:
            version_entry["buildVersion"] = str(build_version)

        return {
            "name": cfg["name"],
            "bundleIdentifier": bundle_id,
            "developerName": cfg["developerName"],
            "subtitle": cfg["subtitle"],
            "localizedDescription": cfg["description_zh"],
            "iconURL": cfg["iconURL"],
            "tintColor": cfg.get("tintColor", "0A84FF"),
            "category": cfg["category"],
            "size": size,
            "version": version,
            "versionDate": date,
            "versionDescription": version_entry["localizedDescription"],
            "downloadURL": download_url,
            "minOSVersion": min_os,
            "versions": [version_entry],
            "appPermissions": {"entitlements": [], "privacy": []},
            "screenshots": [],
            "_repo": cfg["repo"],
            "_featured": bool(cfg.get("featured")),
        }
    raise ValueError(f"{cfg['name']}（{cfg['repo']}）没有找到匹配的 IPA 发布")


def main():
    config = json.loads((ROOT / "apps.json").read_text(encoding="utf-8"))
    src_cfg = config["source"]
    base = src_cfg["site_base_url"].rstrip("/")
    source_url = f"{base}/source.json"

    old_apps = {}
    old_file = ROOT / "source.json"
    if old_file.exists():
        try:
            old_apps = {a["name"]: a for a in json.loads(old_file.read_text(encoding="utf-8")).get("apps", [])}
        except Exception:
            old_apps = {}

    apps, failures = [], []
    for cfg in config["apps"]:
        try:
            app = collect_app(cfg)
            print(f"✓ {app['name']} {app['version']} ({app['size'] / 1048576:.1f} MB) {app['bundleIdentifier']}")
            apps.append(app)
        except Exception as exc:
            failures.append(str(exc))
            print(f"✗ {exc}", file=sys.stderr)
            if cfg["name"] in old_apps:  # 收集失败时保留上一版条目，源不会突然少 App
                kept = old_apps[cfg["name"]]
                kept["_repo"] = cfg["repo"]
                kept["_featured"] = bool(cfg.get("featured"))
                apps.append(kept)
                print(f"  → 保留上一版 {cfg['name']} 条目", file=sys.stderr)

    if not apps:
        print("一个 App 都没收集到，放弃写入", file=sys.stderr)
        return 1

    seen = set()
    for app in apps:
        if app["bundleIdentifier"] in seen:
            print(f"! bundleIdentifier 重复：{app['bundleIdentifier']}", file=sys.stderr)
        seen.add(app["bundleIdentifier"])

    featured = [a["bundleIdentifier"] for a in apps if a.pop("_featured", False)]
    public_apps = [{k: v for k, v in a.items() if not k.startswith("_")} for a in apps]

    source = {
        "name": src_cfg["name"],
        "identifier": src_cfg["identifier"],
        "subtitle": src_cfg["subtitle"],
        "description": src_cfg["description"],
        "iconURL": src_cfg.get("icon_url") or f"{base}/icon.png",
        "website": f"{base}/",
        "sourceURL": source_url,
        "tintColor": src_cfg.get("tintColor", "0A84FF"),
        "featuredApps": featured,
        "apps": public_apps,
        "news": [{
            "title": "小亮软件源上线",
            "identifier": "welcome",
            "caption": "只收录官方 / 开源 IPA，每天自动检查更新。在 SideStore 里添加本源后即可直接安装和更新。",
            "date": "2026-12-15T00:00:00Z",
            "tintColor": src_cfg.get("tintColor", "0A84FF"),
            "url": f"{base}/",
        }],
    }
    (ROOT / "source.json").write_text(
        json.dumps(source, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    page_apps = [dict({k: v for k, v in a.items() if not k.startswith("_")}, repo=a.get("_repo", ""))
                 for a in apps]
    html = PAGE_TEMPLATE.replace("__SOURCE_URL__", source_url).replace(
        "__DATA__", json.dumps(page_apps, ensure_ascii=False))
    (ROOT / "index.html").write_text(html, encoding="utf-8")

    print(f"\n完成：{len(apps)} 个 App → source.json / index.html")
    if failures:
        print(f"有 {len(failures)} 个收集失败（已保留旧条目或跳过）", file=sys.stderr)
    return 0


PAGE_TEMPLATE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>小亮软件源</title>
<style>
:root{--bg:#f5f5f7;--card:#fff;--text:#1d1d1f;--muted:#6e6e73;--accent:#0a84ff;--border:#e3e3e8}
@media(prefers-color-scheme:dark){:root{--bg:#000;--card:#1c1c1e;--text:#f5f5f7;--muted:#98989f;--border:#2c2c2e}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font-family:-apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
.wrap{max-width:880px;margin:0 auto;padding:20px 16px 48px}
h1{font-size:28px;margin:8px 0 4px}.sub{color:var(--muted);margin:0 0 16px;font-size:14px;line-height:1.6}
.add{display:flex;gap:10px;flex-wrap:wrap;margin-bottom:14px}
.btn{display:inline-block;padding:10px 18px;border-radius:999px;background:var(--accent);color:#fff;text-decoration:none;font-size:15px;border:none;cursor:pointer}
.btn.ghost{background:var(--card);color:var(--accent);border:1px solid var(--border)}
.srcurl{font-size:13px;color:var(--muted);word-break:break-all;background:var(--card);border:1px solid var(--border);border-radius:12px;padding:10px 12px;margin-bottom:16px}
input{width:100%;padding:12px 14px;border-radius:12px;border:1px solid var(--border);background:var(--card);color:var(--text);font-size:16px;margin-bottom:12px}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px}
.chip{padding:6px 14px;border-radius:999px;border:1px solid var(--border);background:var(--card);color:var(--text);cursor:pointer;font-size:14px}
.chip.on{background:var(--accent);color:#fff;border-color:var(--accent)}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--border);border-radius:16px;padding:14px}
.head{display:flex;gap:12px;align-items:center}
.head img{width:52px;height:52px;border-radius:12px;background:var(--bg)}
.name{font-weight:600;font-size:16px}.dev{color:var(--muted);font-size:12px}
.desc{font-size:13px;color:var(--muted);line-height:1.6;margin:10px 0;min-height:42px}
.meta{font-size:12px;color:var(--muted);margin-bottom:12px;line-height:1.7}
.actions{display:flex;gap:8px}.actions a{flex:1;text-align:center;padding:8px 0;border-radius:10px;text-decoration:none;font-size:14px}
.dl{background:var(--accent);color:#fff}.repo{border:1px solid var(--border);color:var(--accent)}
footer{color:var(--muted);font-size:12px;line-height:1.7;margin-top:28px}
</style>
</head>
<body>
<div class="wrap">
<h1>小亮软件源</h1>
<p class="sub">只收录官方 / 开源项目原始发布的 IPA，每天自动检查更新。添加一次源，之后在 SideStore / LiveContainer 里直接安装和更新。</p>
<div class="add">
<a class="btn" id="addSideStore" href="#">添加到 SideStore</a>
<a class="btn ghost" id="addAltStore" href="#">添加到 AltStore</a>
<button class="btn ghost" id="copyBtn" type="button">复制源地址</button>
</div>
<div class="srcurl" id="srcUrl">__SOURCE_URL__</div>
<input id="q" type="search" placeholder="搜索应用…">
<div class="chips" id="chips"></div>
<div class="grid" id="grid"></div>
<footer>说明：IPA 直接下载自各项目官方 GitHub Release，本站不转存安装包。模拟器等 App 的游戏文件、虚拟机镜像需自行准备合法来源。LiveContainer 用户也可以在 App 内手动添加上方源地址。</footer>
</div>
<script>
const SOURCE_URL = "__SOURCE_URL__";
const APPS = __DATA__;
document.getElementById("addSideStore").href = "sidestore://source?url=" + encodeURIComponent(SOURCE_URL);
document.getElementById("addAltStore").href = "altstore://source?url=" + encodeURIComponent(SOURCE_URL);
document.getElementById("copyBtn").onclick = async (e) => {
  try { await navigator.clipboard.writeText(SOURCE_URL); e.target.textContent = "已复制"; }
  catch { e.target.textContent = "长按上方地址复制"; }
  setTimeout(() => e.target.textContent = "复制源地址", 2000);
};
const cats = ["全部", ...new Set(APPS.map(a => a.category))];
let curCat = "全部";
const chips = document.getElementById("chips");
cats.forEach(c => {
  const b = document.createElement("button");
  b.className = "chip" + (c === curCat ? " on" : ""); b.textContent = c;
  b.onclick = () => { curCat = c; [...chips.children].forEach(x => x.classList.toggle("on", x.textContent === c)); render(); };
  chips.appendChild(b);
});
const fmtSize = n => n >= 1073741824 ? (n / 1073741824).toFixed(2) + " GB" : (n / 1048576).toFixed(1) + " MB";
const fmtDate = s => (s || "").slice(0, 10);
function render() {
  const q = document.getElementById("q").value.trim().toLowerCase();
  const list = APPS.filter(a =>
    (curCat === "全部" || a.category === curCat) &&
    (!q || (a.name + a.subtitle + a.developerName).toLowerCase().includes(q)));
  document.getElementById("grid").innerHTML = list.map(a => `
    <div class="card">
      <div class="head"><img src="${a.iconURL}" alt="" loading="lazy">
        <div><div class="name">${a.name}</div><div class="dev">${a.developerName} · ${a.category}</div></div></div>
      <p class="desc">${a.subtitle}。${a.localizedDescription}</p>
      <div class="meta">版本 ${a.version} · ${fmtSize(a.size)} · 更新 ${fmtDate(a.versionDate)}<br>需要 iOS ${a.minOSVersion} 或更高</div>
      <div class="actions"><a class="dl" href="${a.downloadURL}">下载 IPA</a>
      <a class="repo" href="https://github.com/${a.repo}" target="_blank" rel="noopener">官方仓库</a></div>
    </div>`).join("") || '<p style="color:var(--muted)">没有符合的应用</p>';
}
document.getElementById("q").addEventListener("input", render);
render();
</script>
</body>
</html>
"""

if __name__ == "__main__":
    sys.exit(main())
