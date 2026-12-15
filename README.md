# 小亮软件源

自动收集官方 / 开源 IPA 的软件源，SideStore、AltStore、LiveContainer 都能添加。

- 浏览页：https://h9fd69bvbx-cell.github.io/xiaoliang-ipa-source/
- 源地址：https://h9fd69bvbx-cell.github.io/xiaoliang-ipa-source/source.json

## 怎么添加

- SideStore：打开浏览页点「添加到 SideStore」，或在 SideStore 设置 → Sources → Add Source 里粘贴源地址。
- LiveContainer：在 App 内添加源处粘贴源地址。

## 自动更新原理

`apps.json` 是官方仓库清单。`update_source.py` 逐个检查每个仓库的最新
GitHub Release，挑出匹配的 `.ipa`，并用 HTTP Range 只读包内
`Info.plist` 的一小段，拿到真实版本号、bundleIdentifier 和最低系统要求，
然后生成 `source.json` 和浏览页 `index.html`。

GitHub Actions 每天北京时间 03:17 自动运行一次，有新版本才提交。
IPA 直接下载自原项目官方发布，本仓库不转存安装包。

## 加新 App

往 `apps.json` 的 `apps` 数组里加一条：官方仓库（`repo`）、IPA 文件名
匹配规则（`asset_regex`）、中文简介和分类，然后手动运行一次
`python3 update_source.py` 或在 Actions 页面点 Run workflow。

只收录官方或开源项目原始发布的 IPA，不收录破解版、解锁版和修改包。
