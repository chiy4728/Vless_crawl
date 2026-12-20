# Vless_crawl 项目说明

抓取 alvin9999.com 的免费节点，自动生成订阅文件，供 v2rayN / v2rayNG / Shadowrocket / FlClash 使用。

## 订阅地址

| 客户端 | 地址 |
| --- | --- |
| FlClash（Clash/mihomo） | `https://chiy4728.github.io/Vless_crawl/clash.yaml` |
| FlClash 备用 | `https://raw.githubusercontent.com/chiy4728/Vless_crawl/main/clash.yaml` |
| v2rayN / v2rayNG / Shadowrocket | `https://chiy4728.github.io/Vless_crawl/subscription.txt` |
| v2ray 系备用 | `https://raw.githubusercontent.com/chiy4728/Vless_crawl/main/subscription.txt` |

> `raw.githubusercontent.com` 在国内通常需要先有代理才能访问，并且有约 5 分钟的 CDN 缓存；`github.io` 相对更易访问，也不走这个缓存，推荐优先使用。

## 节点命名

统一为 `协议-传输方式-IP类型`，例如：

- `vmess-ws-ipv6`：vmess，WebSocket 传输，服务器是 IPv6 地址
- `anytls-tcp-ipv4`：anytls，TCP 传输，服务器解析为 IPv4

域名的 IP 类型在生成时通过 DNS 解析判断，解析失败则记为 `domain`。

## 文件说明

| 文件 | 作用 |
| --- | --- |
| `extract_links.py` | 抓取 + 解析 + 生成订阅 |
| `subscription.txt` | base64 的 v2ray 订阅（每行一个节点 URI） |
| `clash.yaml` | FlClash/mihomo 完整配置（含节点、分组、分流规则、DNS） |
| `requirements.txt` | 依赖（仅 `requests`） |
| `.github/workflows/update_subscription.yml` | 定时任务 |

## 数据来源

主源：

```
https://alvin9999.com/v2ray免费账号/
```

备用源（主源抓不到节点时才用）：

- `https://gitlab.com/zhifan999/fq/-/wikis/v2ray免费账号`
- `https://github.com/Alvin9999-max/fanqiang/wiki/v2ray免费账号`

页面的 AnyTLS 密码被 Cloudflare 邮箱保护混淆，脚本会通过 `data-cfemail` 属性还原原文。

## 定时任务

- GitHub Actions，每 2 小时运行一次（`cron: "0 */2 * * *"`，UTC 整点）
- 每次：抓取 → 生成两个订阅文件 → 有变化才自动提交
- 手动触发：仓库 Actions 页面 → Update VLESS Subscription → Run workflow
- 注意：GitHub 定时任务可能延迟几分钟到几十分钟；连续 60 天无提交会被自动停用（本任务经常提交，一般不会触发）

## 分流规则与分组（clash.yaml）

分组：

- `PROXY`（select）：默认指向 `Auto`，也可手动选节点或 `DIRECT`
- `Auto`（url-test）：每 300 秒测速一次，自动选延迟最低的节点

规则：

- 广告域名（GEOSITE,category-ads-all）→ REJECT
- 局域网 / 私有网段 → DIRECT
- 国内域名（GEOSITE,cn）→ DIRECT
- 国内 IP（GEOIP,CN）→ DIRECT
- 其余流量 → PROXY

修改位置：`extract_links.py` 中的 `build_clash_config()`。
FlClash 自带 `GEOIP.metadb` / `GEOSITE.dat`，规则可直接使用。

## 常见问题

**1. Actions 失败：`The version '3.9' ... was not found for Ubuntu 26.04`**
`ubuntu-latest` 已升级，不再提供 Python 3.9。修改工作流中的 `python-version`（当前为 `3.12`）。

**2. 订阅没有更新**
- 看 Actions 页面最近一次运行是否成功；
- 源站可能临时不可用，脚本会保留上一版订阅不覆盖；
- 客户端（FlClash/v2rayN）自身的订阅更新间隔也要设置。

**3. 节点连不上**
- 当前 vmess 节点是 IPv6 地址，需要本地网络支持 IPv6；
- anytls 节点需要较新的客户端内核（FlClash 新版、v2rayN 新版均支持）；
- 免费节点本身不稳定，属正常现象。

## 本地运行 / 测试

```powershell
cd D:\pythonProject\Vless_crawl
python extract_links.py   # 生成 subscription.txt 和 clash.yaml
```

## 维护备注

- 本仓库由 `chiy4728` 账号维护；本地终端的 `gh` 登录的是 `wstszx`，对该仓库无写权限，推送需用 `chiy4728` 的登录态（曾通过浏览器网页上传完成提交）。
- 本机 FlClash 里的配置名为 `9999`，订阅地址是 Pages 地址，自动更新间隔 24 小时。
- 修改 `clash.yaml` 的生成逻辑后，FlClash 端需更新订阅才会生效；raw 地址有约 5 分钟 CDN 缓存，急着要新内容就用 Pages 地址。
